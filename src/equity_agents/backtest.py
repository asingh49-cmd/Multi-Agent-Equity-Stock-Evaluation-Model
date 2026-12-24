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
from equity_agents.intraday import INTRADAY_FEATURES, SessionDay, build_intraday_signals
from equity_agents.model import (
    CLASSES,
    FOREST_PARAMS,
    TREE_PARAMS,
    ForestClassifierModel,
    ForestRegressorModel,
    RidgeModel,
    SoftmaxModel,
    TreeClassifierModel,
    TreeRegressorModel,
)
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
    """Mean of all values and its 95% and 99% intervals from resampling whole clusters (quarters) with replacement."""
    keys = sorted(clusters)
    if not keys:
        return {"value": None, "ci95": None, "ci99": None, "n": 0, "clusters": 0}
    sums = np.array([sum(clusters[k]) for k in keys])
    counts = np.array([len(clusters[k]) for k in keys], dtype=float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(keys), size=(n, len(keys)))
    boot = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    lo, hi = np.percentile(boot, [2.5, 97.5])
    lo99, hi99 = np.percentile(boot, [0.5, 99.5])
    return {
        "value": float(sums.sum() / counts.sum()),
        "ci95": [float(lo), float(hi)],
        "ci99": [float(lo99), float(hi99)],
        "n": int(counts.sum()),
        "clusters": len(keys),
    }


def verdict(ci: dict, level: str = "ci95") -> str:
    """The fixed reading rule for a paired difference (model minus baseline, higher is better).

    ``level`` is ``"ci95"`` for the single-comparison models and ``"ci99"`` for the tree family, which makes six
    comparisons at once (pre-registered in docs/eval_log.md).
    """
    if ci.get(level) is None:
        return "not enough data"
    lo, hi = ci[level]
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


def _ic_difference(records: list[dict], a_key: str, b_key: str, truth_key: str, level: str = "ci95") -> dict:
    """Per-quarter rank correlation of score ``a`` minus that of score ``b``, averaged, with its interval."""
    a, b = _quarter_ics(records, a_key, truth_key), _quarter_ics(records, b_key, truth_key)
    ci = cluster_mean_ci({q: [a[q] - b[q]] for q in a if q in b})
    return {**ci, "verdict": verdict(ci, level)}


# --- the two targets ----------------------------------------------------------------------------------------


def _hit(r: dict, key: str) -> float:
    return float(r[key] == r["truth"])


def _positive(x: float) -> bool:
    return x > 0


def _sign_hit(r: dict, key: str) -> float:
    return float(_positive(r[key]) == _positive(r["truth"]))


