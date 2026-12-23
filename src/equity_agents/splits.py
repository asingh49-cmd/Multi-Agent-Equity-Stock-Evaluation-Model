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
        train = tuple(r for r in usable if r.release_published_at < start and r.label_known_at(target) <= start)
        if len(train) < min_train:
            continue
        test = tuple(r for r in usable if quarter_of(r.release_published_at) == q)
        folds.append(Fold(q, start, train, test))
    return folds


def features_for(row: Row, features: Sequence[Feature]) -> tuple[list[Feature], list[dict]]:
    """The features of ``row``'s ticker that were public before its release, and the rejects with a reason.

    A model input must come through here. A feature stamped at or after the release time is refused. A live feature
    must also have been fetched before the release; a ``reconstructed`` one (a backtest feature rebuilt from data
    fetched today) cannot meet that by construction, so only its ``available_at`` is checked and the backtest is
    reported as a reconstruction. LLM-derived features are refused outright: they are live-only and never backtest
    evidence (SPEC.md section 7).
    """
    mine = [f for f in features if f.ticker == row.ticker]
    eligible = [f for f in mine if f.backtest_eligible]
    live = [f for f in eligible if not f.reconstructed]
    kept, rejected = point_in_time(live, row.prediction_time)
    for f in (f for f in eligible if f.reconstructed):
        if f.available_at > row.prediction_time:
            rejected.append({**f.to_dict(), "reason": f"became public {f.available_at.isoformat()}, after the release"})
        else:
            kept.append(f)
    rejected += [
        {**f.to_dict(), "reason": "model-derived: live-only, never backtest evidence"}
        for f in mine
        if not f.backtest_eligible
    ]
    return kept, rejected
