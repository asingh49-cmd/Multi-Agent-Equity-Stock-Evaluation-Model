"""The naive baselines every model must beat (SPEC.md sections 3 and 7), scored walk-forward.

Nothing here is a model. These are the numbers a feature has to improve on before anyone may say it helped.

* SUE class: always predict the training window's most common class; predict the same class as that company's
  previous quarter.
* 5-day excess return: predict zero (scored by mean absolute excess return); predict the sign of that company's
  previous reaction.

Every figure carries its n and a 95% interval. The intervals treat rows as independent, which they are not (names
share the AI trade and the same market weeks), so the true uncertainty is wider; the report says so.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Sequence

from equity_agents.dataset import RETURN, SUE, Row
from equity_agents.splits import Fold, walk_forward

CLASSES = ("up", "flat", "down")
TIE_ORDER = ("flat", "up", "down")  # a tie in the training window goes to "flat", the middle class

CAVEATS = (
    "Intervals assume independent rows. Rows are not independent: the names share market weeks and the AI trade, so "
    "the real uncertainty is wider than shown.",
    "GAAP diluted EPS carries one-off items, so SUE can swing on things unrelated to the business.",
    "Release time is the SEC acceptance time. A release public earlier in another market is not detected.",
)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion. (0, 1) when there are no observations."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def majority_class(train: Sequence[Row]) -> str | None:
    counts = Counter(r.sue_label for r in train if r.sue_label)
    if not counts:
        return None
    top = max(counts.values())
    return next(c for c in TIE_ORDER if counts.get(c, 0) == top)


def previous_row(row: Row, rows_by_ticker: dict[str, list[Row]], target: str) -> Row | None:
    """The same company's latest earlier row whose label was already known when ``row`` was released."""
    best: Row | None = None
    for other in rows_by_ticker.get(row.ticker, []):
        if other.release_published_at >= row.release_published_at:
            break
        if other.label_known_at(target) <= row.prediction_time:
            best = other
    return best


def _by_ticker(rows: Sequence[Row], target: str) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = {}
    for r in sorted((r for r in rows if r.usable(target)), key=lambda r: r.release_published_at):
        out.setdefault(r.ticker, []).append(r)
    return out


def _acc(k: int, n: int) -> dict:
    lo, hi = wilson(k, n)
    return {"correct": k, "n": n, "accuracy": (k / n if n else None), "ci95": [round(lo, 3), round(hi, 3)]}


def _span(folds: Sequence[Fold]) -> dict:
    tested = [r for f in folds for r in f.test]
    return {
        "folds": len(folds),
        "first_test_quarter": folds[0].test_quarter if folds else None,
        "last_test_quarter": folds[-1].test_quarter if folds else None,
        "n_test_rows": len(tested),
        "names": sorted({r.ticker for r in tested}),
    }


def score_sue(rows: Sequence[Row], folds: Sequence[Fold]) -> dict:
    by_ticker = _by_ticker(rows, SUE)
    maj_hit = maj_n = last_hit = last_n = 0
    truth: Counter[str] = Counter()
    for fold in folds:
        guess = majority_class(fold.train)
        for r in fold.test:
            truth[r.sue_label] += 1
            if guess is not None:
                maj_n += 1
                maj_hit += guess == r.sue_label
            prev = previous_row(r, by_ticker, SUE)
            if prev is not None:
                last_n += 1
                last_hit += prev.sue_label == r.sue_label
    return {
        **_span(folds),
        "test_label_counts": {c: truth.get(c, 0) for c in CLASSES},
        "always_most_common_class": _acc(maj_hit, maj_n),
        "same_class_as_last_quarter": _acc(last_hit, last_n),
    }


def score_return(rows: Sequence[Row], folds: Sequence[Fold]) -> dict:
    by_ticker = _by_ticker(rows, RETURN)
    tested = [r for f in folds for r in f.test]
    abs_ret = [abs(r.excess_return) for r in tested if r.excess_return is not None]
    sign_hit = sign_n = 0
    for r in tested:
        prev = previous_row(r, by_ticker, RETURN)
        if prev is not None and r.excess_return is not None and prev.excess_return is not None:
            sign_n += 1
            sign_hit += (prev.excess_return > 0) == (r.excess_return > 0)
    positive = sum(1 for r in tested if r.excess_return is not None and r.excess_return > 0)
    mean_abs = statistics.fmean(abs_ret) if abs_ret else None
    half = 1.96 * statistics.stdev(abs_ret) / math.sqrt(len(abs_ret)) if len(abs_ret) > 1 else None
    return {
        **_span(folds),
        "share_positive": _acc(positive, len(tested)),
        "predict_zero_mean_abs_excess_return": {
            "n": len(abs_ret),
            "value": mean_abs,
            "ci95": [round(mean_abs - half, 4), round(mean_abs + half, 4)] if mean_abs is not None and half else None,
        },
        "sign_of_last_reaction": _acc(sign_hit, sign_n),
    }


def baseline_report(rows: Sequence[Row], *, min_train: int | None = None) -> dict:
    kw = {} if min_train is None else {"min_train": min_train}
    sue_folds = walk_forward(rows, SUE, **kw)
    ret_folds = walk_forward(rows, RETURN, **kw)
    return {
        "sue": score_sue(rows, sue_folds),
        "return": score_return(rows, ret_folds),
        "caveats": list(CAVEATS),
    }


def _pct(a: dict) -> str:
    if a["accuracy"] is None:
        return "n/a (n=0)"
    return f"{a['accuracy']:.1%} (95% CI {a['ci95'][0]:.1%} to {a['ci95'][1]:.1%}, n={a['n']})"


def format_report(rep: dict) -> list[str]:
    s, r = rep["sue"], rep["return"]
    lines = ["baselines, scored walk-forward by release quarter (no model; this is the bar to beat):"]
    if not s["folds"]:
        lines.append("  SUE: no fold has enough training rows yet")
    else:
        c = s["test_label_counts"]
        lines += [
            f"  SUE class, {s['n_test_rows']} test rows over {s['folds']} quarters "
            f"({s['first_test_quarter']} to {s['last_test_quarter']}), {len(s['names'])} names",
            f"    test labels: up {c['up']}, flat {c['flat']}, down {c['down']}",
            f"    always the training window's most common class: {_pct(s['always_most_common_class'])}",
            f"    same class as last quarter:                     {_pct(s['same_class_as_last_quarter'])}",
        ]
    if not r["folds"]:
        lines.append("  5-day excess return: no fold has enough training rows yet")
    else:
        z = r["predict_zero_mean_abs_excess_return"]
        ci = f", 95% CI {z['ci95'][0]:.2%} to {z['ci95'][1]:.2%}" if z["ci95"] else ""
        lines += [
            f"  5-day excess return, {r['n_test_rows']} test rows over {r['folds']} quarters "
            f"({r['first_test_quarter']} to {r['last_test_quarter']}), {len(r['names'])} names",
            f"    share of reactions above zero: {_pct(r['share_positive'])}",
            f"    predict zero: mean absolute excess return {z['value']:.2%} (n={z['n']}{ci})",
            f"    sign of last quarter's reaction: {_pct(r['sign_of_last_reaction'])}",
        ]
    lines += [f"  caveat: {c}" for c in rep["caveats"]]
    return lines