def backtest_sue(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    return _sue(rows, table, min_train, SoftmaxModel, "ci95")[0]


def _sue(rows: Sequence[Row], table: dict[str, dict], min_train: int, model_cls, level: str) -> tuple[dict, list[dict]]:
    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in sorted((r for r in rows if r.sue_usable), key=lambda r: r.release_published_at):
        by_ticker[r.ticker].append(r)
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model = None
    for fold in walk_forward(rows, SUE, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = model_cls.fit([v for _, v in train], [r.sue_label for r, _ in train], FEATURES)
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
                    "acc": r.release_accession,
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
    report = {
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
        "model_minus_last_quarter": {**d_last, "verdict": verdict(d_last, level)},
        "model_minus_most_common": {**d_major, "verdict": verdict(d_major, level)},
        "rank_correlation_with_realised_sue": _ic(recs, "score", "sue"),
        "rank_correlation_of_last_sue_alone": _ic(recs, "last_sue", "sue"),
        "rank_correlation_model_minus_last_sue": _ic_difference(recs, "score", "last_sue", "sue", level),
        "predicted_class_counts": dict(Counter(r["pred"] for r in recs)),
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
        "converged": bool(last_model.converged) if last_model else None,
    }
    return report, recs


def backtest_return(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    return _return(rows, table, min_train, RidgeModel, "ci95")[0]


def _return(
    rows: Sequence[Row], table: dict[str, dict], min_train: int, model_cls, level: str
) -> tuple[dict, list[dict]]:
    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in sorted((r for r in rows if r.return_usable), key=lambda r: r.release_published_at):
        by_ticker[r.ticker].append(r)
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model = None
    for fold in walk_forward(rows, RETURN, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = model_cls.fit([v for _, v in train], [r.excess_return for r, _ in train], FEATURES)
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
                    "acc": r.release_accession,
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
    report = {
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "n_common": len(common),
        "mean_abs_excess_return_predict_zero": float(np.mean([abs(r["truth"]) for r in recs])) if recs else None,
        "mean_abs_error_model": float(np.mean([abs(r["truth"] - r["pred"]) for r in recs])) if recs else None,
        "zero_minus_model_abs_error": {**d_mae, "verdict": verdict(d_mae, level)},
        "sign_accuracy": {
            "model": _acc([bool(_sign_hit(r, "pred")) for r in common]),
            "sign_of_last_reaction": _acc([bool(_sign_hit(r, "last")) for r in common]),
        },
        "model_minus_last_sign": {**d_sign, "verdict": verdict(d_sign, level)},
        "rank_correlation_with_realised_return": _ic(recs, "pred", "truth"),
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
    }
    return report, recs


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
    """Reaction size (|5-day excess return|), as pre-registered in docs/eval_log.md on 2026-12-23."""
    return _magnitude(rows, table, min_train, RidgeModel, "ci95")[0]


def _magnitude(
    rows: Sequence[Row],
    table: dict[str, dict],
    min_train: int,
    model_cls,
    level: str,
    names: Sequence[str] = MAGNITUDE_FEATURES,
) -> tuple[dict, list[dict]]:
    recs: list[dict] = []
    folds_used = skipped = 0
    last_model = None
    for fold in walk_forward(rows, RETURN, min_train=min_train):
        train = [(r, table[r.release_accession]) for r in fold.train if r.release_accession in table]
        if len(train) < MIN_FIT_ROWS:
            skipped += 1
            continue
        model = model_cls.fit(
            [v for _, v in train], [math.log(abs(r.excess_return) + SIZE_OFFSET) for r, _ in train], names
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
                    "acc": r.release_accession,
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
    report = {
        "folds_scored": folds_used,
        "folds_skipped_too_few_complete_rows": skipped,
        "n_scored": len(recs),
        "mean_abs_size": float(np.mean([r["m"] for r in recs])) if recs else None,
        "mae": {k: mae(k) for k in ("pred", "b_name", "b_pool", "b_last")},
        "primary_model_vs_name_mean": {**primary, "verdict": verdict(primary, level)},
        "secondary": {
            "model_vs_pooled_mean": _verdicted(cluster_mean_ci(_by_quarter(recs, better("b_pool"))), level),
            "model_vs_last_size": _verdicted(cluster_mean_ci(_by_quarter(recs, better("b_last"))), level),
            "rank_correlation_model": _ic(recs, "pred", "m"),
            "rank_correlation_name_mean": _ic(recs, "b_name", "m"),
            "rank_correlation_model_minus_name_mean": _ic_difference(recs, "pred", "b_name", "m", level),
            "top3_capture_model": top_capture(recs, "pred", "m"),
            "top3_capture_name_mean": top_capture(recs, "b_name", "m"),
        },
        "last_fold_coefficients": last_model.coefficients() if last_model else None,
        "last_fold_model_id": last_model.id if last_model else None,
    }
    return report, recs


def _verdicted(ci: dict, level: str = "ci95") -> dict:
    return {**ci, "verdict": verdict(ci, level)}


# --- the tree family (pre-registered in docs/eval_log.md, 2026-12-23) -------------------------------------------

FAMILIES = {
    "tree": (TreeClassifierModel, TreeRegressorModel),
    "forest": (ForestClassifierModel, ForestRegressorModel),
}
FAMILY_LEVEL = "ci99"  # six primary comparisons at once, so the verdict uses the 99% interval


def _paired_vs(recs_a: list[dict], recs_b: list[dict], f: Callable[[dict, dict], float]) -> dict:
    """Mean of ``f(a, b)`` over rows both scored (positive: ``a`` is better), by quarter, with the family's verdict."""
    other = {r["acc"]: r for r in recs_b}
    clusters: dict[str, list[float]] = defaultdict(list)
    for a in recs_a:
        b = other.get(a["acc"])
        if b is not None:
            clusters[a["quarter"]].append(f(a, b))
    ci = cluster_mean_ci(clusters)
    return {**ci, "verdict": verdict(ci, FAMILY_LEVEL)}


def run_tree_family(
    rows: Sequence[Row],
    pulls: dict[str, PricePull],
    rows_retrieved_at: datetime,
    *,
    min_train: int = MIN_TRAIN_ROWS,
) -> dict:
    """Trees and a forest on the same three targets, each against its pre-named baseline and the linear model."""
    table, _ = signal_table(rows, pulls, rows_retrieved_at)
    mag_table, _ = signal_table(
        rows, pulls, rows_retrieved_at, builder=build_magnitude_signals, names=MAGNITUDE_FEATURES
    )
    lin_sue = _sue(rows, table, min_train, SoftmaxModel, FAMILY_LEVEL)[1]
    lin_ret = _return(rows, table, min_train, RidgeModel, FAMILY_LEVEL)[1]
    lin_mag = _magnitude(rows, mag_table, min_train, RidgeModel, FAMILY_LEVEL)[1]
    out: dict = {
        "design": {
            "interval": "99% for every verdict here: six primary comparisons (two model classes, three targets)",
            "tree": TREE_PARAMS,
            "forest": FOREST_PARAMS,
            "tuning": "none; the hyper-parameters are fixed constants",
        }
    }
    for name, (clf, reg) in FAMILIES.items():
        sue_rep, sue_recs = _sue(rows, table, min_train, clf, FAMILY_LEVEL)
        ret_rep, ret_recs = _return(rows, table, min_train, reg, FAMILY_LEVEL)
        mag_rep, mag_recs = _magnitude(rows, mag_table, min_train, reg, FAMILY_LEVEL)
        out[name] = {
            "sue": sue_rep,
            "return": ret_rep,
            "magnitude": mag_rep,
            "versus_linear": {
                "sue_accuracy": _paired_vs(sue_recs, lin_sue, lambda a, b: _hit(a, "pred") - _hit(b, "pred")),
                "return_abs_error": _paired_vs(
                    ret_recs, lin_ret, lambda a, b: abs(b["truth"] - b["pred"]) - abs(a["truth"] - a["pred"])
                ),
                "size_abs_error": _paired_vs(
                    mag_recs, lin_mag, lambda a, b: abs(b["m"] - b["pred"]) - abs(a["m"] - a["pred"])
                ),
            },
        }
    return out


# --- the intraday-data experiment (pre-registered in docs/eval_log.md, 2026-12-23) ---------------------------

INTRADAY_ALL = (*MAGNITUDE_FEATURES, *INTRADAY_FEATURES)


def intraday_table(
    rows: Sequence[Row],
    pulls: dict[str, PricePull],
    rows_retrieved_at: datetime,
    sessions: dict[str, list[SessionDay]],
    sessions_retrieved_at: dict[str, datetime],
) -> tuple[dict[str, dict[str, float]], dict]:
    """Rows that have all eleven signals (the five daily size signals and the six intraday ones)."""

    def builder(ticker, history, stock, etf, as_of, *, rows_retrieved_at):
        feats = build_magnitude_signals(ticker, history, stock, etf, as_of, rows_retrieved_at=rows_retrieved_at)
        feats += build_intraday_signals(
            ticker,
            sessions.get(ticker, []),
            as_of,
            retrieved_at=sessions_retrieved_at.get(ticker, rows_retrieved_at),
        )
        return feats

    return signal_table(rows, pulls, rows_retrieved_at, builder=builder, names=INTRADAY_ALL)


def backtest_intraday(rows: Sequence[Row], table: dict[str, dict], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    """Forest on the daily size signals (A) against the same forest with six intraday signals added (B), same rows.

    One primary comparison at 95%: A's absolute error minus B's, paired, resampled by quarter.
    """
    rep_a, recs_a = _magnitude(rows, table, min_train, ForestRegressorModel, "ci95", names=MAGNITUDE_FEATURES)
    rep_b, recs_b = _magnitude(rows, table, min_train, ForestRegressorModel, "ci95", names=INTRADAY_ALL)
    a_by = {r["acc"]: r for r in recs_a}
    merged = [{**b, "pred_a": a_by[b["acc"]]["pred"], "pred_b": b["pred"]} for b in recs_b if b["acc"] in a_by]
    primary = cluster_mean_ci(_by_quarter(merged, lambda r: abs(r["m"] - r["pred_a"]) - abs(r["m"] - r["pred_b"])))
    return {
        "n_scored": len(merged),
        "daily_only": {k: rep_a[k] for k in ("folds_scored", "n_scored", "mae", "last_fold_coefficients")},
        "daily_plus_intraday": {k: rep_b[k] for k in ("folds_scored", "n_scored", "mae", "last_fold_coefficients")},
        "primary_b_vs_a": {**primary, "verdict": verdict(primary)},
        "secondary": {
            "b_vs_company_average": rep_b["primary_model_vs_name_mean"],
            "rank_correlation_a": _ic(merged, "pred_a", "m"),
            "rank_correlation_b": _ic(merged, "pred_b", "m"),
            "rank_correlation_company_average": _ic(merged, "b_name", "m"),
            "rank_correlation_b_minus_a": _ic_difference(merged, "pred_b", "pred_a", "m"),
            "top3_capture_a": top_capture(merged, "pred_a", "m"),
            "top3_capture_b": top_capture(merged, "pred_b", "m"),
            "top3_capture_company_average": top_capture(merged, "b_name", "m"),
        },
    }


def format_intraday(rep: dict) -> list[str]:
    if not rep["n_scored"]:
        return ["intraday experiment: nothing scored (too few rows with all eleven signals)"]
    a, b, sec = rep["daily_only"], rep["daily_plus_intraday"], rep["secondary"]
    lines = [
        "intraday-data experiment, pre-registered 2026-12-23: random forest on reaction size, "
        f"{rep['n_scored']} rows scored over {b['folds_scored']} quarters (single-venue minute bars)",
        f"  mean absolute error: A daily signals {a['mae']['pred']:.2%}; B daily + intraday {b['mae']['pred']:.2%}; "
        f"company's own average {b['mae']['b_name']:.2%}",
        f"  PRIMARY, B better than A (error difference): {_d(rep['primary_b_vs_a'], 2)}",
        f"  secondary, B better than the company's own average: {_d(sec['b_vs_company_average'], 2)}",
        _ic_line("rank correlation with realised size, A", sec["rank_correlation_a"]),
        _ic_line("same, B", sec["rank_correlation_b"]),
        _ic_line("same, company's own average", sec["rank_correlation_company_average"]),
        f"    B minus A: {_ic_diff(sec['rank_correlation_b_minus_a'])}",
    ]
    ca, cb, cn = sec["top3_capture_a"], sec["top3_capture_b"], sec["top3_capture_company_average"]
    if cb["mean_captured"] is not None:
        lines.append(
            f"    top-3 capture over {cb['quarters']} quarters: A {_capture(ca)}, B {_capture(cb)}, "
            f"company's own average {_capture(cn)}, chance {cb['chance']:.2f}"
        )
    return lines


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
                "pre_registered": "docs/eval_log.md, 2026-12-23, before any result",
            },
        },
        "signals": audit,
        "sue": backtest_sue(rows, table, min_train=min_train),
        "return": backtest_return(rows, table, min_train=min_train),
        "magnitude": backtest_magnitude(rows, mag_table, min_train=min_train),
        "classes": list(CLASSES),
    }


# --- materiality (pre-registered for the larger-universe replication, docs/eval_log.md 2026-12-23) -----------------

MATERIAL_SUE_ACCURACY = 0.02  # points of accuracy, as a fraction
MATERIAL_ERROR = 0.0010  # 0.10 percentage points of mean absolute error, as a fraction


def materiality_table(report: dict) -> list[dict]:
    """One line per primary comparison: its interval, the fixed verdict, and whether the gain is large enough to matter.

    A comparison is material only if the verdict is "beats the baseline" *and* the point estimate clears the threshold
    fixed before the result. The linear models are read at 95%, the tree family at 99%, as pre-registered.
    """
    blocks = [("linear", report["sue"], report["return"], report["magnitude"])]
    for name, fam in report.get("tree_family", {}).items():
        if name != "design":
            blocks.append((name, fam["sue"], fam["return"], fam["magnitude"]))
    out = []
    for model, sue_r, ret_r, mag_r in blocks:
        for target, cmp, threshold, baseline in (
            ("SUE class", sue_r["model_minus_last_quarter"], MATERIAL_SUE_ACCURACY, "same class as last quarter"),
            ("signed return", ret_r["zero_minus_model_abs_error"], MATERIAL_ERROR, "predict zero"),
            ("reaction size", mag_r["primary_model_vs_name_mean"], MATERIAL_ERROR, "the company's own average"),
        ):
            value = cmp.get("value")
            beats = cmp.get("verdict") == "beats the baseline"
            out.append(
                {
                    "model": model,
                    "target": target,
                    "baseline": baseline,
                    "value": value,
                    "ci95": cmp.get("ci95"),
                    "ci99": cmp.get("ci99"),
                    "verdict": cmp.get("verdict"),
                    "threshold": threshold,
                    "material": bool(beats and value is not None and value >= threshold),
                }
            )
    return out


def format_materiality(rows: list[dict]) -> list[str]:
    lines = ["primary comparisons (positive favours the model), verdict, and whether a win would be material:"]
    for r in rows:
        unit = "pts accuracy" if r["target"] == "SUE class" else "pts error"
        ci = r["ci99"] if r["model"] != "linear" else r["ci95"]
        level = "99%" if r["model"] != "linear" else "95%"
        interval = f"{level} CI {ci[0] * 100:+.2f} to {ci[1] * 100:+.2f}" if ci else "no interval"
        v = "n/a" if r["value"] is None else f"{r['value'] * 100:+.2f} {unit}"
        lines.append(
            f"  {r['model']:6} {r['target']:13} vs {r['baseline']:27} {v:>18} ({interval}): {r['verdict']}"
            + ("; MATERIAL" if r["material"] else "")
        )
    return lines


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
        f"  reaction size, |5-day excess return| (pre-registered 2026-12-23): {m['n_scored']} rows scored over "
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


def _band(ci: dict, key: str, digits: int) -> str:
    lo, hi = ci[key]
    return f"{_pts(lo, digits)} to {_pts(hi, digits)}"


def _d_family(ci: dict, digits: int = 1) -> str:
    if ci["value"] is None:
        return "n/a"
    return (
        f"{_pts(ci['value'], digits)} (99% CI {_band(ci, 'ci99', digits)}; 95% CI {_band(ci, 'ci95', digits)}, "
        f"for reference; {ci['clusters']} quarters) -> {ci['verdict']}"
    )


def format_tree_family(rep: dict) -> list[str]:
    d = rep["design"]
    lines = [
        "tree models, pre-registered 2026-12-23 (hyper-parameters fixed, not tuned). Six primary comparisons, so every "
        "verdict below uses the 99% interval:"
    ]
    for name in FAMILIES:
        m = rep[name]
        params = d[name]
        shown = {k: v for k, v in params.items() if k not in ("random_state", "n_jobs")}
        lines.append(f"  {name} ({', '.join(f'{k}={v}' for k, v in shown.items())}):")
        s, r, g, v = m["sue"], m["return"], m["magnitude"], m["versus_linear"]
        if s["n_scored"]:
            w = s["on_the_same_rows"]
            lines += [
                f"    SUE class, {s['n_scored']} rows: model {_p(w['model'])} vs same class as last quarter "
                f"{_p(w['same_class_as_last_quarter'])}",
                f"      PRIMARY model minus last quarter: {_d_family(s['model_minus_last_quarter'])}",
                f"      model minus the linear model: {_d_family(v['sue_accuracy'])}",
            ]
        if r["n_scored"]:
            lines += [
                f"    5-day return, {r['n_scored']} rows: error model {r['mean_abs_error_model']:.2%} vs "
                f"predict-zero {r['mean_abs_excess_return_predict_zero']:.2%}",
                f"      PRIMARY predict-zero error minus model error: {_d_family(r['zero_minus_model_abs_error'], 2)}",
                f"      model minus the linear model (error): {_d_family(v['return_abs_error'], 2)}",
            ]
        if g["n_scored"]:
            e = g["mae"]
            lines += [
                f"    reaction size, {g['n_scored']} rows: error model {e['pred']:.2%} vs company's own average "
                f"{e['b_name']:.2%}",
                "      PRIMARY model better than company's own average: "
                f"{_d_family(g['primary_model_vs_name_mean'], 2)}",
                f"      model minus the linear model (error): {_d_family(v['size_abs_error'], 2)}",
            ]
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
    lines.append("  Intervals resample whole quarters; names share market conditions, so the effective sample is below the n shown.")
    return lines
