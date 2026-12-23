"""Walk-forward folds by calendar quarter, and the guard that keeps features honest (SPEC.md section 7).

A fold tests on every usable row released in one calendar quarter (New York time) and trains only on rows whose label
was already known when that quarter began. "Known" is ``Row.label_known_at``: the first periodic filing carrying the
EPS for SUE, the close of the window's last day for the return. A row released late in one quarter whose window closes
in the next is therefore never in a training set that tests that next quarter. Splits are never random.

``MIN_TRAIN_ROWS`` is fixed here, before any result, so the first folds are not tuned to look good.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from equity_agents.dataset import Row
from equity_agents.features import Feature, point_in_time
from equity_agents.prices import NY

MIN_TRAIN_ROWS = 40


def quarter_of(when: datetime) -> str:
    local = when.astimezone(NY)
    return f"{local.year}Q{(local.month - 1) // 3 + 1}"


def quarter_start(label: str) -> datetime:
    year, q = int(label[:4]), int(label[5])
    return datetime(year, 3 * (q - 1) + 1, 1, tzinfo=NY).astimezone(UTC)


@dataclass(frozen=True)
class Fold:
    test_quarter: str
    train_cutoff: datetime  # start of the test quarter: only labels known by then are in ``train``
    train: tuple[Row, ...]
    test: tuple[Row, ...]


def walk_forward(rows: Sequence[Row], target: str, *, min_train: int = MIN_TRAIN_ROWS) -> list[Fold]:
    usable = sorted((r for r in rows if r.usable(target)), key=lambda r: r.release_published_at)
    folds: list[Fold] = []
    for q in sorted({quarter_of(r.release_published_at) for r in usable}):
        start = quarter_start(q)
        train = tuple(r for r in usable if r.label_known_at(target) <= start)
        if len(train) < min_train:
            continue
        test = tuple(r for r in usable if quarter_of(r.release_published_at) == q)
        folds.append(Fold(q, start, train, test))
    return folds


def features_for(row: Row, features: Sequence[Feature]) -> tuple[list[Feature], list[dict]]:
    """The features of ``row``'s ticker that were public and fetched before its release, and the rejects.

    A model input must come through here. A feature stamped at or after the release time, or fetched after it, is
    refused with a reason, never silently used. LLM-derived features are refused outright: they are live-only and
    never backtest evidence (SPEC.md section 7).
    """
    mine = [f for f in features if f.ticker == row.ticker]
    eligible = [f for f in mine if f.backtest_eligible]
    kept, rejected = point_in_time(eligible, row.prediction_time)
    rejected += [
        {**f.to_dict(), "reason": "model-derived: live-only, never backtest evidence"}
        for f in mine
        if not f.backtest_eligible
    ]
    return kept, rejected
