"""Score the universe now, as the forward log records it (SPEC.md sections 4 and 7).

Fits both models on every row whose label was known at ``as_of``, builds each company's signals as of ``as_of``, and
returns one log entry per evaluated name. Code only, no model call. The signals go through the live point-in-time guard
(both stamps count), not the reconstruction rule the backtest uses: a forward signal was fetched before the event.

The score is ``P(up) - P(down)`` from the SUE model (-1 to +1), and names are ranked by it, highest first. The 5-day
return model's prediction is logged and ranked too, but the backtest found no skill there (see ``docs/eval_log.md``),
so it is a record, not a recommendation. A name with any missing signal is logged as skipped with the reason and is
never imputed or ranked.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from equity_agents.backtest import signal_table
from equity_agents.baselines import majority_class
from equity_agents.dataset import RETURN, SUE, Row
from equity_agents.features import point_in_time
from equity_agents.model import CLASSES, RidgeModel, SoftmaxModel
from equity_agents.prices import PricePull, sector_etf
from equity_agents.signals import FEATURES, build_signals, complete, values
from equity_agents.universe import EVALUATED, UNIVERSE

MIN_TRAIN = 30  # complete training rows needed to fit either model


class ScoringError(RuntimeError):
    pass


def _known(rows: Sequence[Row], ticker: str, target: str, as_of: datetime) -> list[Row]:
    got = [
        r
        for r in rows
        if r.ticker == ticker
        and r.usable(target)
        and r.release_published_at < as_of
        and r.label_known_at(target) <= as_of
    ]
    return sorted(got, key=lambda r: r.release_published_at)


def score_universe(
    rows: Sequence[Row],
    pulls: dict[str, PricePull],
    as_of: datetime,
    *,
    dataset_built_at: datetime,
    tickers: Sequence[str] | None = None,
) -> list[dict]:
    """One log-entry body per ticker (see ``forward.py``), ranked."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    names = [t.upper() for t in tickers] if tickers else [n.ticker for n in UNIVERSE.values() if n.role == EVALUATED]
    table, _ = signal_table(rows, pulls, dataset_built_at)

    def trainable(r: Row, target: str) -> bool:
        # The release must have happened and its label been checkable: either alone is not enough.
        return (
            r.usable(target)
            and r.release_published_at < as_of
            and r.label_known_at(target) <= as_of
            and r.release_accession in table
        )

    train_sue = [r for r in rows if trainable(r, SUE)]
    train_ret = [r for r in rows if trainable(r, RETURN)]
    if len(train_sue) < MIN_TRAIN or len(train_ret) < MIN_TRAIN:
        raise ScoringError(
            f"only {len(train_sue)} SUE and {len(train_ret)} return training rows with complete signals; "
            f"need {MIN_TRAIN} of each before the models are fitted"
        )
    sue_model = SoftmaxModel.fit(
        [table[r.release_accession] for r in train_sue], [r.sue_label for r in train_sue], FEATURES
    )
    ret_model = RidgeModel.fit(
        [table[r.release_accession] for r in train_ret], [r.excess_return for r in train_ret], FEATURES
    )
    major = majority_class(train_sue)

    by_ticker: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        by_ticker[r.ticker].append(r)

    bodies: list[dict] = []
    for t in names:
        base = {
            "logged_at": as_of.isoformat(),
            "ticker": t,
            "model": {
                "sue_id": sue_model.id,
                "return_id": ret_model.id,
                "signals": list(FEATURES),
                "train_rows_sue": len(train_sue),
                "train_rows_return": len(train_ret),
                "labels_known_by": as_of.isoformat(),
                "dataset_built_at": dataset_built_at.isoformat(),
                "regularisation": "L2 = 1.0, fixed",
            },
        }
        if t not in by_ticker:
            bodies.append({**base, "skipped": "no dataset rows for this name (foreign filer or not built)"})
            continue
        etf = sector_etf(t)
        feats = build_signals(t, by_ticker[t], pulls.get(t), pulls.get(etf), as_of, rows_retrieved_at=dataset_built_at)
        kept, rejected = point_in_time(feats, as_of)
        vals = values(kept)
        if rejected or not complete(vals):
            missing = [n for n in FEATURES if n not in vals]
            why = "; ".join(r["reason"] for r in rejected) or f"signals not available: {', '.join(missing)}"
            bodies.append({**base, "skipped": why})
            continue
        proba = sue_model.predict_proba([vals])[0]
        last_sue = _known(rows, t, SUE, as_of)
        last_ret = _known(rows, t, RETURN, as_of)
        bodies.append(
            {
                **base,
                "skipped": None,
                "as_of": as_of.isoformat(),
                "signals": {k: round(v, 6) for k, v in vals.items()},
                "signal_available_at": {f.name: f.available_at.isoformat() for f in kept},
                "proba": {c: round(float(p), 6) for c, p in zip(CLASSES, proba, strict=True)},
                "score_sue": round(float(proba[2] - proba[0]), 6),
                "pred_class": sue_model.predict_class([vals])[0],
                "pred_excess_return": round(float(ret_model.predict([vals])[0]), 6),
                "baselines": {
                    "majority": major,
                    "last_class": last_sue[-1].sue_label if last_sue else None,
                    "last_reaction_positive": (last_ret[-1].excess_return > 0) if last_ret else None,
                },
            }
        )

    scored = [b for b in bodies if not b["skipped"]]
    for key, rank_key in (("score_sue", "rank_sue"), ("pred_excess_return", "rank_return")):
        for i, b in enumerate(sorted(scored, key=lambda b: (-b[key], b["ticker"])), start=1):
            b[rank_key] = i  # 1 is the highest score; ties go to the alphabetically first ticker
    return bodies
