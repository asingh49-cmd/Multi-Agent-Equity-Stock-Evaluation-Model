"""Risk-factor diff as a LangGraph subgraph (SPEC.md section 4, filings agent).

extract (code) -> diff (code) -> summarize (LLM, in batches) -> verify (code) -> faithfulness (judge flag) -> finalize

Code finds every change. The model only describes the changes it is shown, and each description cites the NEW filing
(added, modified) or the OLD filing (removed), with a second quote from the old filing for a modified paragraph.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from equity_agents.citations import SOURCED, Claim, normalize_whitespace, numbers_in, verify_claim
from equity_agents.diff import (
    Change,
    RiskDiff,
    diff_risk_factors,
    extract_risk_factors,
    risk_factor_status,
    word_delta,
)
from equity_agents.faithfulness import judge_diff_claims, needs_review
from equity_agents.faithfulness import summarize as summarize_verdicts
from equity_agents.llm import JudgeModels, LLMClient, LLMOutputError, LLMUnavailable, Models
from equity_agents.pricing import BudgetExceeded, UnknownModelPrice, price_is_unverified
from equity_agents.tracing import traced_node

PROMPT_PATH = Path(__file__).parent / "prompts" / "risk_diff.md"
MAX_CHANGES_SENT = 60  # ten batches at most; a diff with more changes than this lists the rest as undescribed
BATCH_SIZE = 6  # changes per model call: a long list in one call let the model describe 5 of 18 and drop the rest
MAX_OUTPUT_TOKENS = 12_000  # thinking tokens count toward this, so it is well above the visible answer
MAX_PARAGRAPH_CHARS = 1500
SIGNIFICANCE = ["high", "medium", "low"]
CHANGES = ["added", "modified", "removed"]
SKIP_REASONS = ["wording_only", "minor_detail", "covered_by_another_claim"]

DIFF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "change": {"type": "string", "enum": CHANGES},
                    "claim": {"type": "string"},
                    "quote": {"type": "string"},
                    "old_quote": {"type": "string"},
                    "significance": {"type": "string", "enum": SIGNIFICANCE},
                    "changes": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["change", "claim", "quote", "old_quote", "significance", "changes"],
            },
        },
        "skipped": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"change": {"type": "integer"}, "reason": {"type": "string", "enum": SKIP_REASONS}},
                "required": ["change", "reason"],
            },
        },
    },
    "required": ["claims", "skipped"],
}


class DiffState(TypedDict, total=False):
    ticker: str
    new: dict  # accession, form, url, text, published_at, retrieved_at
    old: dict
    new_section: str
    old_section: str
    status: dict
    diff: RiskDiff
    sent: list[Change]
    raw_claims: list[dict]
    skipped: list[dict]
    verified: list[dict]
    rejected: list[dict]
    faithfulness: dict
    faithfulness_info: dict
    errors: list[str]
    stopped_on_budget: bool
    brief: dict


def prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def prompt_hash() -> str:
    return hashlib.sha256(prompt_text().encode("utf-8")).hexdigest()[:12]


def select_changes(diff: RiskDiff, limit: int = MAX_CHANGES_SENT) -> list[Change]:
    """Added first, then modified (least similar first), then removed, capped."""
    return list(diff.changes)[:limit]


def render_changes(changes: list[Change], start: int = 0) -> str:
    """Numbered change blocks; ``start`` keeps numbers unique across batches. For a modified paragraph, code adds the
    exact words removed and added."""
    blocks = []
    for i, c in enumerate(changes):
        parts = [f"CHANGE {start + i + 1} ({c.kind})"]
        if c.new_text:
            parts.append("NEW: " + c.new_text[:MAX_PARAGRAPH_CHARS])
        if c.old_text:
            parts.append("OLD: " + c.old_text[:MAX_PARAGRAPH_CHARS])
        if c.kind == "modified":
            removed, added = word_delta(c.old_text, c.new_text)
            parts.append("WORDS REMOVED: " + (" / ".join(removed) or "(none)"))
            parts.append("WORDS ADDED: " + (" / ".join(added) or "(none)"))
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def _claim(raw: dict, state: DiffState) -> tuple[Claim, str, str]:
    """The Claim to verify, the text its quote must appear in, and a label for the filing it cites."""
    change = raw.get("change")
    src = state["old"] if change == "removed" else state["new"]
    claim = Claim(
        claim=str(raw.get("claim", "")),
        kind=SOURCED,
        source_id=src["accession"],
        source_url=src["url"],
        section="Item 1A Risk Factors",
        quote=str(raw.get("quote", "")),
        published_at=src["published_at"],
        retrieved_at=src["retrieved_at"],
    )
    return claim, src["text"], "old" if change == "removed" else "new"


def _overlaps(quote: str, paragraph: str) -> bool:
    q, p = normalize_whitespace(quote), normalize_whitespace(paragraph)
    return len(q) >= 20 and bool(p) and (q in p or p in q)


def undescribed_changes(changes: list[Change], claims: list[dict]) -> list[Change]:
    """Changes no verified claim quotes from, so a reader sees what the model left out."""
    out = []
    for ch in changes:
        covered = any(
            _overlaps(c.get("quote", ""), ch.new_text or ch.old_text)
            or (ch.old_text and _overlaps(c.get("old_quote", ""), ch.old_text))
            for c in claims
        )
        if not covered:
            out.append(ch)
    return out


def verify_diff_claim(raw: dict, state: DiffState) -> list[str]:
    """Problems with one diff claim, empty if it passes. Checks both quotes and the numbers across both."""
    if raw.get("change") not in CHANGES:
        return [f"change must be one of {CHANGES}"]
    claim, text, _ = _claim(raw, state)
    result = verify_claim(claim, text)
    problems = [p for p in result.problems if not p.startswith("numbers in the claim")]
    old_quote = str(raw.get("old_quote", "")).strip()
    if raw["change"] == "modified":
        if not old_quote:
            problems.append("a modified change needs an old_quote from the old filing")
        elif normalize_whitespace(old_quote) not in normalize_whitespace(state["old"]["text"]):
            problems.append("old_quote does not appear verbatim in the old filing")
    elif old_quote:
        problems.append("old_quote is only for modified changes")
    missing = numbers_in(claim.claim) - numbers_in(f"{claim.quote} {old_quote}")
    if missing:
        problems.append(f"numbers in the claim are not in its quotes: {sorted(missing)}")
    return problems


def build_diff_graph(
    client: LLMClient,
    models: Models,
    *,
    judge: JudgeModels | None = None,
    judge_bulk: bool = False,
    thinking: str | None = "low",
):
    system = prompt_text()

    def extract(state: DiffState) -> dict:
        new_sec = extract_risk_factors(state["new"]["text"])
        old_sec = extract_risk_factors(state["old"]["text"])
        status = {
            "new": risk_factor_status(state["new"]["text"]),
            "old": risk_factor_status(state["old"]["text"]),
        }
        return {"new_section": new_sec or "", "old_section": old_sec or "", "status": status, "errors": []}

    def diff(state: DiffState) -> dict:
        if not state["new_section"] or not state["old_section"]:
            return {"diff": RiskDiff((), 0, 0, 0), "sent": []}
        d = diff_risk_factors(state["old_section"], state["new_section"])
        return {"diff": d, "sent": select_changes(d)}

    def comparable(state: DiffState) -> str:
        return "summarize" if state.get("sent") else "finalize"

    def summarize(state: DiffState) -> dict:
        new_acc, old_acc = state["new"]["accession"], state["old"]["accession"]
        sent, total = state["sent"], len(state["diff"].changes)
        raw: list[dict] = []
        skipped: list[dict] = []
        errors: list[str] = []
        stopped = False

        def ask(start: int, end: int, split_on_failure: bool) -> bool:
            """Describe changes[start:end]. Returns False when the run should stop (budget or outage)."""
            nonlocal stopped
            batch = sent[start:end]
            prompt = (
                f"Company: {state['ticker']}. NEW filing {new_acc}, OLD filing {old_acc}. "
                f"The code found {total} changes; this call shows changes {start + 1} to {end}. "
                f"Account for every one of them.\n\n{render_changes(batch, start)}"
            )
            try:
                res = client.generate_json(
                    model=models.subagent,
                    system=system,
                    prompt=prompt,
                    schema=DIFF_SCHEMA,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                    thinking=thinking,
                )
            except BudgetExceeded as exc:
                stopped = True
                errors.append(f"budget: {exc}")
                return False
            except UnknownModelPrice as exc:
                errors.append(f"no price on file: {exc}")
                return False
            except LLMUnavailable as exc:
                errors.append(f"changes {start + 1}-{end}: {exc}")
                return False
            except LLMOutputError as exc:
                errors.append(f"changes {start + 1}-{end}: {exc}")
                if split_on_failure and len(batch) > 1:
                    mid = start + len(batch) // 2  # one retry as two smaller calls
                    return ask(start, mid, False) and ask(mid, end, False)
                return True
            lo, hi = start + 1, end
            for c in res.data.get("claims", []):
                c = dict(c)
                c["changes"] = [i for i in c.get("changes", []) if isinstance(i, int) and lo <= i <= hi]
                raw.append(c)
            skipped.extend(
                s for s in res.data.get("skipped", []) if isinstance(s.get("change"), int) and lo <= s["change"] <= hi
            )
            return True

        for start in range(0, len(sent), BATCH_SIZE):
            if not ask(start, min(start + BATCH_SIZE, len(sent)), True):
                break
        out: dict = {"raw_claims": raw, "skipped": skipped, "errors": errors}
        if stopped:
            out["stopped_on_budget"] = True
        return out

    def verify(state: DiffState) -> dict:
        ok, bad = [], []
        for i, raw in enumerate(state.get("raw_claims", [])):
            problems = verify_diff_claim(raw, state)
            (bad if problems else ok).append({"index": i, "raw": raw, "problems": problems})
        return {"verified": ok, "rejected": bad}

    def records(state: DiffState) -> list[dict]:
        out = []
        for e in state.get("verified", []):
            raw = e["raw"]
            claim, _, filing = _claim(raw, state)
            rec = asdict(claim)
            rec["published_at"] = claim.published_at.isoformat()
            rec["retrieved_at"] = claim.retrieved_at.isoformat()
            rec.update(
                change=raw["change"],
                old_quote=str(raw.get("old_quote", "")),
                cites=filing,
                old_source_id=state["old"]["accession"],
                significance=raw.get("significance"),
                significance_is_model_judgment=True,
                covers_changes=list(raw.get("changes", [])),  # the model's own account; code checks coverage
                _index=e["index"],
            )
            out.append(rec)
        return out

    def faithfulness(state: DiffState) -> dict:
        """Flag (never remove) diff claims that say more than their quotes. Skipped without a judge."""
        if judge is None:
            return {"faithfulness_info": {"status": "skipped: no judge model configured"}}
        entries = [(r["_index"], r) for r in records(state)]
        if not entries:
            return {"faithfulness_info": {"status": "ok", "model": None, "judged": 0}}
        model = judge.pick(len(entries), bulk=judge_bulk)
        try:
            results = judge_diff_claims(client, model, entries, state["new"]["text"], state["old"]["text"])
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

    def finalize(state: DiffState) -> dict:
        d: RiskDiff = state["diff"]
        verdicts = state.get("faithfulness") or {}
        claims = []
        for rec in records(state):
            v = verdicts.get(rec.pop("_index"))
            rec["faithfulness"] = v
            rec["needs_review"] = needs_review(v)
            claims.append(rec)
        sent = list(state.get("sent", []))
        reasons = {s["change"]: s["reason"] for s in state.get("skipped", [])}
        left = undescribed_changes(list(d.changes), claims)
        skipped_by_model, undescribed = [], []
        for ch in left:
            idx = next((i + 1 for i, s in enumerate(sent) if s is ch), None)
            row = {"kind": ch.kind, "text": (ch.new_text or ch.old_text)[:300]}
            if idx in reasons:
                skipped_by_model.append({**row, "reason": reasons[idx]})
            else:
                undescribed.append(row)
        brief = {
            "ticker": state["ticker"],
            "new_accession": state["new"]["accession"],
            "old_accession": state["old"]["accession"],
            "risk_factor_status": state.get("status", {}),
            "counts": d.counts() if d.changes or d.n_new else {},
            "claims": claims,
            "rejected": [
                {"claim": e["raw"].get("claim"), "quote": e["raw"].get("quote"), "problems": e["problems"]}
                for e in state.get("rejected", [])
            ],
            # Every change the code found, so a reader sees them even if the model described only some.
            "all_changes": [{"kind": c.kind, "text": (c.new_text or c.old_text)[:200]} for c in d.changes[:60]],
            # The model's skip reasons are its own judgment and are not checked by code; shown so a reader can disagree.
            "skipped_by_model": skipped_by_model,
            # Neither described nor skipped with a reason.
            "undescribed": undescribed,
            "accounting": {
                "total": len(d.changes),
                "described": len(d.changes) - len(left),
                "skipped_by_model": len(skipped_by_model),
                "undescribed": len(undescribed),
            },
            "faithfulness": state.get("faithfulness_info", {"status": "not run"}),
            "changes_sent_to_model": len(state.get("sent", [])),
            "prompt_hash": prompt_hash(),
            "models": {
                "subagent": models.subagent,
                "judge": (state.get("faithfulness_info") or {}).get("model"),
            },
            "vendor": "google-gemini",
            "stopped_on_budget": bool(state.get("stopped_on_budget")),
            "errors": list(state.get("errors", [])),
        }
        if not state["new_section"] or not state["old_section"]:
            brief["errors"].append("risk factor section not found in one of the filings; nothing to compare")
        return {"brief": brief}

    g = StateGraph(DiffState)
    g.add_node("extract", traced_node("diff_extract", extract, lambda s, u: {"status_new": u["status"]["new"]}))
    g.add_node("diff", traced_node("diff", diff, lambda s, u: {"changes": len(u["diff"].changes)}))
    g.add_node(
        "summarize",
        traced_node("diff_summarize", summarize, lambda s, u: {
                "claims_returned": len(u.get("raw_claims", [])),
                "skipped_returned": len(u.get("skipped", [])),
            }),
    )
    g.add_node(
        "verify",
        traced_node(
            "diff_verify",
            verify,
            lambda s, u: {"verified": len(u.get("verified", [])), "rejected": len(u.get("rejected", []))},
        ),
    )
    g.add_node(
        "faithfulness",
        traced_node(
            "diff_faithfulness",
            faithfulness,
            lambda s, u: {
                "status": str(u.get("faithfulness_info", {}).get("status", ""))[:80],
                "flagged": sum(1 for v in u.get("faithfulness", {}).values() if needs_review(v)),
            },
        ),
    )
    g.add_node("finalize", traced_node("diff_finalize", finalize))
    g.add_edge(START, "extract")
    g.add_edge("extract", "diff")
    g.add_conditional_edges("diff", comparable, {"summarize": "summarize", "finalize": "finalize"})
    g.add_edge("summarize", "verify")
    g.add_edge("verify", "faithfulness")
    g.add_edge("faithfulness", "finalize")
    g.add_edge("finalize", END)
    return g.compile()
