"""News notes for the spotlight page, as a LangGraph subgraph (SPEC.md sections 4, 5 and 8).

search (code) -> select (code) -> write (LLM, one call) -> verify (code) -> faithfulness (judge flag) -> finalize

Code finds the news and decides which items may be used. The model only reads the items it is shown and writes up to
three claims, each with a verbatim quote. Code then checks every claim and is the only hard gate: a claim whose quote is
not in the stored snippet, whose numbers are not in its quote, or that talks about price moves, ratings or advice is
dropped, never shown. The judge is a flag only: it can mark a kept claim ``needs_review`` and never removes one.

Live-only. These notes describe what a search returned on the day it ran. They are not point-in-time data and are never
evidence for the model or the backtest.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlparse

from langgraph.graph import END, START, StateGraph

from equity_agents.citations import SOURCED, Claim, normalize_whitespace, verify_claim
from equity_agents.dashboard_data import md_escape, safe_link
from equity_agents.faithfulness import judge_news_claims, needs_review
from equity_agents.faithfulness import summarize as summarize_verdicts
from equity_agents.llm import JudgeModels, LLMClient, LLMOutputError, LLMUnavailable, Models
from equity_agents.pricing import BudgetExceeded, UnknownModelPrice, price_is_unverified
from equity_agents.tavily import SEARCH_DOMAINS, NewsItem, TavilyError, TavilyRefused, source_kind
from equity_agents.tracing import traced_node

PROMPT_PATH = Path(__file__).parent / "prompts" / "news_blurb.md"
REPAIR_PROMPT_PATH = Path(__file__).parent / "prompts" / "news_repair.md"
WINDOW_DAYS = 30  # how far back a news item may be
MAX_ITEMS = 10  # items shown to the model (6 let three uninformative primary copies crowd out the real stories)
MAX_CLAIMS = 3  # claims kept per company
MAX_QUOTE_CHARS = 250  # the prompt asks for 200; the headroom keeps a good claim from failing on a few characters
MAX_CLAIM_CHARS = 300
MAX_OUTPUT_TOKENS = 8_000  # thinking tokens count toward this

NEWS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "integer"},
                    "claim": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["item", "claim", "quote"],
            },
        }
    },
    "required": ["claims"],
}

REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "repairs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "claim": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["index", "claim", "quote"],
            },
        }
    },
    "required": ["repairs"],
}

# Wording the page must never carry: price moves, market reaction, ratings, valuation and advice. Applied to the model's
# sentence and to its quote, so a quote that is itself about the share price cannot be the support for a claim. Phrases
# are narrow on purpose: "buys a company" is acquisition news, "buy rating" is not.
_MOVE = (
    r"rose|rises|fell|falls|jumped|jumps|climbed|climbs|dropped|drops|gained|gains|slid|slides|sank|sinks|slumped|"
    r"slumps|slipped|slips|advanced|advances|declined|declines|rallied|surged|tumbled|plunged"
)
_PRICE_WORDS = re.compile(
    r"\b(?:"
    r"(?:buy|sell|hold|overweight|underweight|neutral)\s+(?:rating|recommendation)s?"
    r"|(?:up|down)grad(?:e|es|ed|ing)"
    r"|(?:price|share[- ]price|stock[- ]price)\s+targets?"
    r"|bullish|bearish|outperform(?:s|ed|ing)?|underperform(?:s|ed|ing)?|(?:under|over)valued"
    r"|rall(?:y|ies|ied|ying)|surg(?:e|es|ed|ing)|plung(?:e|es|ed|ing)|soar(?:s|ed|ing)?|tumbl(?:e|es|ed|ing)"
    r"|upside|downside|sell-off|selloff"
    r"|should\s+(?:you\s+)?(?:buy|sell)|worth\s+buying|(?:a\s+)?(?:strong\s+)?(?:buy|sell)\b(?=\s*[.,;:!?]|$)"
    r")\b"
    rf"|\b(?:shares?|stock|share price|stock price)\b[^.]{{0,40}}\b(?:{_MOVE})\b",
    re.IGNORECASE,
)

# Headlines of quote pages and price commentary. A page like this is a rolling feed, not a report of something that
# happened, so it is dropped before the model sees it.
_HUB_TITLE = re.compile(
    r"\b(?:stock|share)\s+(?:price|quote|forecast|prediction|analysis)|\b(?:latest\s+)?(?:stock\s+)?news\s+(?:today|&\s+(?:headlines|analysis|updates))"
    r"|\bstock\s+news\b|\bprice\s+prediction\b|\bstock\s+sentiment\b|\bhealth\s+check\b|\bnews,\s+filings\b|\bnews\s+and\s+press\s+releases\b|\bcompany\s+profile\b|\blatest\s+press\s+releases\b|\bcorporate\s+news\b",
    re.IGNORECASE,
)
# Headlines that report the share price moving ("Shares Trading Up 4.49% Today", "Stock Up +7.24% Today?"). Used on
# headlines only: "revenue up 21%" in a quote is company news, so these are not part of price_talk().
_PRICE_HEADLINE = re.compile(
    r"\b(?:shares?|stock)\b[^|.]{0,40}\b(?:up|down|higher|lower)\b|\b(?:up|down)\s*[+-]?\d+(?:\.\d+)?%\s+(?:today|on|after)",
    re.IGNORECASE,
)
# A quote page rather than a story: /stock/DAL, /quote/DAL, /symbol/DAL at the end of the path.
_QUOTE_URL = re.compile(
    r"/(?:stock|stocks|quote|quotes|symbol|ticker)/[A-Za-z0-9.:^-]{1,12}/?(?:[?#].*)?$|/quote\.ashx"
)
_URL_DATE = re.compile(r"(?<!\d)(20\d\d)[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?!\d)")
URL_DATE_TOLERANCE_DAYS = 7
# Morningstar paths that are copies of a company's wire release, ranked with the wires themselves.
WIRE_COPY_PATHS = ("/news/pr-newswire/", "/news/business-wire/", "/news/globe-newswire/")

_SUFFIXES = re.compile(
    r"(?:,?\s+(?:Inc\.?|Incorporated|Corp\.?|Corporation|Co\.?|Company|Ltd\.?|plc|PLC|N\.V\.|S\.A\.|Holdings|Group))+$"
)


class NewsState(TypedDict, total=False):
    ticker: str
    company: str
    now: datetime
    found: list[NewsItem]
    items: list[NewsItem]
    dropped: dict[str, int]
    by_source: dict[str, int]
    raw_claims: list[dict]
    verified: list[dict]
    rejected: list[dict]
    faithfulness: dict
    faithfulness_info: dict
    repairs: dict[int, dict]
    repair_info: dict
    errors: list[str]
    stopped_on_budget: bool
    searched: bool
    search_requests: int
    record: dict


def prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def repair_prompt_text() -> str:
    return REPAIR_PROMPT_PATH.read_text(encoding="utf-8")


def prompt_hash() -> str:
    return hashlib.sha256(prompt_text().encode("utf-8")).hexdigest()[:12]


# --- code: finding and choosing the news -------------------------------------------------------------------------


def short_name(company: str) -> str:
    """The name as a news headline writes it: no parenthetical, no 'The', no Inc./Corp./Holdings tail."""
    name = re.sub(r"\s*\(.*?\)", "", company).strip()
    name = re.sub(r"^The\s+", "", name)
    return _SUFFIXES.sub("", name).strip(" ,") or company


def company_names(path: Path) -> dict[str, str]:
    """Ticker -> company name from the committed constituent list (data/universe/sp500_constituents.csv)."""
    import csv

    with Path(path).open(encoding="utf-8", newline="") as f:
        return {row["ticker"]: row["company"] for row in csv.DictReader(f)}


def query_for(ticker: str, company: str) -> str:
    return f"{short_name(company)} ({ticker}) company news"


def ir_query_for(ticker: str, company: str) -> str:
    """The second search: the company's own investor-relations releases, which sit on a domain no list can name."""
    return f"{short_name(company)} ({ticker}) investor relations press release"


