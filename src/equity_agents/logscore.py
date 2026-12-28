"""The run graph's ``score`` and ``reconcile`` nodes, as plain functions (SPEC.md section 4).

Both are code only: no model call, no network, no Yahoo pull.

* ``score_from_log`` reads what the street-beat forward log already says about each name (its latest entry) and shows
  it with the baselines it must beat and how much of the evidence has been graded. It does not recompute a
  prediction, so the graph can never disagree with the log, and it does **not rank**: about four in five
  releases beat the consensus, so a ranking by P(beat) would read as a recommendation nothing has earned yet.
* ``reconcile_run`` lists mechanical conflicts between the parts of a run (a brief, a risk-factor diff, a logged
  prediction) and the data versions behind them. It never combines the parts into one number. The brief's features are
  model-derived and live-only, so they are shown beside the score and never feed it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path

from equity_agents.forward import ForwardLogError, read_lines, verify_chain
from equity_agents.prices import NY
from equity_agents.streetforward import (
    MIN_GRADED_FOR_READING,
    STREET_GRADES,
    STREET_LOG,
    latest_entries,
    street_report,
)


def score_from_log(directory: Path | str, tickers: Sequence[str], now: datetime) -> dict:
    """What the street-beat log says about each of ``tickers`` as of ``now``. Never ranks, never recomputes."""
    d = Path(directory)
    base = {"scores": {}, "ranking": [], "needed": MIN_GRADED_FOR_READING, "source": STREET_LOG}
    try:
        entries = read_lines(d / STREET_LOG)
        grades = read_lines(d / STREET_GRADES)
    except ForwardLogError as exc:
        return {**base, "status": "log_unreadable", "note": str(exc)}
    if not entries:
        return {**base, "status": "no_log", "note": f"{d / STREET_LOG} has no entries"}
    problems = verify_chain(entries)
    if problems:
        return {**base, "status": "log_unreadable", "note": "the hash chain is broken: " + "; ".join(problems[:2])}
    rep = street_report(entries, grades)
    by_entry = {g["entry_hash"]: g for g in grades}
    latest = latest_entries(entries)
    today = now.astimezone(NY).date()
    scores: dict[str, dict] = {}
    for raw in tickers:
        t = raw.upper()
        e = latest.get(t)
        if e is None:
            scores[t] = {"status": "not_logged"}
        elif e.get("skipped"):
            scores[t] = {
                "status": "skipped",
                "reason": e["skipped"],
                "logged_at": e["logged_at"],
                "data_version": e["pull_sha256"],
            }
        else:
            g = by_entry.get(e["hash"])
            if g is not None:
                status = "graded" if g["status"] == "graded" else f"excluded: {g['reason']}"
            else:
                status = "awaiting_grading" if today > date.fromisoformat(e["expected_day"]) else "predicted"
            scores[t] = {
                "status": status,
                "p_beat": e["p_beat"],
                "expected_day": e["expected_day"],
                "logged_at": e["logged_at"],
                "baselines": e["baselines"],
                "model_id": e["model"]["id"],
                "data_version": e["pull_sha256"],
                "revised_history": bool(e.get("revised_history")),
                **({"truth": g["truth"]} if g is not None and g["status"] == "graded" else {}),
            }
    return {
        **base,
        "status": "ok",
        "scores": scores,
        "graded": rep["releases_graded"],
        "reading": rep["reading"],
        "note": "a record of what the log said, not a recommendation, and not ranked",
    }


def _when(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.fromisoformat(str(x))


def reconcile_run(
    by_ticker: Mapping[str, Mapping],
    score: Mapping,
    features: Sequence[Mapping],
    now: datetime,
) -> dict:
    """Mechanical checks across a run's parts. ``conflicts`` is what needs a human look; ``checks`` is everything."""
    checks: list[dict] = []

    def add(ticker: str, check: str, severity: str, detail: str) -> None:
        checks.append({"ticker": ticker, "check": check, "severity": severity, "detail": detail})

    scores = score.get("scores", {}) if score.get("status") == "ok" else {}
    for ticker, agents in by_ticker.items():
        f = agents.get("filings") or {}
        s = scores.get(ticker)
        add(
            ticker,
            "coverage",
            "info",
            f"brief {'yes' if f.get('brief') else 'no'}, risk-factor diff {'yes' if f.get('diff') else 'no'}, "
            f"score {s['status'] if s else 'not available'}",
        )
        if not s or "p_beat" not in s:
            continue
        logged = _when(s["logged_at"])
        add(
            ticker,
            "score_data_version",
            "info",
            f"prediction built from pull {s['data_version'][:12]}, logged {(now - logged).days} day(s) ago",
        )
        if s["status"] == "awaiting_grading":
            add(
                ticker,
                "awaiting_grading",
                "warn",
                f"the expected release ({s['expected_day']}) has passed and the entry is not graded: do not read it "
                "as forward-looking",
            )
        flt = f.get("filing")
        if flt and s["status"] in ("predicted", "awaiting_grading") and _when(flt["published_at"]) > logged:
            add(
                ticker,
                "filing_newer_than_prediction",
                "warn",
                f"the brief's filing ({flt['form']} {flt['accession']}) was published after the prediction was "
                "logged; it may describe the release that was predicted, so grade the entry before reading it as "
                "forward-looking",
            )
        if s.get("revised_history"):
            add(ticker, "revised_history", "warn", "this prediction was logged after Yahoo's past figures had moved")
    seen: dict[tuple[str, str], set[str]] = {}
    for ft in features:
        if ft.get("data_version"):
            seen.setdefault((ft["ticker"], ft["name"]), set()).add(ft["data_version"])
    for (ticker, name), versions in sorted(seen.items()):
        if len(versions) > 1:
            add(ticker, "mixed_data_versions", "warn", f"feature {name} came from {len(versions)} data versions")
    add("*", "not_combined", "info", "model-derived features were shown beside the score and not combined with it")
    return {
        "status": "ok",
        "conflicts": [c for c in checks if c["severity"] == "warn"],
        "checks": checks,
        "combined_score": None,
    }
