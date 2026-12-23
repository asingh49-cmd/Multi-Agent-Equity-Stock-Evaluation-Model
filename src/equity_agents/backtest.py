"""Walk-forward backtest of the transparent models against the naive baselines (SPEC.md sections 7 and 9, step 3).

One fit per fold, on rows whose labels were known when the test quarter began, scored on that quarter's releases. The
features are the four code-only signals (``signals.FEATURES``), rebuilt for every row as of its own prediction time and
passed through ``splits.features_for``. Nothing was tuned: the signals, the regularisation and the minimum training size
are constants fixed before any result.

What this is and is not:

* **A reconstruction.** Prices and filings were fetched after the events, so every backtest signal is marked
  ``reconstructed`` and only checked for when it became public. Yahoo revises history, so this is weaker evidence than
  the forward log, which records the model's output before the outcome exists.
* **Compared on the same rows.** The baselines are scored on exactly the rows the model scored.
* **A fixed verdict rule.** "Beats" means the 95% interval of the paired difference (resampled by quarter, because
  rows within a quarter share market conditions) lies entirely above zero; "worse" entirely below; otherwise the
  difference is not distinguishable from zero. A model that does not beat a baseline is reported as not beating it.
* **Small.** About nine names. Intervals are wide and the effective sample is smaller than the row count.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime

import numpy as np

from equity_agents.baselines import majority_class, previous_row, wilson
from equity_agents.dataset import RETURN, SUE, Row
from equity_agents.model import CLASSES, RidgeModel, SoftmaxModel
from equity_agents.prices import PricePull, sector_etf
from equity_agents.signals import (
    FEATURES,
    MAGNITUDE_FEATURES,
    SUE_CLIP,
    build_magnitude_signals,
    build_signals,
    complete,
    values,
)
from equity_agents.splits import MIN_TRAIN_ROWS, features_for, quarter_of, walk_forward

MIN_FIT_ROWS = 30  # complete training rows needed before a fold is scored
MIN_NAMES_FOR_IC = 4  # a quarter with fewer scored names has no meaningful cross-section
MIN_NAMES_FOR_CAPTURE = 6  # top-3 capture needs a cross-section where picking 3 is not most of it
CAPTURE_K = 3
SIZE_OFFSET = 0.01  # the size model is fitted to log(|excess return| + this)
BOOTSTRAP = 2000
SEED = 20261223


# --- inputs -------------------------------------------------------------------------------------------------


def signal_table(
    rows: Sequence[Row],
    pulls: dict[str, PricePull],
    rows_retrieved_at: datetime,
    *,
    builder: Callable = build_signals,
    names: Sequence[str] = FEATURES,
) -> tuple[dict[str, dict[str, float]], dict]:
    """``{release_accession: signal values}`` for rows whose signals are all present, plus an audit of the rest.

    Each row is built as of its own prediction time from the company's other rows and the price pulls, then passed
    through the point-in-time guard. ``audit["guard_rejects"]`` must be zero: a non-zero count means a signal reached
    past its release and is a bug, not a result.
    """
    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        by_ticker[r.ticker].append(r)
    table: dict[str, dict[str, float]] = {}
    missing: Counter[str] = Counter()
    rejects = 0
    for r in rows:
        etf_name = sector_etf(r.ticker)
        feats = builder(
            r.ticker,
            by_ticker[r.ticker],
            pulls.get(r.ticker),
            pulls.get(etf_name),
            r.prediction_time,
            rows_retrieved_at=rows_retrieved_at,
        )
        kept, rejected = features_for(r, feats)
        rejects += len(rejected)
        vals = values(kept, names)
        if complete(vals, names):
            table[r.release_accession] = vals
        else:
            missing.update(n for n in names if n not in vals)
    audit = {"rows": len(rows), "complete": len(table), "missing_by_signal": dict(missing), "guard_rejects": rejects}
    return table, audit


# --- statistics ---------------------------------------------------------------------------------------------


def rankdata(a: Sequence[float]) -> np.ndarray:
    """Ranks starting at 1, ties averaged."""
    a = np.asarray(a, dtype=float)
    sorter = np.argsort(a, kind="mergesort")
    inv = np.empty_like(sorter)
    inv[sorter] = np.arange(len(a))
    s = a[sorter]
    first = np.r_[True, s[1:] != s[:-1]]
    dense = first.cumsum()[inv]
    bounds = np.r_[np.nonzero(first)[0], len(first)]
    return 0.5 * (bounds[dense] + bounds[dense - 1] + 1)


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    rx, ry = rankdata(x), rankdata(y)
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def cluster_mean_ci(clusters: dict[str, list[float]], *, seed: int = SEED, n: int = BOOTSTRAP) -> dict:
    """Mean of all values and its 95% interval from resampling whole clusters (quarters) with replacement."""
    keys = sorted(clusters)
    if not keys:
        return {"value": None, "ci95": None, "n": 0, "clusters": 0}
    sums = np.array([sum(clusters[k]) for k in keys])
    counts = np.array([len(clusters[k]) for k in keys], dtype=float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(keys), size=(n, len(keys)))
    boot = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    lo, hi = np.percentile(boot, [2.5, 97.5])
    return {
        "value": float(sums.sum() / counts.sum()),
        "ci95": [float(lo), float(hi)],
        "n": int(counts.sum()),
        "clusters": len(keys),
    }


def verdict(ci: dict) -> str:
    """The fixed reading rule for a paired difference (model minus baseline, higher is better)."""
    if ci["ci95"] is None:
        return "not enough data"
    lo, hi = ci["ci95"]
    if lo > 0:
        return "beats the baseline"
    if hi < 0:
        return "worse than the baseline"
    return "not distinguishable from the baseline"


def _by_quarter(records: list[dict], f: Callable[[dict], float]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(list)
    for r in records:
        out[r["quarter"]].append(f(r))
    return out


def _acc(hits: Sequence[bool]) -> dict:
    k, n = int(sum(hits)), len(hits)
    lo, hi = wilson(k, n)
    return {"correct": k, "n": n, "accuracy": (k / n if n else None), "ci95": [round(lo, 3), round(hi, 3)]}


def _quarter_ics(records: list[dict], score_key: str, truth_key: str) -> dict[str, float]:
    """Cross-sectional Spearman between a score and the outcome, per quarter with enough names."""
    per_q: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        per_q[r["quarter"]].append(r)
    out = {}
    for q, rs in per_q.items():
        if len(rs) >= MIN_NAMES_FOR_IC:
            rho = spearman([r[score_key] for r in rs], [r[truth_key] for r in rs])
            if rho is not None:
                out[q] = rho
    return out


def _ic(records: list[dict], score_key: str, truth_key: str) -> dict:
    """Mean over quarters of the cross-sectional Spearman between score and outcome."""
    ics = _quarter_ics(records, score_key, truth_key)
    ci = cluster_mean_ci({q: [v] for q, v in ics.items()})
    return {**ci, "quarters_with_a_cross_section": len(ics), "quarters_scored": len({r["quarter"] for r in records})}


def _ic_difference(records: list[dict], a_key: str, b_key: str, truth_key: str) -> dict:
    """Per-quarter rank correlation of score ``a`` minus that of score ``b``, averaged, with its interval."""
    a, b = _quarter_ics(records, a_key, truth_key), _quarter_ics(records, b_key, truth_key)
    ci = cluster_mean_ci({q: [a[q] - b[q]] for q in a if q in b})
    return {**ci, "verdict": verdict(ci)}


# --- the two targets ----------------------------------------------------------------------------------------


def _hit(r: dict, key: str) -> float:
    return float(r[key] == r["truth"])


def _positive(x: float) -> bool:
    return x > 0


def _sign_hit(r: dict, key: str) -> float:
    return float(_positive(r[key]) == _positive(r["truth"]))


def backtest_sue(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in sorted((r for r in rows if r.sue_usable), key=lambda r: r.release_published_at):
        by_ticker[r.ticker].append(r)
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model: SoftmaxModel | None = None
    for fold in walk_forward(rows, SUE, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = SoftmaxModel.fit([v for _, v in train], [r.sue_label for r, _ in train], FEATURES)
        last_model = model
        folds_used += 1
        major = majority_class(fold.train)
        test = [(r, table[r.release_accession]) for r in fold.test if r.release_accession in table]
        if not test:
            continue
        v = [t[1] for t in test]
        score, pred = model.score(v), model.predict_class(v)
        for (r, _), s, p in zip(test, score, pred, strict=True):
            prev = previous_row(r, by_ticker, SUE)
            recs.append(
                {
                    "ticker": r.ticker,
                    "quarter": quarter_of(r.release_published_at),
                    "truth": r.sue_label,
                    "sue": max(-SUE_CLIP, min(SUE_CLIP, r.sue_value)),
                    "score": float(s),
                    "last_sue": table[r.release_accession]["last_sue"],
                    "pred": p,
                    "majority": major,
                    "last": prev.sue_label if prev else None,
                }
            )
    common = [r for r in recs if r["last"] is not None]
    d_last = cluster_mean_ci(_by_quarter(common, lambda r: _hit(r, "pred") - _hit(r, "last")))
    d_major = cluster_mean_ci(_by_quarter(common, lambda r: _hit(r, "pred") - _hit(r, "majority")))
    return {
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "n_common": len(common),
        "model_all_scored": _acc([r["pred"] == r["truth"] for r in recs]),
        "on_the_same_rows": {
            "model": _acc([r["pred"] == r["truth"] for r in common]),
            "always_most_common_class": _acc([r["majority"] == r["truth"] for r in common]),
            "same_class_as_last_quarter": _acc([r["last"] == r["truth"] for r in common]),
        },
        "model_minus_last_quarter": {**d_last, "verdict": verdict(d_last)},
        "model_minus_most_common": {**d_major, "verdict": verdict(d_major)},
        "rank_correlation_with_realised_sue": _ic(recs, "score", "sue"),
        "rank_correlation_of_last_sue_alone": _ic(recs, "last_sue", "sue"),
        "rank_correlation_model_minus_last_sue": _ic_difference(recs, "score", "last_sue", "sue"),
        "predicted_class_counts": dict(Counter(r["pred"] for r in recs)),
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
        "converged": bool(last_model.converged) if last_model else None,
    }


def backtest_return(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in sorted((r for r in rows if r.return_usable), key=lambda r: r.release_published_at):
        by_ticker[r.ticker].append(r)
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model: RidgeModel | None = None
    for fold in walk_forward(rows, RETURN, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = RidgeModel.fit([v for _, v in train], [r.excess_return for r, _ in train], FEATURES)
        last_model = model
        folds_used += 1
        test = [(r, table[r.release_accession]) for r in fold.test if r.release_accession in table]
        if not test:
            continue
        pred = model.predict([t[1] for t in test])
        for (r, _), p in zip(test, pred, strict=True):
            prev = previous_row(r, by_ticker, RETURN)
            recs.append(
                {
                    "ticker": r.ticker,
                    "quarter": quarter_of(r.release_published_at),
                    "truth": r.excess_return,
                    "pred": float(p),
                    "last": prev.excess_return if prev else None,
                }
            )
    common = [r for r in recs if r["last"] is not None]
    d_mae = cluster_mean_ci(_by_quarter(recs, lambda r: abs(r["truth"]) - abs(r["truth"] - r["pred"])))
    d_sign = cluster_mean_ci(_by_quarter(common, lambda r: _sign_hit(r, "pred") - _sign_hit(r, "last")))
    return {
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "n_common": len(common),
        "mean_abs_excess_return_predict_zero": float(np.mean([abs(r["truth"]) for r in recs])) if recs else None,
        "mean_abs_error_model": float(np.mean([abs(r["truth"] - r["pred"]) for r in recs])) if recs else None,
        "zero_minus_model_abs_error": {**d_mae, "verdict": verdict(d_mae)},
        "sign_accuracy": {
            "model": _acc([bool(_sign_hit(r, "pred")) for r in common]),
            "sign_of_last_reaction": _acc([bool(_sign_hit(r, "last")) for r in common]),
        },
        "model_minus_last_sign": {**d_sign, "verdict": verdict(d_sign)},
        "rank_correlation_with_realised_return": _ic(recs, "pred", "truth"),
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
    }


def top_capture(records: list[dict], key: str, truth_key: str) -> dict:
    """In quarters with enough names, how many of the ``CAPTURE_K`` names ranked highest by ``key`` were among the
    ``CAPTURE_K`` highest by the outcome, against what chance alone would capture (K * K / names)."""
    per_q: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        per_q[r["quarter"]].append(r)
    got, chance = [], []
    for rs in per_q.values():
        if len(rs) < MIN_NAMES_FOR_CAPTURE:
            continue
        top = {r["ticker"] for r in sorted(rs, key=lambda r: (-r[key], r["ticker"]))[:CAPTURE_K]}
        real = {r["ticker"] for r in sorted(rs, key=lambda r: (-r[truth_key], r["ticker"]))[:CAPTURE_K]}
        got.append(len(top & real))
        chance.append(CAPTURE_K * CAPTURE_K / len(rs))
    return {
        "quarters": len(got),
        "mean_captured": float(np.mean(got)) if got else None,
        "chance": float(np.mean(chance)) if chance else None,
        "k": CAPTURE_K,
    }


def backtest_magnitude(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    """Reaction size (|5-day excess return|), as pre-registered in docs/eval_log.md on 2026-12-24."""
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model: RidgeModel | None = None
    for fold in walk_forward(rows, RETURN, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = RidgeModel.fit(
            [v for _, v in train], [math.log(abs(r.excess_return) + SIZE_OFFSET) for r, _ in train], MAGNITUDE_FEATURES
        )
        last_model = model
        folds_used += 1
        pool = float(np.mean([abs(r.excess_return) for r in fold.train]))
        test = [(r, table[r.release_accession]) for r in fold.test if r.release_accession in table]
        if not test:
            continue
        pred = model.predict([t[1] for t in test])
        for (r, v), p in zip(test, pred, strict=True):
            recs.append(
                {
                    "ticker": r.ticker,
                    "quarter": quarter_of(r.release_published_at),
                    "m": abs(r.excess_return),
                    "pred": max(math.exp(float(p)) - SIZE_OFFSET, 0.0),
                    "b_name": v["mean_abs_reaction_all"],
                    "b_pool": pool,
                    "b_last": v["last_abs_reaction"],
                }
            )

    def better(base: str) -> Callable[[dict], float]:
        """Positive when the model's absolute error is smaller than the baseline's."""
        return lambda r: abs(r["m"] - r[base]) - abs(r["m"] - r["pred"])

    def mae(key: str) -> float | None:
        return float(np.mean([abs(r["m"] - r[key]) for r in recs])) if recs else None

    primary = cluster_mean_ci(_by_quarter(recs, better("b_name")))
    return {
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "mean_abs_size": float(np.mean([r["m"] for r in recs])) if recs else None,
        "mae": {k: mae(k) for k in ("pred", "b_name", "b_pool", "b_last")},
        "primary_model_vs_name_mean": {**primary, "verdict": verdict(primary)},
        "secondary": {
            "model_vs_pooled_mean": _verdicted(cluster_mean_ci(_by_quarter(recs, better("b_pool")))),
            "model_vs_last_size": _verdicted(cluster_mean_ci(_by_quarter(recs, better("b_last")))),
            "rank_correlation_model": _ic(recs, "pred", "m"),
            "rank_correlation_name_mean": _ic(recs, "b_name", "m"),
            "rank_correlation_model_minus_name_mean": _ic_difference(recs, "pred", "b_name", "m"),
            "top3_capture_model": top_capture(recs, "pred", "m"),
            "top3_capture_name_mean": top_capture(recs, "b_name", "m"),
        },
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
    }


def _verdicted(ci: dict) -> dict:
    return {**ci, "verdict": verdict(ci)}


def run_backtest(
    rows: Sequence[Row], pulls: dict[str, PricePull], rows_retrieved_at: datetime, *, min_train: int = MIN_TRAIN_ROWS
) -> dict:
    table, audit = signal_table(rows, pulls, rows_retrieved_at)
    mag_table, mag_audit = signal_table(
        rows, pulls, rows_retrieved_at, builder=build_magnitude_signals, names=MAGNITUDE_FEATURES
    )
    audit = {
        **audit,
        "magnitude": mag_audit,
        "guard_rejects": audit["guard_rejects"] + mag_audit["guard_rejects"],
    }
    return {
        "design": {
            "signals": list(FEATURES),
            "features_tried": len(FEATURES),
            "models_tried": {"sue": "softmax regression, L2 = 1.0", "return": "ridge regression, L2 = 1.0"},
            "tuning": "none: every setting is a constant fixed before any result",
            "min_train_rows": min_train,
            "min_complete_rows_to_fit": MIN_FIT_ROWS,
            "bootstrap": {"resamples": BOOTSTRAP, "seed": SEED, "unit": "calendar quarter of the release"},
            "reconstructed": "prices and filings were fetched after the events; see the module docstring",
            "magnitude": {
                "signals": list(MAGNITUDE_FEATURES),
                "model": "ridge regression on log(|excess return| + 0.01), L2 = 1.0",
                "pre_registered": "docs/eval_log.md, 2026-12-24, before any result",
            },
        },
        "signals": audit,
        "sue": backtest_sue(rows, table, min_train=min_train),
        "return": backtest_return(rows, table, min_train=min_train),
        "magnitude": backtest_magnitude(rows, mag_table, min_train=min_train),
        "classes": list(CLASSES),
    }


# --- text ---------------------------------------------------------------------------------------------------


def _p(a: dict) -> str:
    if a["accuracy"] is None:
        return "n/a"
    return f"{a['accuracy']:.1%} ({a['ci95'][0]:.1%} to {a['ci95'][1]:.1%}, n={a['n']})"


def _pts(x: float, digits: int = 1) -> str:
    return f"{x * 100:+.{digits}f} pts"


def _d(ci: dict, digits: int = 1) -> str:
    if ci["value"] is None:
        return "n/a"
    lo, hi = ci["ci95"]
    return (
        f"{_pts(ci['value'], digits)} (95% CI {_pts(lo, digits)} to {_pts(hi, digits)}; {ci['clusters']} quarters)"
        f" -> {ci['verdict']}"
    )


def _ic_line(label: str, ic: dict) -> str:
    if ic["value"] is None:
        return f"    {label}: not enough quarters with a cross-section"
    return (
        f"    {label}: {ic['value']:+.3f} (95% CI {ic['ci95'][0]:+.3f} to {ic['ci95'][1]:+.3f}; "
        f"{ic['quarters_with_a_cross_section']} quarters)"
    )


def _ic_diff(ci: dict) -> str:
    if ci["value"] is None:
        return "n/a"
    return (
        f"{ci['value']:+.3f} (95% CI {ci['ci95'][0]:+.3f} to {ci['ci95'][1]:+.3f}; {ci['clusters']} quarters)"
        f" -> {ci['verdict']}"
    )


def _capture(c: dict) -> str:
    if c["mean_captured"] is None:
        return "n/a"
    return f"{c['mean_captured']:.2f} of {c['k']}"


def _magnitude_lines(m: dict) -> list[str]:
    if not m["n_scored"]:
        return ["  reaction size: nothing scored yet"]
    e, sec = m["mae"], m["secondary"]
    cap_m, cap_b = sec["top3_capture_model"], sec["top3_capture_name_mean"]
    lines = [
        f"  reaction size, |5-day excess return| (pre-registered 2026-12-24): {m['n_scored']} rows scored over "
        f"{m['folds_scored']} quarters; mean size {m['mean_abs_size']:.2%}",
        f"    mean absolute error: model {e['pred']:.2%}; company's own average {e['b_name']:.2%}; "
        f"pooled mean {e['b_pool']:.2%}; last size {e['b_last']:.2%}",
        f"    PRIMARY, model better than company's own average (error difference): "
        f"{_d(m['primary_model_vs_name_mean'], 2)}",
        f"    secondary, vs pooled mean: {_d(sec['model_vs_pooled_mean'], 2)}",
        f"    secondary, vs last size:   {_d(sec['model_vs_last_size'], 2)}",
        _ic_line("rank correlation with realised size, model", sec["rank_correlation_model"]),
        _ic_line("same, company's own average", sec["rank_correlation_name_mean"]),
        f"    model minus company's own average: {_ic_diff(sec['rank_correlation_model_minus_name_mean'])}",
    ]
    if cap_m["mean_captured"] is not None:
        lines.append(
            f"    top-{cap_m['k']} capture over {cap_m['quarters']} quarters: model {_capture(cap_m)}, "
            f"company's own average {_capture(cap_b)}, chance {cap_m['chance']:.2f}"
        )
    return lines


def format_backtest(rep: dict) -> list[str]:
    d, sg, s, r = rep["design"], rep["signals"], rep["sue"], rep["return"]
    lines = [
        f"walk-forward backtest: {d['features_tried']} signals ({', '.join(d['signals'])}), "
        "one fit per quarter, no tuning",
        f"  a reconstruction (data was fetched after the events). signals complete for {sg['complete']} of "
        f"{sg['rows']} rows; point-in-time guard rejects: {sg['guard_rejects']} (must be 0)",
    ]
    if not s["n_scored"]:
        lines.append("  SUE class: nothing scored yet")
    else:
        w = s["on_the_same_rows"]
        lines += [
            f"  SUE class: {s['n_scored']} rows scored over {s['folds_scored']} quarters; paired on {s['n_common']}",
            f"    model                       {_p(w['model'])}",
            f"    same class as last quarter  {_p(w['same_class_as_last_quarter'])}",
            f"    most common class           {_p(w['always_most_common_class'])}",
            f"    model minus last quarter: {_d(s['model_minus_last_quarter'])}",
            f"    model minus most common:  {_d(s['model_minus_most_common'])}",
            _ic_line("mean quarterly rank correlation, score vs realised SUE", s["rank_correlation_with_realised_sue"]),
            _ic_line("same, ranking by last quarter's SUE alone", s["rank_correlation_of_last_sue_alone"]),
            f"    model minus last-SUE-alone rank correlation: {_ic_diff(s['rank_correlation_model_minus_last_sue'])}",
            f"    predicted classes: {s['predicted_class_counts']}",
        ]
    if not r["n_scored"]:
        lines.append("  5-day excess return: nothing scored yet")
    else:
        sa = r["sign_accuracy"]
        lines += [
            f"  5-day excess return: {r['n_scored']} rows scored over {r['folds_scored']} quarters; "
            f"paired on {r['n_common']}",
            f"    mean absolute error: model {r['mean_abs_error_model']:.2%} vs predict-zero "
            f"{r['mean_abs_excess_return_predict_zero']:.2%}",
            f"    predict-zero error minus model error: {_d(r['zero_minus_model_abs_error'], 2)}",
            f"    sign accuracy: model {_p(sa['model'])}; sign of last reaction {_p(sa['sign_of_last_reaction'])}",
            f"    model minus last sign: {_d(r['model_minus_last_sign'])}",
            _ic_line(
                "mean quarterly rank correlation, prediction vs realised return",
                r["rank_correlation_with_realised_return"],
            ),
        ]
    lines += _magnitude_lines(rep["magnitude"])
    lines.append("  Intervals resample whole quarters; about nine names, so the effective sample is below the n shown.")
    return lines