def url_date(url: str) -> datetime | None:
    """A date written into the URL path (e.g. /2025-12-21 or /2026/12/21/), if there is one."""
    m = _URL_DATE.search(url)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=UTC)
    except ValueError:
        return None


def is_about(item: NewsItem, ticker: str, company: str) -> bool:
    """True if the headline or snippet names the company (as written, case-sensitive) or carries its ticker in the
    usual exchange form. A shared common word is not enough: 'Target' must be capitalised as a name, not 'target'."""
    text = item.text
    name = short_name(company)
    if name and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text):
        return True
    t = re.escape(ticker)
    return bool(
        re.search(rf"\((?:NYSE|NASDAQ|Nasdaq|NYSE American)?:?\s*{t}\)|\b(?:NYSE|NASDAQ|Nasdaq):\s*{t}\b", text)
    )


def source_rank(url: str) -> int:
    """0 for the company's own words (its investor-relations site, PR Newswire, Business Wire, or a wire copy on
    Morningstar), 1 for Reuters, 2 for the rest of the allowlist. Chosen first so a newer commentary piece cannot crowd
    out the company's own release."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    wire_copy = host.endswith("morningstar.com") and parts.path.startswith(WIRE_COPY_PATHS)
    if (
        source_kind(url) == "investor relations"
        or wire_copy
        or any(host == d or host.endswith("." + d) for d in ("prnewswire.com", "businesswire.com"))
    ):
        return 0
    return 1 if host == "reuters.com" or host.endswith(".reuters.com") else 2


def _content_fingerprint(item: NewsItem) -> str:
    """The start of the snippet with punctuation and case removed, so two copies of one release match."""
    return re.sub(r"[^a-z0-9]+", " ", item.snippet.lower()).strip()[:160]


def choose_items(
    found: list[NewsItem], ticker: str, company: str, now: datetime, *, window_days: int = WINDOW_DAYS
) -> tuple[list[NewsItem], dict[str, int]]:
    """Items the model may see, newest first, and how many were dropped for each reason."""
    dropped: Counter[str] = Counter()
    seen_urls, seen_titles = set(), set()
    kept: list[NewsItem] = []
    for it in found:
        if it.published_at is None:
            dropped["no publication date"] += 1
        elif it.published_at > now:
            dropped["dated in the future"] += 1
        elif it.published_at < now - timedelta(days=window_days):
            dropped[f"older than {window_days} days"] += 1
        elif source_kind(it.url) is None:
            dropped["source not on the allowlist"] += 1
        elif not is_about(it, ticker, company):
            dropped["does not name the company"] += 1
        elif (
            _HUB_TITLE.search(it.title)
            or _PRICE_HEADLINE.search(it.title)
            or price_talk(it.title)
            or _QUOTE_URL.search(it.url)
        ):
            dropped["quote page or price headline"] += 1
        elif (d := url_date(it.url)) is not None and abs(it.published_at - d) > timedelta(days=URL_DATE_TOLERANCE_DAYS):
            dropped["date disagrees with the date in its URL"] += 1
        elif it.url in seen_urls or normalize_whitespace(it.title).lower() in seen_titles:
            dropped["duplicate"] += 1
        else:
            seen_urls.add(it.url)
            seen_titles.add(normalize_whitespace(it.title).lower())
            kept.append(it)
    kept.sort(key=lambda i: (source_rank(i.url), -i.published_at.timestamp()))  # type: ignore[union-attr]
    # The same release often arrives twice (the company's own site and a wire copy). Keep the first, which is the
    # higher-ranked copy, so duplicates do not use up the limit.
    unique, prints = [], set()
    for it in kept:
        fp = _content_fingerprint(it)
        if fp in prints:
            dropped["duplicate"] += 1
        else:
            prints.add(fp)
            unique.append(it)
    kept = unique
    if len(kept) > MAX_ITEMS:
        dropped["beyond the item limit"] += len(kept) - MAX_ITEMS
    return kept[:MAX_ITEMS], dict(dropped)


def render_items(items: list[NewsItem]) -> str:
    blocks = []
    for i, it in enumerate(items, 1):
        day = it.published_at.date().isoformat() if it.published_at else "undated"
        blocks.append(f"ITEM {i} | {it.domain} | {day}\nHEADLINE: {it.title}\nSNIPPET: {it.snippet}")
    return "\n\n".join(blocks)


# --- code: the hard gate ------------------------------------------------------------------------------------------


def price_talk(text: str) -> list[str]:
    """Price-move, rating and advice wording found in ``text`` (empty if none)."""
    return sorted({m.group(0).lower() for m in _PRICE_WORDS.finditer(text)})


def verify_news_claim(raw: dict, items: list[NewsItem], retrieved_at: datetime) -> list[str]:
    """Every reason one claim may not be shown, empty if it passes."""
    n = raw.get("item")
    if not isinstance(n, int) or not 1 <= n <= len(items):
        return [f"item {n!r} is not one of the {len(items)} items shown"]
    item = items[n - 1]
    claim_text, quote = str(raw.get("claim", "")).strip(), str(raw.get("quote", "")).strip()
    claim = Claim(
        claim=claim_text,
        kind=SOURCED,
        source_id=item.source_id,
        source_url=item.url,
        section=item.domain,
        quote=quote,
        published_at=item.published_at,
        retrieved_at=retrieved_at,
    )
    problems = list(verify_claim(claim, item.text).problems)
    if len(quote) > MAX_QUOTE_CHARS:
        problems.append(f"quote is {len(quote)} characters; the limit is {MAX_QUOTE_CHARS}")
    if len(claim_text) > MAX_CLAIM_CHARS:
        problems.append(f"claim is {len(claim_text)} characters; the limit is {MAX_CLAIM_CHARS}")
    for label, text in (("claim", claim_text), ("quote", quote)):
        found = price_talk(text)
        if found:
            problems.append(f"{label} uses price, rating or advice wording: {found}")
    return problems


# --- the graph ----------------------------------------------------------------------------------------------------


def build_news_graph(
    client: LLMClient,
    models: Models,
    search: Callable[[str, tuple | None], list[NewsItem]],
    *,
    judge: JudgeModels | None = None,
    judge_bulk: bool = False,
    thinking: str | None = "low",
    window_days: int = WINDOW_DAYS,
):
    system = prompt_text()

    def find(state: NewsState) -> dict:
        """Two searches: the allowlisted news sites, then an open search whose only keepers are investor-relations
        hosts. A refusal stops both; any other failure of one search is recorded and the other still counts."""
        found: list[NewsItem] = []
        errors: list[str] = []
        requests = 0
        ok = False
        plan = (
            (query_for(state["ticker"], state["company"]), SEARCH_DOMAINS),
            (ir_query_for(state["ticker"], state["company"]), None),
        )
        for query, domains in plan:
            requests += 1
            try:
                found += search(query, domains)
                ok = True
            except TavilyRefused as exc:
                errors.append(f"search refused: {exc}")
                return {
                    "found": found,
                    "searched": ok,
                    "search_requests": requests,
                    "errors": errors,
                    "stopped_on_budget": True,
                }
            except TavilyError as exc:
                errors.append(f"search failed: {exc}")
        return {"found": found, "searched": ok, "search_requests": requests, "errors": errors}

    def select(state: NewsState) -> dict:
        by_source = Counter(source_kind(i.url) or "other" for i in state.get("found", []))
        items, dropped = choose_items(
            state.get("found", []), state["ticker"], state["company"], state["now"], window_days=window_days
        )
        return {"items": items, "dropped": dropped, "by_source": dict(by_source)}

    def has_items(state: NewsState) -> str:
        return "write" if state.get("items") else "finalize"

    def write(state: NewsState) -> dict:
        errors = list(state.get("errors", []))
        prompt = (
            f"Company: {state['company']} ({state['ticker']}). Today is {state['now'].date().isoformat()}.\n\n"
            + render_items(state["items"])
        )
        try:
            res = client.generate_json(
                model=models.subagent,
                system=system,
                prompt=prompt,
                schema=NEWS_SCHEMA,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking=thinking,
            )
        except BudgetExceeded as exc:
            return {"raw_claims": [], "errors": [*errors, f"budget: {exc}"], "stopped_on_budget": True}
        except UnknownModelPrice as exc:
            return {"raw_claims": [], "errors": [*errors, f"no price on file: {exc}"]}
        except (LLMUnavailable, LLMOutputError) as exc:
            return {"raw_claims": [], "errors": [*errors, f"write: {exc}"]}
        return {"raw_claims": [dict(c) for c in res.data.get("claims", []) if isinstance(c, dict)], "errors": errors}

    def verify(state: NewsState) -> dict:
        ok, bad = [], []
        for i, raw in enumerate(state.get("raw_claims", [])):
            problems = verify_news_claim(raw, state["items"], state["now"])
            (bad if problems else ok).append({"index": i, "raw": raw, "problems": problems})
        # Keep at most MAX_CLAIMS verified claims, one per item first, in the order the model wrote them.
        picked, used = [], set()
        for e in ok:
            if e["raw"]["item"] not in used:
                picked.append(e)
                used.add(e["raw"]["item"])
        picked += [e for e in ok if e not in picked]
        return {"verified": picked[:MAX_CLAIMS], "rejected": bad}

    def records(state: NewsState) -> list[dict]:
        out = []
        for e in state.get("verified", []):
            raw, item = e["raw"], state["items"][e["raw"]["item"] - 1]
            out.append(
                {
                    "claim": str(raw["claim"]).strip(),
                    "quote": str(raw["quote"]).strip(),
                    "source_id": item.source_id,
                    "url": item.url,
                    "title": item.title,
                    "domain": item.domain,
                    "published_at": item.published_at.isoformat(),
                    "source_text": item.text,
                    "_index": e["index"],
                }
            )
        return out

    def faithfulness(state: NewsState) -> dict:
        if judge is None:
            return {"faithfulness_info": {"status": "skipped: no judge model configured"}}
        entries = [(r["_index"], r) for r in records(state)]
        if not entries:
            return {"faithfulness_info": {"status": "ok", "model": None, "judged": 0}}
        model = judge.pick(len(entries), bulk=judge_bulk)
        try:
            results = judge_news_claims(client, model, entries)
        except BudgetExceeded as exc:
            return {"faithfulness_info": {"status": f"stopped on budget: {exc}", "model": model}}
        except UnknownModelPrice as exc:
            return {"faithfulness_info": {"status": f"failed: no price on file for {model}: {exc}", "model": model}}
        except (LLMOutputError, LLMUnavailable) as exc:
            return {"faithfulness_info": {"status": f"failed: {exc}", "model": model}}
        return {
            "faithfulness": results,
            "faithfulness_info": {
                "status": "ok",
                "model": model,
                "price_unverified": price_is_unverified(model),
                **summarize_verdicts(results, len(entries)),
            },
        }

    def repair(state: NewsState) -> dict:
        """One attempt to fix each flagged claim. The writer model sees the judge's reason and must say only what the
        quote supports. The rewrite then passes the same code gate as any claim and is judged again; only a rewrite
        that does both replaces the original. Otherwise the original stays, still flagged, for the human reviewer, so
        a repair can make a note better but never lets through anything the checks would not."""
        verdicts = dict(state.get("faithfulness") or {})
        flagged = [e for e in state.get("verified", []) if needs_review(verdicts.get(e["index"]))]
        if judge is None or not flagged:
            return {}
        info: dict[int, dict] = {}
        errors = list(state.get("errors", []))
        stopped = False

        def give_up(why: str) -> dict:
            for e in flagged:
                info.setdefault(e["index"], {"outcome": why})
            return {
                "repairs": info,
                "repair_info": {"attempted": len(flagged), "repaired": 0, "judge_model": None},
                "errors": errors,
                **({"stopped_on_budget": True} if stopped else {}),
            }

        payload = [
            {
                "index": e["index"],
                "claim": str(e["raw"]["claim"]).strip(),
                "quote": str(e["raw"]["quote"]).strip(),
                "reason": verdicts[e["index"]]["reason"],
                "source": state["items"][e["raw"]["item"] - 1].text,
            }
            for e in flagged
        ]
        try:
            res = client.generate_json(
                model=models.subagent,
                system=repair_prompt_text(),
                prompt="FLAGGED CLAIMS TO REPAIR:\n" + json.dumps(payload, indent=1, ensure_ascii=False),
                schema=REPAIR_SCHEMA,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking=thinking,
            )
        except BudgetExceeded as exc:
            errors.append(f"repair budget: {exc}")
            stopped = True
            return give_up("error: budget")
        except UnknownModelPrice as exc:
            errors.append(f"repair: no price on file: {exc}")
            return give_up("error: no price on file")
        except (LLMUnavailable, LLMOutputError) as exc:
            errors.append(f"repair: {exc}")
            return give_up("error: the model call failed")
        rewrites = {r.get("index"): r for r in res.data.get("repairs", []) if isinstance(r, dict)}
        candidates: list[tuple[dict, dict]] = []
        for e in flagged:
            r = rewrites.get(e["index"]) or {}
            claim, quote = str(r.get("claim", "")).strip(), str(r.get("quote", "")).strip()
            if not claim or not quote:
                info[e["index"]] = {"outcome": "the model gave no rewrite"}
                continue
            new_raw = {"item": e["raw"]["item"], "claim": claim, "quote": quote}
            problems = verify_news_claim(new_raw, state["items"], state["now"])
            if problems:
                info[e["index"]] = {
                    "outcome": "the rewrite failed the code check",
                    "rewrite": claim,
                    "problems": problems,
                }
            else:
                candidates.append((e, new_raw))
        judge_model = None
        if candidates:
            judge_model = judge.pick(len(candidates), bulk=judge_bulk)
            entries = [
                (e["index"], {**new_raw, "source_text": state["items"][new_raw["item"] - 1].text})
                for e, new_raw in candidates
            ]
            try:
                results = judge_news_claims(client, judge_model, entries)
            except BudgetExceeded as exc:
                errors.append(f"repair judge budget: {exc}")
                stopped = True
                results = None
            except (UnknownModelPrice, LLMUnavailable, LLMOutputError) as exc:
                errors.append(f"repair judge: {exc}")
                results = None
            for e, new_raw in candidates:
                v = (results or {}).get(e["index"])
                if results is None:
                    info[e["index"]] = {"outcome": "the rewrite could not be judged", "rewrite": new_raw["claim"]}
                elif v is not None and v["verdict"] == "supported":
                    info[e["index"]] = {
                        "outcome": "repaired",
                        "original_claim": str(e["raw"]["claim"]).strip(),
                        "original_quote": str(e["raw"]["quote"]).strip(),
                        "original_reason": verdicts[e["index"]]["reason"],
                    }
                    e["raw"] = new_raw
                    verdicts[e["index"]] = v
                else:
                    info[e["index"]] = {
                        "outcome": "the rewrite was still flagged" if v is not None else "the rewrite was not judged",
                        "rewrite": new_raw["claim"],
                        "rewrite_reason": (v or {}).get("reason", ""),
                    }
        repaired = sum(1 for i in info.values() if i["outcome"] == "repaired")
        out: dict = {
            "verified": state["verified"],
            "faithfulness": verdicts,
            "repairs": info,
            "repair_info": {"attempted": len(flagged), "repaired": repaired, "judge_model": judge_model},
            "errors": errors,
        }
        if stopped:
            out["stopped_on_budget"] = True
        return out

    def finalize(state: NewsState) -> dict:
        verdicts = state.get("faithfulness") or {}
        repairs = state.get("repairs") or {}
        claims = []
        for rec in records(state):
            index = rec.pop("_index")
            v = verdicts.get(index)
            rec.pop("source_text")
            rec["faithfulness"] = v
            rec["needs_review"] = needs_review(v)
            if index in repairs:
                rec["repair"] = repairs[index]
            claims.append(rec)
        record = {
            "ticker": state["ticker"],
            "company": state["company"],
            "query": query_for(state["ticker"], state["company"]),
            "retrieved_at": state["now"].isoformat(),
            "searched": bool(state.get("searched")),
            "search_requests": state.get("search_requests", 0),
            "items_found": len(state.get("found", [])),
            "items_shown_to_model": [
                {
                    "source_id": i.source_id,
                    "url": i.url,
                    "title": i.title,
                    "domain": i.domain,
                    "published_at": i.published_at.isoformat() if i.published_at else None,
                }
                for i in state.get("items", [])
            ],
            "found_by_source": state.get("by_source", {}),
            "dropped_items": state.get("dropped", {}),
            "claims": claims,
            "rejected": [
                {"claim": e["raw"].get("claim"), "quote": e["raw"].get("quote"), "problems": e["problems"]}
                for e in state.get("rejected", [])
            ],
            "faithfulness": state.get("faithfulness_info", {"status": "not run"}),
            "repair": state.get("repair_info", {"attempted": 0, "repaired": 0, "judge_model": None}),
            "prompt_hash": prompt_hash(),
            "models": {"writer": models.subagent, "judge": (state.get("faithfulness_info") or {}).get("model")},
            "vendor": "google-gemini",
            "stopped_on_budget": bool(state.get("stopped_on_budget")),
            "errors": list(state.get("errors", [])),
        }
        return {"record": record}

    g = StateGraph(NewsState)
    g.add_node("find", traced_node("news_find", find, lambda s, u: {"found": len(u.get("found", []))}))
    g.add_node(
        "select",
        traced_node(
            "news_select", select, lambda s, u: {"kept": len(u["items"]), "dropped": sum(u["dropped"].values())}
        ),
    )
    g.add_node(
        "write", traced_node("news_write", write, lambda s, u: {"claims_returned": len(u.get("raw_claims", []))})
    )
    g.add_node(
        "verify",
        traced_node(
            "news_verify",
            verify,
            lambda s, u: {"verified": len(u.get("verified", [])), "rejected": len(u.get("rejected", []))},
        ),
    )
    g.add_node(
        "faithfulness",
        traced_node(
            "news_faithfulness",
            faithfulness,
            lambda s, u: {"flagged": sum(1 for v in u.get("faithfulness", {}).values() if needs_review(v))},
        ),
    )
    g.add_node(
        "repair",
        traced_node(
            "news_repair",
            repair,
            lambda s, u: {
                "attempted": u.get("repair_info", {}).get("attempted", 0),
                "repaired": u.get("repair_info", {}).get("repaired", 0),
            },
        ),
    )
    g.add_node("finalize", traced_node("news_finalize", finalize))
    g.add_edge(START, "find")
    g.add_edge("find", "select")
    g.add_conditional_edges("select", has_items, {"write": "write", "finalize": "finalize"})
    g.add_edge("write", "verify")
    g.add_edge("verify", "faithfulness")
    g.add_edge("faithfulness", "repair")
    g.add_edge("repair", "finalize")
    g.add_edge("finalize", END)
    return g.compile()


def now_utc() -> datetime:
    return datetime.now(UTC)


def review_markdown(doc: dict) -> str:
    """A sheet for the person who approves the notes: every claim with its quote and link, the judge's flags, and what
    code dropped. Third-party text is escaped (no links, no @mentions, no issue references) because it ends up in a
    pull request body."""
    entries = doc.get("entries", {})
    kept = sum(len(r.get("claims", [])) for r in entries.values())
    lines = [
        f"## Spotlight news for review ({doc.get('generated_at', '')[:10]})",
        "",
        "**Merging this pull request publishes these notes on the public dashboard.** Read each claim against "
        "its quote and its link. The quote check and the number check are done by code. Whether a sentence says "
        "more than its quote is judged by a second model and shown as flagged, which can be wrong either way. "
        "Close the pull request to publish nothing, or edit `data/spotlight/news.json` on the branch to remove "
        "a claim.",
        "",
        f"{kept} claim(s) for {len(entries)} name(s). Live-only: a search result of the day, not evidence for the "
        f"model. Tavily requests: {doc.get('tavily', {}).get('requests', 0)}.",
        "",
    ]
    for ticker, r in entries.items():
        claims = r.get("claims", [])
        lines.append(f"### {md_escape(ticker)}: {md_escape(r.get('company', ''))} ({len(claims)} claim(s))")
        if not claims:
            lines.append("No claim passed the checks, so the dashboard shows no news for this name.")
        for i, c in enumerate(claims, 1):
            flag = ""
            if c.get("needs_review"):
                reason = (c.get("faithfulness") or {}).get("reason", "")
                flag = f" **FLAGGED by the second check:** {md_escape(reason)}"
            lines.append(
                f"{i}. {md_escape(c['claim'])} ([{md_escape(c['domain'])}]({safe_link(c['url'])}), "
                f"{c['published_at'][:10]}).{flag}"
            )
            lines.append(f"   > \u201c{md_escape(c['quote'])}\u201d")
            rep = c.get("repair") or {}
            if rep.get("outcome") == "repaired":
                before = md_escape(rep.get("original_claim", ""))
                why = md_escape(rep.get("original_reason", ""))
                lines.append(
                    f"   - **Repaired after a flag.** It first read \u201c{before}\u201d, flagged because: {why} "
                    "The rewrite passed the code check and the second check."
                )
            elif rep:
                lines.append(
                    f"   - A rewrite was tried: {md_escape(rep.get('outcome', ''))}. The original is shown, flagged."
                )
        repaired = sum(1 for c in claims if (c.get("repair") or {}).get("outcome") == "repaired")
        shown = len(r.get("items_shown_to_model", []))
        rejected = len(r.get("rejected", []))
        counts = sorted(r.get("dropped_items", {}).items())
        dropped = ", ".join(f"{md_escape(k)} {v}" for k, v in counts) or "none"
        lines.append(
            f"- {r.get('items_found', 0)} results found, {shown} shown to the model, {rejected} claim(s) rejected "
            f"by the code check, {repaired} repaired after a flag. Dropped before the model: {dropped}."
        )
        for e in r.get("errors", []):
            lines.append(f"- **Problem:** {md_escape(e)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
