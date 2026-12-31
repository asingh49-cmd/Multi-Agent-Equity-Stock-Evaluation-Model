"""A spot check of Yahoo's earnings figures against a second vendor, Alpha Vantage's ``EARNINGS`` endpoint.

Why it exists: Yahoo has served two versions of the same history (the same 51 names changed signals, e.g. AEE
2026-02-11 reported 0.78 vs 0.92). The forward log was built on one of them. This asks a second record which saved
pull is closer to it, on a seeded sample of names.

What it is not. It reads and reports; it never edits the log, the model or a pull, and it is never a gate (only the
deterministic verifier gates). It covers a sample, so it must be reported with its sample size and never as a statement
about every name. Agreement shows the two vendors are consistent, not that they are independent: both may license the
same upstream feed.

The free key allows 25 requests a day, so the sample is small, the draw is seeded and logged (it cannot be
cherry-picked), a local ledger counts the requests this command makes, and the run stops at the first refusal instead
of burning the rest of the quota. The API key is read from the environment, sent as a query parameter, and never
printed or stored; an error message built from a failed request carries the exception's type only, because the library's
own message can include the request URL.
"""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

AV_URL = "https://www.alphavantage.co/query"
DAILY_QUOTA = 25  # Alpha Vantage's stated free-tier limit (docs, 2026-12-28)
DEFAULT_SAMPLE = 20  # leaves headroom under the quota for retries and probes
TOLERANCE = 0.02  # the pre-registered agreement band, in dollars of EPS (docs/eval_log.md)
MATCH_DAYS = 3  # a Yahoo row and an Alpha Vantage row are the same release if their dates are this close
SEED = 20261228
DEFAULT_SINCE = "2024-01-01"  # the quarters the signals use and the quarters the two Yahoo versions differ in
PAUSE_SECONDS = 1.5
REFUSAL_KEYS = ("Information", "Note")
LEDGER_FILE = "ledger.json"


class CrosscheckError(RuntimeError):
    pass


class VendorRefused(CrosscheckError):
    """Alpha Vantage answered with a message instead of data (a quota or plan limit). Stop; do not retry."""


Fetch = Callable[[str], Mapping]  # symbol -> Alpha Vantage's EARNINGS payload


# --- Alpha Vantage ---------------------------------------------------------------------------------------------


def http_fetch(key: str, get: Callable | None = None) -> Fetch:
    """A fetcher for the real endpoint. Errors name the exception's type, never its text (it may hold the URL)."""

    def fetch(symbol: str) -> Mapping:
        import httpx

        try:
            r = (get or httpx.get)(
                AV_URL, params={"function": "EARNINGS", "symbol": symbol, "apikey": key}, timeout=60.0
            )
        except Exception as exc:
            raise CrosscheckError(f"the request for {symbol} failed ({type(exc).__name__})") from None
        if r.status_code != 200:
            raise CrosscheckError(f"Alpha Vantage returned HTTP {r.status_code} for {symbol}")
        try:
            return r.json()
        except ValueError:
            raise CrosscheckError(f"Alpha Vantage's answer for {symbol} was not JSON") from None

    return fetch


