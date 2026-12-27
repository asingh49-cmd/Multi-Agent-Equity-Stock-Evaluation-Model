"""The forward-test log (SPEC.md section 7): what the model said before the outcome existed.

``log.jsonl`` is append-only. Every line carries the hash of the line before it, so editing, deleting or reordering any
earlier entry breaks the chain, and ``append_entries`` refuses to extend a broken one. Grades go to a separate file,
``grades.jsonl``, written only after an outcome exists and never by editing the log. The directory is committed, so git
history is a second, independent record.

An entry is graded against the first earnings release of its company after ``logged_at``. A company logged several
times before one release has several entries; the report counts only the last of them per release (the most informed
one) and keeps the rest on file. A release that turns out not to be gradable (two earnings releases in the quarter, no
SUE) is recorded as excluded, so nothing waits forever and nothing disappears.

This log proves what was said and when. It does not prove the model is good: that takes enough graded releases, and
the report says how many there are.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from equity_agents.baselines import wilson
from equity_agents.dataset import RETURN, SUE, Row

LOG_NAME = "log.jsonl"
GRADES_NAME = "grades.jsonl"
GENESIS = "0" * 64
MIN_GRADED_FOR_ANY_READING = 30  # below this the report prints numbers but says they support no conclusion


class ForwardLogError(RuntimeError):
    pass


def canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_hash(body: dict) -> str:
    return hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


def read_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ForwardLogError(f"{path.name} line {n} is not valid JSON: {exc}") from exc
    return out


def verify_chain(entries: Sequence[dict]) -> list[str]:
    """Every way the chain is broken. An empty list means it is intact."""
    problems: list[str] = []
    prev = GENESIS
    for i, e in enumerate(entries):
        body = {k: v for k, v in e.items() if k != "hash"}
        if e.get("seq") != i:
            problems.append(f"entry {i}: sequence number is {e.get('seq')!r}, expected {i}")
        if e.get("prev_hash") != prev:
            problems.append(f"entry {i}: does not follow the entry before it (edited, removed or reordered)")
        if e.get("hash") != entry_hash(body):
            problems.append(f"entry {i}: its content does not match its hash (the entry was edited)")
        prev = e.get("hash", "")
    return problems


def append_entries(directory: Path | str, bodies: Sequence[dict], log_name: str = LOG_NAME) -> list[dict]:
    """Add entries to the log. Refuses to write if the existing chain is broken."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    path = d / log_name
    existing = read_lines(path)
    problems = verify_chain(existing)
    if problems:
        raise ForwardLogError("the forward log is broken, so nothing was written: " + "; ".join(problems[:3]))
    prev = existing[-1]["hash"] if existing else GENESIS
    written = []
    for i, body in enumerate(bodies, start=len(existing)):
        record = {**body, "seq": i, "prev_hash": prev}
        record["hash"] = entry_hash(record)
        prev = record["hash"]
        written.append(record)
    with path.open("a", encoding="utf-8") as fh:
        for r in written:
            fh.write(canonical(r) + "\n")
    return written


# --- grading ------------------------------------------------------------------------------------------------


def _next_release(entry: dict, rows: Sequence[Row]) -> Row | None:
    logged = datetime.fromisoformat(entry["logged_at"])
    later = [r for r in rows if r.ticker == entry["ticker"] and r.release_published_at > logged]
    return min(later, key=lambda r: r.release_published_at) if later else None


def grade_entries(
    entries: Sequence[dict], rows: Sequence[Row], already: set[str], now: datetime
) -> list[dict]:
    """Grade every scored entry whose release now has a known outcome. Entries already graded are left alone."""
    out: list[dict] = []
    for e in entries:
        if e["hash"] in already or e.get("skipped"):
            continue
        row = _next_release(e, rows)
        if row is None or "return_pending" in row.flags:
            continue  # the release has not happened, has no row yet, or its return window is still open
        if any(row.usable(t) and row.label_known_at(t) > now for t in (SUE, RETURN)):
            continue  # a label exists but could not have been checked yet: wait, do not grade early
        grade: dict = {
            "entry_hash": e["hash"],
            "ticker": e["ticker"],
            "logged_at": e["logged_at"],
            "graded_at": now.isoformat(),
            "release_accession": row.release_accession,
            "release_at": row.release_published_at.isoformat(),
        }
        sue_ok, ret_ok = row.sue_usable, row.return_usable
        b = e["baselines"]
        grade["sue"] = (
            {
                "status": "graded",
                "truth": row.sue_label,
                "model": e["pred_class"],
                "model_hit": e["pred_class"] == row.sue_label,
                "last_class_hit": (b["last_class"] == row.sue_label) if b["last_class"] else None,
                "majority_hit": (b["majority"] == row.sue_label) if b["majority"] else None,
            }
            if sue_ok
            else {"status": "excluded", "reason": "; ".join(row.flags) or "no usable SUE"}
        )
        grade["return"] = (
            {
                "status": "graded",
                "truth": row.excess_return,
                "model": e["pred_excess_return"],
                "model_abs_error": abs(row.excess_return - e["pred_excess_return"]),
                "zero_abs_error": abs(row.excess_return),
                "model_sign_hit": (e["pred_excess_return"] > 0) == (row.excess_return > 0),
                "last_sign_hit": (
                    (b["last_reaction_positive"] == (row.excess_return > 0))
                    if b["last_reaction_positive"] is not None
                    else None
                ),
            }
            if ret_ok
            else {"status": "excluded", "reason": "; ".join(row.flags) or "no usable return"}
        )
        out.append(grade)
    return out


