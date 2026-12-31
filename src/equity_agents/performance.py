"""The results behind the dashboard's performance page (SPEC.md section 8, "Performance page").

The experiment reports live in ``data/models/`` (gitignored, rebuilt by the commands that made them). The dashboard
reads committed files only, so ``build`` copies the headline comparisons into one small committed file,
``data/performance/results.json``. Nothing is recomputed and nothing is reinterpreted: every estimate, interval, n and
verdict is the value the report holds, and the verdict is the report's own (the fixed rule in ``backtest.verdict``).
The only text written here is fixed wording that says what each comparison is. Each source report's SHA-256 is recorded,
so a reader can check the file against the reports it came from.

This is a backtest and a reconstruction (data fetched after the events). It is not the forward test.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

RESULTS_DIR = "performance"
RESULTS_FILE = "results.json"
VERSION = 1

REPORTS = {
    "backtest": "backtest.json",
    "sample": "backtest_sample.json",
    "beat": "consensus_beat.json",
    "validity": "consensus_validity.json",
    "audit": "consensus_audit.json",
    "intraday": "intraday.json",
}

KIND_DIFFERENCE = "difference"
KIND_CORRELATION = "correlation"
UNIT_RELEASES = "releases"
UNIT_QUARTERS = "quarters"
VERDICTS = ("beats the baseline", "worse than the baseline", "not distinguishable from the baseline")


class PerformanceError(RuntimeError):
    pass


def _row(
    label: str, what: str, d: dict, *, kind: str = KIND_DIFFERENCE, unit: str = UNIT_RELEASES, level: str = "ci95"
) -> dict:
    """One comparison, copied from a report's confidence-interval dict.

    ``level`` is the interval the report's verdict was judged on: ``ci95`` for a single comparison, ``ci99`` for the
    tree family, which made six comparisons at once (pre-registered). The row shows that interval, so the interval and
    the verdict beside it always agree.
    """
    for key in ("value", level, "n", "clusters"):
        if d.get(key) is None:
            raise PerformanceError(f"{label}: the report has no {key!r}")
    return {
        "label": label,
        "what": what,
        "kind": kind,
        "n": int(d["n"]),
        "n_unit": unit,
        "quarters": int(d["clusters"]),
        "estimate": float(d["value"]),
        "ci": [float(d[level][0]), float(d[level][1])],
        "ci_level": 99 if level == "ci99" else 95,
        "verdict": d.get("verdict") if kind == KIND_DIFFERENCE else None,
    }


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


# Fixed wording for what each comparison is. Positive always means the model (or the added signal) is better.
WHAT = {
    "log_loss": (
        "Difference in log loss, baseline minus model, per release. "
        "Positive means the model's probabilities were better."
    ),
    "accuracy": (
        "Difference in accuracy of the up, flat or down call, model minus baseline. "
        "Positive means the model was better."
    ),
    "abs_error": "Difference in mean absolute error, baseline minus model. Positive means the model was closer.",
    "rank": (
        "Rank correlation across companies within each quarter, averaged over quarters. "
        "Higher means the surprise lines up more closely with how the stock moved."
    ),
}


def _street_beat(beat: dict, audit: dict) -> dict:
    primary = beat["primary"]
    models = {(m["model"], m["set"]): m for m in primary["models"]}
    logistic = models[("logistic", "primary signals")]
    forest = models[("forest", "primary signals")]
    acc = logistic["accuracy"]
    names = audit["primary"]["names"]
    return {
        "id": "street_beat",
        "title": "Will the company beat analyst consensus? The model in the forward log",
        "scope": (
            f"Backtest on {names} large US companies, {logistic['quarters_scored']} quarters, "
            f"{logistic['n_scored']:,} releases scored."
        ),
        "rows": [
            _row(
                "Logistic model vs the company's own beat rate",
                WHAT["log_loss"],
                logistic["model_vs_own_rate"],
            ),
            _row(
                "Logistic model vs the pooled beat rate across companies",
                WHAT["log_loss"],
                logistic["model_vs_pooled_rate"],
            ),
            _row(
                "Random forest vs the company's own beat rate (also tried)",
                WHAT["log_loss"] + " Judged at 99%: the tree models made six comparisons at once.",
                forest["model_vs_own_rate"],
                level=forest["level"],
            ),
        ],
        "notes": [
            f"Accuracy on the same releases: the model {_pct(acc['model'])}, the company's own beat rate "
            f"{_pct(acc['own_rate'])}, always predicting a beat {_pct(acc['always'])} "
            f"({_pct(logistic['beat_rate'])} of releases beat). The gain is in the quality of the probabilities, "
            "not in how often the beat or miss call is right.",
        ],
    }


def _street_signal(validity: dict) -> dict:
    v = validity["primary"]
    return {
        "id": "street_signal",
        "title": "Does the analyst-consensus surprise carry information about the stock's move?",
        "scope": f"{v['rows']:,} releases with a street surprise and a return, {v['street_surprise']['n']} quarters.",
        "rows": [
            _row(
                "Street surprise vs the 5-day excess return",
                WHAT["rank"],
                v["street_surprise"],
                kind=KIND_CORRELATION,
                unit=UNIT_QUARTERS,
            ),
            _row(
                "GAAP surprise (SUE) vs the 5-day excess return",
                WHAT["rank"],
                v["gaap_sue"],
                kind=KIND_CORRELATION,
                unit=UNIT_QUARTERS,
            ),
        ],
        "notes": [],
    }


def _filings_section(sec_id: str, title: str, scope: str, report: dict) -> dict:
    sue, ret, mag = report["sue"], report["return"], report["magnitude"]
    return {
        "id": sec_id,
        "title": title,
        "scope": scope,
        "rows": [
            _row(
                "Up, flat or down call vs the same class as last quarter",
                WHAT["accuracy"],
                sue["model_minus_last_quarter"],
            ),
            _row(
                "Up, flat or down call vs always the most common class",
                WHAT["accuracy"],
                sue["model_minus_most_common"],
            ),
            _row("Return model vs predicting zero", WHAT["abs_error"], ret["zero_minus_model_abs_error"]),
            _row(
                "Reaction-size model vs each company's own average size",
                WHAT["abs_error"],
                mag["primary_model_vs_name_mean"],
            ),
        ],
        "notes": [],
    }


def _intraday(intraday: dict) -> dict:
    e = intraday["experiment"]
    return {
        "id": "intraday",
        "title": "Do intraday minute-bar signals improve the reaction-size model?",
        "scope": f"{e['n_scored']} releases, {e['primary_b_vs_a']['clusters']} quarters, nine companies.",
        "rows": [
            _row("Daily plus intraday signals vs daily signals only", WHAT["abs_error"], e["primary_b_vs_a"]),
        ],
        "notes": [],
    }


def build_document(reports: dict[str, dict], hashes: dict[str, str], now: datetime) -> dict:
    """The committed results document, from the loaded reports. Pure, so it is testable on fixtures."""
    bt, sample = reports["backtest"], reports["sample"]["primary"]
    return {
        "version": VERSION,
        "built_at": now.isoformat(),
        "sources": [{"report": REPORTS[k], "sha256": hashes[k]} for k in REPORTS],
        "groups": [
            {
                "id": "street",
                "title": "The street-beat model",
                "sections": [_street_beat(reports["beat"], reports["audit"]), _street_signal(reports["validity"])],
            },
            {
                "id": "earlier",
                "title": "Earlier experiments: predicting the surprise in filed earnings",
                "sections": [
                    _filings_section(
                        "nine",
                        "First backtest, nine companies",
                        f"{bt['sue']['n_scored']} releases scored over "
                        f"{bt['sue']['model_minus_last_quarter']['clusters']} quarters.",
                        bt,
                    ),
                    _filings_section(
                        "hundred",
                        "Replication on 100 further S&P 500 companies",
                        f"{sample['sue']['n_scored']:,} releases scored over "
                        f"{sample['sue']['model_minus_last_quarter']['clusters']} quarters.",
                        sample,
                    ),
                    _intraday(reports["intraday"]),
                ],
            },
        ],
    }


def build(models_dir: Path | str, now: datetime) -> dict:
    """Read the saved reports in ``models_dir`` and return the results document. Raises if one is missing."""
    d = Path(models_dir)
    missing = [name for name in REPORTS.values() if not (d / name).is_file()]
    if missing:
        raise PerformanceError(f"missing from {d}: {', '.join(missing)}")
    reports, hashes = {}, {}
    for key, name in REPORTS.items():
        raw = (d / name).read_bytes()
        hashes[key] = hashlib.sha256(raw).hexdigest()
        reports[key] = json.loads(raw)
    try:
        return build_document(reports, hashes, now)
    except (KeyError, TypeError, IndexError) as exc:
        raise PerformanceError(f"a report does not have the expected shape ({type(exc).__name__}: {exc})") from exc


def save(doc: dict, directory: Path | str) -> Path:
    d = Path(directory) / RESULTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / RESULTS_FILE
    path.write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    return path


def load(path: Path | str) -> dict | None:
    """The committed results, or None if the file is missing or not the expected shape (the page then says so)."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if doc.get("version") != VERSION:
            return None
        for g in doc["groups"]:
            for s in g["sections"]:
                for r in s["rows"]:
                    lo, hi = r["ci"]
                    float(r["estimate"]), int(r["n"]), float(lo), float(hi)
                    if r["ci_level"] not in (95, 99):
                        return None
                    if r["verdict"] is not None and r["verdict"] not in VERDICTS:
                        return None
        return doc
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