def _num(x) -> float | None:
    """Alpha Vantage sends every number as a string and uses "None" for a missing one."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def parse_earnings(payload: Mapping) -> list[dict]:
    """Quarterly rows of an ``EARNINGS`` payload as floats. A vendor message raises, not an empty result."""
    for k in REFUSAL_KEYS:
        if k in payload:
            raise VendorRefused(str(payload[k])[:240])
    if "Error Message" in payload:
        raise CrosscheckError(f"Alpha Vantage: {str(payload['Error Message'])[:240]}")
    rows = payload.get("quarterlyEarnings")
    if not isinstance(rows, list):
        return []  # an unknown symbol comes back as an empty object: no data, not a refusal
    out = []
    for r in rows:
        try:
            when = date.fromisoformat(str(r["reportedDate"]))
        except (KeyError, ValueError):
            continue
        out.append({"date": when, "reported": _num(r.get("reportedEPS")), "estimate": _num(r.get("estimatedEPS"))})
    return out


# --- the draw --------------------------------------------------------------------------------------------------


def load_pull(path: Path | str) -> dict[str, list[dict]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _released(rows: Sequence[Mapping], since: date) -> dict[str, Mapping]:
    out = {}
    for r in rows:
        if r.get("reported") is None:
            continue  # an upcoming row has no reported figure
        when = datetime.fromisoformat(r["at"]).astimezone(UTC).date()
        if when >= since:
            out[r["at"]] = r
    return out


def changed_names(base: Mapping, other: Mapping, since: date) -> set[str]:
    """Names whose released quarters since ``since`` differ in estimate or reported EPS between two pulls."""
    out = set()
    for t in set(base) & set(other):
        a, b = _released(base[t], since), _released(other[t], since)
        if set(a) != set(b) or any(
            a[k].get("estimate") != b[k].get("estimate") or a[k].get("reported") != b[k].get("reported") for k in a
        ):
            out.add(t)
    return out


def draw_sample(
    universe: Sequence[str],
    changed: Sequence[str],
    *,
    n: int,
    seed: int = SEED,
    exclude: Collection[str] = (),
) -> dict:
    """Seeded and reproducible: about half from names the pulls disagree on (so the check can tell the versions
    apart), the rest from the others. With no disagreement, all of it comes from the universe. Names in ``exclude``
    (for example those an earlier check already used) are never drawn."""
    if not 1 <= n <= DAILY_QUOTA:
        raise CrosscheckError(f"the sample must be between 1 and {DAILY_QUOTA} names (the free daily quota), not {n}")
    skip = set(exclude)
    pool = sorted(set(universe) - skip)
    chg = sorted(set(changed) & set(pool))
    rest = [t for t in pool if t not in set(chg)]
    rng = random.Random(seed)
    k = min(len(chg), math.ceil(n / 2))
    from_changed = sorted(rng.sample(chg, k))
    from_rest = sorted(rng.sample(rest, min(len(rest), n - k)))
    return {
        "seed": seed,
        "n": n,
        "universe": len(pool),
        "excluded_seen": len(skip & set(universe)),
        "disagreeing_names": len(chg),
        "names": [*from_changed, *from_rest],
        "from_disagreeing": from_changed,
        "from_rest": from_rest,
    }


def choose_sample(universe: Sequence[str], names: Sequence[str]) -> dict:
    """A sample the owner names instead of a draw (for example the companies the dashboard is about to show). Recorded
    as chosen, never as drawn, so a reader can tell the two apart and no rate from it is read as a random-sample
    rate."""
    wanted = list(dict.fromkeys(n.strip().upper() for n in names if n.strip()))
    if not 1 <= len(wanted) <= DAILY_QUOTA:
        raise CrosscheckError(f"name between 1 and {DAILY_QUOTA} companies, not {len(wanted)}")
    unknown = [n for n in wanted if n not in set(universe)]
    if unknown:
        raise CrosscheckError(f"not in the saved pull: {', '.join(unknown)}")
    return {
        "seed": None,
        "chosen": True,
        "n": len(wanted),
        "universe": len(set(universe)),
        "excluded_seen": 0,
        "disagreeing_names": 0,
        "names": wanted,
        "from_disagreeing": [],
        "from_rest": wanted,
    }


def seen_names(directory: Path | str) -> set[str]:
    """Every name an earlier crosscheck report in ``directory`` sampled, drawn or chosen."""
    out: set[str] = set()
    for f in Path(directory).glob("crosscheck_*.json"):
        try:
            out |= set(json.loads(f.read_text(encoding="utf-8"))["sample"]["names"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


# --- the comparison --------------------------------------------------------------------------------------------


def _agree(a: float | None, b: float | None) -> bool | None:
    """None when one side has no figure: the pair cannot be compared and is not counted either way."""
    if a is None or b is None:
        return None
    return abs(a - b) <= TOLERANCE + 1e-9


def match_quarters(yahoo_rows: Sequence[Mapping], av_rows: Sequence[dict], since: date) -> dict:
    """Pair each released Yahoo row since ``since`` with the nearest Alpha Vantage row (within ``MATCH_DAYS``)."""
    pairs, unmatched = [], 0
    for r in _released(yahoo_rows, since).values():
        when = datetime.fromisoformat(r["at"]).astimezone(UTC).date()
        near = [x for x in av_rows if abs((x["date"] - when).days) <= MATCH_DAYS]
        if not near:
            unmatched += 1
            continue
        av = min(near, key=lambda x: abs((x["date"] - when).days))
        pairs.append(
            {
                "date": when.isoformat(),
                "yahoo_estimate": r.get("estimate"),
                "yahoo_reported": r.get("reported"),
                "av_estimate": av["estimate"],
                "av_reported": av["reported"],
                "estimate_agrees": _agree(r.get("estimate"), av["estimate"]),
                "reported_agrees": _agree(r.get("reported"), av["reported"]),
            }
        )
    return {"pairs": sorted(pairs, key=lambda p: p["date"]), "unmatched": unmatched}


@dataclass
class Tally:
    names: int = 0
    matched: int = 0
    unmatched: int = 0
    est_agree: int = 0
    est_total: int = 0
    rep_agree: int = 0
    rep_total: int = 0
    disagreements: list[dict] = field(default_factory=list)

    def add(self, ticker: str, m: dict) -> None:
        self.names += 1
        self.matched += len(m["pairs"])
        self.unmatched += m["unmatched"]
        for p in m["pairs"]:
            for key, agree_attr, total_attr in (
                ("estimate_agrees", "est_agree", "est_total"),
                ("reported_agrees", "rep_agree", "rep_total"),
            ):
                if p[key] is not None:
                    setattr(self, total_attr, getattr(self, total_attr) + 1)
                    setattr(self, agree_attr, getattr(self, agree_attr) + (1 if p[key] else 0))
            if p["estimate_agrees"] is False or p["reported_agrees"] is False:
                self.disagreements.append({"ticker": ticker, **p})

    def as_dict(self) -> dict:
        return {
            "names": self.names,
            "quarters_matched": self.matched,
            "quarters_unmatched": self.unmatched,
            "estimate_agree": self.est_agree,
            "estimate_compared": self.est_total,
            "reported_agree": self.rep_agree,
            "reported_compared": self.rep_total,
            "disagreeing_quarters": len(self.disagreements),
        }


def _pull_agrees(p: Mapping) -> bool:
    """Agrees with Alpha Vantage on this quarter: no figure disagrees, and at least one was compared and agrees."""
    flags = (p["estimate_agrees"], p["reported_agrees"])
    return False not in flags and True in flags


def discriminate(pulls: Mapping[str, Mapping], av: Mapping[str, list[dict]], since: date) -> dict:
    """On the quarters where the saved pulls differ from one another, which pull agrees with Alpha Vantage? Counts only
    quarters where Alpha Vantage has the release and at least one pull agrees or disagrees on both figures."""
    labels = list(pulls)
    counts = {lab: 0 for lab in labels}
    counts["neither"] = 0
    quarters = 0
    for t, av_rows in av.items():
        per = {}
        for lab in labels:
            m = match_quarters(pulls[lab].get(t, []), av_rows, since)
            per[lab] = {p["date"]: p for p in m["pairs"]}
        dates = set().union(*(set(d) for d in per.values()))
        for d in sorted(dates):
            seen = [per[lab].get(d) for lab in labels]
            if any(p is None for p in seen):
                continue
            sig = {(p["yahoo_estimate"], p["yahoo_reported"]) for p in seen}
            if len(sig) < 2:
                continue  # the pulls agree with each other on this quarter, so it cannot tell them apart
            quarters += 1
            hits = [lab for lab, p in zip(labels, seen, strict=True) if _pull_agrees(p)]
            if len(hits) == 1:
                counts[hits[0]] += 1
            else:
                counts["neither"] += 1  # none agreed, or more than one did: it does not separate them
    return {"quarters_where_pulls_differ": quarters, "closer_to": counts}


# --- the ledger ------------------------------------------------------------------------------------------------


WINDOW = timedelta(hours=24)


def _stamps(directory: Path | str) -> list[datetime]:
    p = Path(directory) / LEDGER_FILE
    if not p.is_file():
        return []
    raw = json.loads(p.read_text(encoding="utf-8"))
    return [datetime.fromisoformat(x) for x in raw] if isinstance(raw, list) else []


def ledger_used(directory: Path | str, now: datetime) -> int:
    """Requests made in the last 24 hours. Alpha Vantage does not publish when its daily quota resets (one secondary
    source suggests a rolling window), so the count is rolling: the safe reading, never more optimistic than a fixed
    midnight in any time zone."""
    return sum(1 for t in _stamps(directory) if now - WINDOW < t <= now)


def ledger_add(directory: Path | str, when: datetime, n: int = 1) -> None:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    stamps = [*_stamps(d), *([when] * n)]
    keep = [t for t in stamps if when - 7 * WINDOW < t]  # a week of history is plenty
    (d / LEDGER_FILE).write_text(json.dumps(sorted(t.isoformat() for t in keep), indent=1) + "\n", encoding="utf-8")


# --- the run ---------------------------------------------------------------------------------------------------


def run_crosscheck(
    pulls: Mapping[str, Mapping],
    sample: dict,
    fetch: Fetch,
    since: date,
    *,
    pause: float = PAUSE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    on_request: Callable[[], None] = lambda: None,
) -> dict:
    """Fetch each sampled name once and compare it with every pull. Stops at the first vendor refusal and says so."""
    av: dict[str, list[dict]] = {}
    no_data: list[str] = []
    errors: dict[str, str] = {}
    refused: str | None = None
    for i, t in enumerate(sample["names"]):
        if i:
            sleep(pause)
        on_request()
        try:
            rows = parse_earnings(fetch(t))
        except VendorRefused as exc:
            refused = str(exc)
            break
        except CrosscheckError as exc:
            errors[t] = str(exc)
            continue
        if rows:
            av[t] = rows
        else:
            no_data.append(t)
    tallies = {lab: Tally() for lab in pulls}
    for lab, pull in pulls.items():
        for t, rows in av.items():
            tallies[lab].add(t, match_quarters(pull.get(t, []), rows, since))
    out = {
        "since": since.isoformat(),
        "tolerance": TOLERANCE,
        "sample": sample,
        "fetched": len(av),
        "no_data": no_data,
        "errors": errors,
        "refused": refused,
        "complete": refused is None and not errors,
        "per_pull": {lab: t.as_dict() for lab, t in tallies.items()},
        "disagreements": {lab: t.disagreements for lab, t in tallies.items()},
    }
    if len(pulls) > 1:
        out["discrimination"] = discriminate(pulls, av, since)
    return out


def _pct(a: int, b: int) -> str:
    return f"{a} of {b} ({a / b:.0%})" if b else "none compared"


def format_report(rep: dict) -> list[str]:
    s = rep["sample"]
    how = (
        "names chosen by the owner, not drawn"
        if s.get("chosen")
        else f"seed {s['seed']}; {len(s['from_disagreeing'])} from the {s['disagreeing_names']} names the pulls "
        f"disagree on, {len(s['from_rest'])} from the rest of {s['universe']}"
        + (f", {s['excluded_seen']} names seen before excluded" if s.get("excluded_seen") else "")
    )
    lines = [
        f"crosscheck: Alpha Vantage spot check of {rep['fetched']} of {len(s['names'])} sampled names "
        f"({how}); quarters since {rep['since']}; agreement is within ${rep['tolerance']:.2f}",
    ]
    for lab, t in rep["per_pull"].items():
        lines.append(
            f"  {lab}: {t['quarters_matched']} quarters matched ({t['quarters_unmatched']} with no Alpha Vantage row); "
            f"estimate agrees {_pct(t['estimate_agree'], t['estimate_compared'])}; "
            f"reported agrees {_pct(t['reported_agree'], t['reported_compared'])}"
        )
    d = rep.get("discrimination")
    if d:
        c = d["closer_to"]
        lines.append(
            f"  on the {d['quarters_where_pulls_differ']} sampled quarters where the pulls differ: "
            + ", ".join(f"{k} {v}" for k, v in c.items())
            + " (a quarter counts for a pull only if it alone agrees with Alpha Vantage)"
        )
    if rep["no_data"]:
        lines.append(f"  no Alpha Vantage data for: {', '.join(rep['no_data'])}")
    if rep["errors"]:
        lines.append(f"  failed: {', '.join(f'{t} ({m})' for t, m in list(rep['errors'].items())[:5])}")
    if rep["refused"]:
        lines.append(f"  STOPPED: Alpha Vantage refused a request: {rep['refused']}")
    lines.append(
        "  a sample, not every name; agreement shows the vendors are consistent, not independent; "
        "nothing in the forward log was changed"
    )
    return lines


# --- endpoint probes -------------------------------------------------------------------------------------------

PROBE_FUNCTIONS = ("EARNINGS_ESTIMATES", "EARNINGS_CALENDAR")
PROBE_DIR = "probe"


def http_probe(key: str, function: str, symbol: str, get: Callable | None = None) -> tuple[int, str, str]:
    """One GET of another endpoint: (status, content type, body text). Errors name the exception's type only."""
    import httpx

    params = {"function": function, "symbol": symbol, "apikey": key}
    if function == "EARNINGS_CALENDAR":
        params["horizon"] = "3month"
    try:
        r = (get or httpx.get)(AV_URL, params=params, timeout=60.0)
    except Exception as exc:
        raise CrosscheckError(f"the {function} request failed ({type(exc).__name__})") from None
    return r.status_code, r.headers.get("content-type", ""), r.text