def append_grades(directory: Path | str, grades: Sequence[dict], name: str = GRADES_NAME) -> None:
    if not grades:
        return
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    with (d / name).open("a", encoding="utf-8") as fh:
        for g in grades:
            fh.write(canonical(g) + "\n")


# --- report -------------------------------------------------------------------------------------------------


def _acc(hits: Sequence[bool]) -> dict:
    k, n = sum(hits), len(hits)
    lo, hi = wilson(k, n)
    return {"correct": k, "n": n, "accuracy": (k / n if n else None), "ci95": [round(lo, 3), round(hi, 3)]}


def forward_report(entries: Sequence[dict], grades: Sequence[dict]) -> dict:
    by_hash = {e["hash"]: e for e in entries}
    # One entry per (company, release): the last one logged before that release.
    latest: dict[tuple[str, str], dict] = {}
    for g in sorted(grades, key=lambda g: g["logged_at"]):
        latest[(g["ticker"], g["release_accession"])] = g
    graded = list(latest.values())
    sue = [g["sue"] for g in graded if g["sue"]["status"] == "graded"]
    ret = [g["return"] for g in graded if g["return"]["status"] == "graded"]
    scored = [e for e in entries if not e.get("skipped")]
    both = [s for s in sue if s["last_class_hit"] is not None]
    mae_m = sum(r["model_abs_error"] for r in ret) / len(ret) if ret else None
    mae_z = sum(r["zero_abs_error"] for r in ret) / len(ret) if ret else None
    return {
        "entries": len(entries),
        "entries_scored": len(scored),
        "entries_skipped": len(entries) - len(scored),
        "entries_graded": len(grades),
        "entries_waiting": len(scored) - len(grades),
        "releases_graded": len(graded),
        "sue": {
            "excluded": sum(1 for g in graded if g["sue"]["status"] == "excluded"),
            "model": _acc([s["model_hit"] for s in sue]),
            "same_class_as_last_quarter": _acc([s["last_class_hit"] for s in both]),
            "always_most_common_class": _acc([s["majority_hit"] for s in sue if s["majority_hit"] is not None]),
        },
        "return": {
            "excluded": sum(1 for g in graded if g["return"]["status"] == "excluded"),
            "n": len(ret),
            "mean_abs_error_model": mae_m,
            "mean_abs_error_predict_zero": mae_z,
            "sign_accuracy_model": _acc([r["model_sign_hit"] for r in ret]),
            "sign_accuracy_last_reaction": _acc([r["last_sign_hit"] for r in ret if r["last_sign_hit"] is not None]),
        },
        "models_seen": sorted(
            {by_hash[g["entry_hash"]]["model"]["sue_id"] for g in grades if g["entry_hash"] in by_hash}
        ),
        "reading": (
            f"{len(graded)} release(s) graded; below {MIN_GRADED_FOR_ANY_READING} these numbers support no conclusion"
            if len(graded) < MIN_GRADED_FOR_ANY_READING
            else "enough releases graded to read, with the intervals shown"
        ),
    }


def _p(a: dict) -> str:
    if a["accuracy"] is None:
        return "n/a"
    lo, hi = a["ci95"]
    return f"{a['correct']}/{a['n']} = {a['accuracy']:.0%} (95% CI {lo:.0%} to {hi:.0%})"


def format_forward(rep: dict, problems: Sequence[str]) -> list[str]:
    lines = [
        f"forward log: {rep['entries']} entries ({rep['entries_scored']} scored, {rep['entries_skipped']} skipped with "
        f"a reason); {rep['entries_graded']} graded, {rep['entries_waiting']} waiting for a release or its outcome",
        "chain: intact" if not problems else "chain: BROKEN: " + "; ".join(problems),
        f"  {rep['reading']}",
    ]
    if rep["releases_graded"]:
        s, r = rep["sue"], rep["return"]
        lines += [
            f"  SUE class ({s['model']['n']} graded, {s['excluded']} excluded):",
            f"    model {_p(s['model'])}",
            f"    same class as last quarter {_p(s['same_class_as_last_quarter'])}",
            f"    most common class {_p(s['always_most_common_class'])}",
        ]
        if r["n"]:
            lines += [
                f"  5-day excess return ({r['n']} graded, {r['excluded']} excluded):",
                f"    mean absolute error: model {r['mean_abs_error_model']:.2%} "
                f"vs predict-zero {r['mean_abs_error_predict_zero']:.2%}",
                f"    sign: model {_p(r['sign_accuracy_model'])}; last reaction {_p(r['sign_accuracy_last_reaction'])}",
            ]
    return lines


def load(directory: Path | str) -> tuple[list[dict], list[dict]]:
    d = Path(directory)
    return read_lines(d / LOG_NAME), read_lines(d / GRADES_NAME)


def graded_hashes(grades: Sequence[dict]) -> set[str]:
    return {g["entry_hash"] for g in grades}
