"""The street-beat test (step 5 of docs/eval_log.md, 2026-12-26, "street surprise"): can a company's beat of the
analyst consensus be anticipated from its own earlier street history?

Everything here was fixed in the pre-registration before the pull was frozen:

* Target: beat = reported minus estimate is at least one cent. Scored as P(beat) by **log loss**, lower is better.
* Bar: B1, the company's own beat rate over all its earlier known quarters, smoothed (beats + 1) / (quarters + 2), at
  least 4 quarters. Also shown: B2 (the pooled earlier beat rate of all names, as of the quarter's start), always
  "beat", and last quarter's outcome. The model must beat B1.
* Models: logistic on the three primary signals (read at 95%), forest on the same (read at 99%), and logistic on the
  secondary set that adds ``est_growth`` (read at 95%, with the caveat that its timing cannot be verified).
* Verdict: paired per-row log-loss differences (B1 minus model, higher is better), resampling whole calendar quarters,
  2,000 resamples, seed 20261223. "Beats" only if the whole interval is above zero. A win is **material** only if it
  beats *and* its point estimate is at least ``MATERIAL_LOG_LOSS``.
* Rows are scored only if every signal exists and B1 exists; nothing is imputed. Walk-forward folds by release quarter.

Run once, on the frozen pull and the frozen dataset.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from equity_agents.backtest import MIN_FIT_ROWS, cluster_mean_ci, verdict
from equity_agents.consensus import (
    PRIMARY_SIGNALS,
    PROB_CLIP,
    SECONDARY_SIGNALS,
    StreetRow,
    YRow,
    signal_table,
    street_folds,
)
from equity_agents.model import ForestClassifierModel, LogisticModel
from equity_agents.splits import MIN_TRAIN_ROWS, quarter_of, quarter_start

MATERIAL_LOG_LOSS = 0.010
MIN_OWN_QUARTERS = 4  # B1 needs this many earlier known quarters


def clip_p(p: float) -> float:
    return min(1.0 - PROB_CLIP, max(PROB_CLIP, float(p)))


def log_loss(p: float, y: bool) -> float:
    p = clip_p(p)
    return -math.log(p if y else 1.0 - p)


def _known_usable(hist: Sequence[YRow], as_of: datetime) -> list[YRow]:
    return [y for y in sorted(hist, key=lambda y: y.at) if y.usable and y.known_at <= as_of]


def own_rate(sr: StreetRow, hist: Sequence[YRow]) -> float | None:
    """B1: the company's own smoothed beat rate over its earlier known quarters."""
    known = _known_usable(hist, sr.row.prediction_time)
    if len(known) < MIN_OWN_QUARTERS:
        return None
    return (sum(y.beat for y in known) + 1) / (len(known) + 2)


def last_outcome(sr: StreetRow, hist: Sequence[YRow]) -> bool | None:
    known = _known_usable(hist, sr.row.prediction_time)
    return known[-1].beat if known else None


def pooled_rate(yahoo: Mapping[str, Sequence[YRow]], as_of: datetime) -> float | None:
    """B2: the beat rate of every name's quarters known by ``as_of``."""
    beats = n = 0
    for hist in yahoo.values():
        for y in hist:
            if y.usable and y.known_at <= as_of:
                beats += y.beat
                n += 1
    return beats / n if n else None


def _fit_logistic(x, labels, names):
    m = LogisticModel.fit(x, labels, names)
    return m, lambda rows: m.predict_proba(rows)


def _fit_forest(x, labels, names):
    m = ForestClassifierModel.fit(x, ["up" if b else "down" for b in labels], names)
    return m, lambda rows: m.predict_proba(rows)[:, 2]  # "flat" is never seen, so up + down = 1


SPECS: tuple[tuple[str, str, tuple[str, ...], Callable, str], ...] = (
    ("logistic", "primary signals", PRIMARY_SIGNALS, _fit_logistic, "ci95"),
    ("forest", "primary signals", PRIMARY_SIGNALS, _fit_forest, "ci99"),
    ("logistic", "secondary: adds est_growth", SECONDARY_SIGNALS, _fit_logistic, "ci95"),
)