def summarize_probe(function: str, status: int, content_type: str, body: str) -> dict:
    """What an endpoint answered, as facts about its shape. No data values and no key: only keys, counts and columns."""
    out: dict = {"function": function, "http_status": status, "content_type": content_type.split(";")[0].strip()}
    if status != 200:
        out["outcome"] = f"HTTP {status}"
        return out
    text = body.strip()
    try:
        data = json.loads(text)
    except ValueError:
        lines = text.splitlines()
        out["outcome"] = "csv" if lines and "," in lines[0] else "unreadable"
        if out["outcome"] == "csv":
            out["columns"] = [c.strip() for c in lines[0].split(",")]
            out["rows"] = len(lines) - 1
        return out
    for k in REFUSAL_KEYS:
        if isinstance(data, dict) and k in data:
            out["outcome"] = "refused"
            out["message"] = str(data[k])[:240]
            return out
    if isinstance(data, dict) and "Error Message" in data:
        out["outcome"] = "error"
        out["message"] = str(data["Error Message"])[:240]
        return out
    out["outcome"] = "json"
    out["keys"] = {k: (len(v) if isinstance(v, list | dict) else type(v).__name__) for k, v in dict(data).items()}
    return out


def save_probe(directory: Path | str, function: str, symbol: str, body: str, now: datetime) -> Path:
    """Local only: the raw answer, for reading by eye."""
    d = Path(directory) / PROBE_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{now.strftime('%Y%m%dT%H%M%SZ')}_{function}_{symbol}.txt"
    path.write_text(body, encoding="utf-8")
    return path


def save_report(directory: Path | str, rep: dict, raw: Mapping[str, Mapping], now: datetime) -> Path:
    """Local only (``data/`` is not committed): the report, and what Alpha Vantage sent, for audit."""
    d = Path(directory)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    (d / "raw" / stamp).mkdir(parents=True, exist_ok=True)
    for t, payload in raw.items():
        (d / "raw" / stamp / f"{t}.json").write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    path = d / f"crosscheck_{stamp}.json"
    path.write_text(json.dumps(rep, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return path