def _by_quarter(records: list[dict], f: Callable[[dict], float]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(list)
    for r in records:
        out[r["quarter"]].append(f(r))
    return out


def _gain(r: dict, base: str) -> float:
    """Log loss of the baseline minus log loss of the model on one row: positive favours the model."""
    return log_loss(r[base], r["truth"]) - log_loss(r["model"], r["truth"])


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _one(
    srows: Sequence[StreetRow],
    yahoo: Mapping[str, Sequence[YRow]],
    table: dict[str, dict[str, float]],
    names: tuple[str, ...],
    fit: Callable,
    level: str,
    min_train: int,
) -> dict:
    recs: list[dict] = []
    folds_used = skipped = 0
    last = None
    for fold in street_folds(srows, min_train=min_train):
        train = [(s, table[s.row.release_accession]) for s in fold.train if s.row.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model, predict = fit([v for _, v in train], [s.beat for s, _ in train], names)
        last = model
        folds_used += 1
        pooled = pooled_rate(yahoo, quarter_start(fold.test_quarter))
        test = [(s, table[s.row.release_accession]) for s in fold.test if s.row.release_accession in table]
        if not test or pooled is None:
            continue
        probs = predict([v for _, v in test])
        for (s, _), p in zip(test, probs, strict=True):
            hist = yahoo[s.row.ticker]
            b1, prev = own_rate(s, hist), last_outcome(s, hist)
            if b1 is None or prev is None:
                continue
            recs.append(
                {
                    "quarter": quarter_of(s.row.release_published_at),
                    "truth": s.beat,
                    "model": float(p),
                    "own_rate": b1,
                    "pooled": pooled,
                    "always": 1.0,
                    "last": 1.0 if prev else 0.0,
                }
            )
    out: dict = {
        "signals": list(names),
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "quarters_scored": len({r["quarter"] for r in recs}),
    }
    if not recs:
        return {**out, "verdict": "not enough data"}
    loss = {k: [log_loss(r[k], r["truth"]) for r in recs] for k in ("model", "own_rate", "pooled", "always", "last")}
    out["mean_log_loss"] = {k: _mean(v) for k, v in loss.items()}
    out["accuracy"] = {
        k: _mean([float((r[k] >= 0.5) == r["truth"]) for r in recs]) for k in ("model", "own_rate", "pooled", "always")
    }
    out["beat_rate"] = _mean([float(r["truth"]) for r in recs])
    for key, base in (("model_vs_own_rate", "own_rate"), ("model_vs_pooled_rate", "pooled")):
        ci = cluster_mean_ci(_by_quarter(recs, lambda r, b=base: _gain(r, b)))
        out[key] = {**ci, "verdict": verdict(ci, level)}
    main = out["model_vs_own_rate"]
    out["level"] = level
    out["material"] = bool(main["verdict"] == "beats the baseline" and main["value"] >= MATERIAL_LOG_LOSS)
    out["last_fold_coefficients"] = last.coefficients() if last is not None else None
    out["last_fold_model_id"] = getattr(last, "id", None)
    if hasattr(last, "converged"):
        out["converged"] = bool(last.converged)
    return out


def run_beat(
    srows: Sequence[StreetRow],
    yahoo: Mapping[str, Sequence[YRow]],
    retrieved_at: datetime,
    *,
    min_train: int = MIN_TRAIN_ROWS,
) -> dict:
    tables = {names: signal_table(srows, yahoo, retrieved_at, names) for names in (PRIMARY_SIGNALS, SECONDARY_SIGNALS)}
    report: dict = {"rows": len(srows), "signals": {}, "models": []}
    for names, (_, audit) in tables.items():
        report["signals"]["+".join(names)] = audit
    for model_name, label, names, fit, level in SPECS:
        table = tables[names][0]
        res = _one(srows, yahoo, table, names, fit, level, min_train)
        report["models"].append({"model": model_name, "set": label, **res})
    report["guard_rejects"] = sum(a["guard_rejects"] for _, a in tables.values())
    return report


def format_beat(label: str, rep: dict) -> list[str]:
    lines = [f"== street beat, {label}: {rep['rows']} matched rows; guard rejects {rep['guard_rejects']} (must be 0)"]
    for m in rep["models"]:
        head = f"{m['model']} on {m['set']}"
        if "mean_log_loss" not in m:
            lines.append(f"  {head}: not enough data")
            continue
        ll, acc, d = m["mean_log_loss"], m["accuracy"], m["model_vs_own_rate"]
        lo, hi = d[m["level"]]
        dp = m["model_vs_pooled_rate"]
        lines += [
            f"  {head}: {m['n_scored']} rows, {m['quarters_scored']} quarters, {m['folds_scored']} folds; "
            f"beat rate {m['beat_rate']:.1%}",
            f"    log loss: model {ll['model']:.4f}; own rate (B1) {ll['own_rate']:.4f}; "
            f"pooled (B2) {ll['pooled']:.4f}; always beat {ll['always']:.4f}; last quarter {ll['last']:.4f}",
            f"    accuracy: model {acc['model']:.1%}; B1 {acc['own_rate']:.1%}; always beat {acc['always']:.1%}",
            f"    B1 minus model, log loss (positive favours the model): {d['value']:+.4f} "
            f"({m['level'][2:]}% CI {lo:+.4f} to {hi:+.4f}): {d['verdict']}"
            + ("; MATERIAL" if m["material"] else f" (a win needs at least {MATERIAL_LOG_LOSS:+.3f})"),
            f"    vs pooled (B2), reference only: {dp['value']:+.4f} "
            f"({dp[m['level']][0]:+.4f} to {dp[m['level']][1]:+.4f})",
        ]
    return lines
