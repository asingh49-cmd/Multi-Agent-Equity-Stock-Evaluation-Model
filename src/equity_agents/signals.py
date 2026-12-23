"""The model's inputs: four code-only, point-in-time signals (SPEC.md sections 3, 4 and 7).

No model call is involved, so every signal here can be recomputed on history and is backtest-eligible. The set is
fixed in code before any result was looked at, and ``len(FEATURES)`` is the number of features tried, which the reports
state because many tries on a small sample find noise.

* ``last_sue``: the company's most recent SUE whose label was known at ``as_of``, clipped to +-3.
* ``mean_sue_4``: the mean of its last four known SUEs (fewer if the company has fewer), each clipped.
* ``last_reaction``: its most recent known 5-day excess return, clipped to +-25%.
* ``pre_drift_20d``: the stock's return minus its sector ETF's over the 20 trading days up to the last close that was
  public at ``as_of``. A bar counts only once its 16:00 New York close has passed.

A second, separate set (``MAGNITUDE_FEATURES``) feeds the reaction-size experiment: mean and last absolute reaction, 20-
and 60-day realised volatility of the stock relative to its ETF, and a volume ratio. It was pre-registered in
``docs/eval_log.md`` (2026-12-23) before any of it was run.

Each signal carries when the information behind it became public (``available_at``), when it was fetched, and
``reconstructed``: True when it is rebuilt from data fetched after ``as_of`` (every backtest signal), which is what
``splits.features_for`` uses to decide which stamps can be checked. A row is used only if its release came before
``as_of`` *and* its label was known by then, so a company filing a 10-Q before its release cannot leak its own quarter.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from datetime import datetime

from equity_agents.dataset import RETURN, SUE, Row
from equity_agents.features import Feature
from equity_agents.prices import CLOSE, NY, PricePull

FEATURES = ("last_sue", "mean_sue_4", "last_reaction", "pre_drift_20d")
SUE_CLIP = 3.0
REACTION_CLIP = 0.25
DRIFT_DAYS = 20
MAX_BAR_AGE_DAYS = 6  # the last usable bar may be this many calendar days old (a long weekend), no more

# The reaction-size experiment's signals (pre-registered in docs/eval_log.md, 2026-12-23).
MAGNITUDE_FEATURES = ("mean_abs_reaction_all", "last_abs_reaction", "rv_60d", "rv_20d", "log_volume_ratio")
ABS_CLIP = 0.30
RV_WINDOWS = {"rv_60d": (60, 55), "rv_20d": (20, 18)}  # name: (trading days, minimum valid daily returns)
VOLUME_SHORT, VOLUME_LONG, MIN_VOLUME_BARS = 20, 120, 100


def _clip(x: float, bound: float) -> float:
    return max(-bound, min(bound, x))


def _known(history: Sequence[Row], ticker: str, target: str, as_of: datetime) -> list[Row]:
    rows = [
        r
        for r in history
        if r.ticker == ticker
        and r.usable(target)
        and r.release_published_at < as_of
        and r.label_known_at(target) <= as_of
    ]
    return sorted(rows, key=lambda r: r.release_published_at)


def _bar_closed_by(bars, as_of: datetime) -> int | None:
    """Index of the last bar whose close had passed at ``as_of``."""
    last = None
    for i, b in enumerate(bars):
        if datetime.combine(b.day, CLOSE, tzinfo=NY) <= as_of:
            last = i
        else:
            break
    return last


def _last_bar(stock: PricePull, as_of: datetime) -> int | None:
    """Index of the last bar public at ``as_of``, or None if there is none or the pull is stale."""
    i = _bar_closed_by(stock.bars, as_of)
    if i is None:
        return None
    if (as_of.astimezone(NY).date() - stock.bars[i].day).days > MAX_BAR_AGE_DAYS:
        return None  # a stale pull must not pass for current information
    return i


def _drift(stock: PricePull, etf: PricePull, as_of: datetime) -> tuple[float, datetime] | None:
    i = _last_bar(stock, as_of)
    if i is None or i < DRIFT_DAYS:
        return None
    first, last = stock.bars[i - DRIFT_DAYS], stock.bars[i]
    by_day = {b.day: b for b in etf.bars}
    if first.day not in by_day or last.day not in by_day:
        return None
    s = last.adj_close / first.adj_close - 1.0
    e = by_day[last.day].adj_close / by_day[first.day].adj_close - 1.0
    return s - e, datetime.combine(last.day, CLOSE, tzinfo=NY)


def _daily_excess(stock: PricePull, etf: PricePull, i: int, n: int) -> list[float] | None:
    """Daily log return of the stock minus the ETF over the ``n`` trading days ending at bar ``i``."""
    if i < n:
        return None
    by_day = {b.day: b for b in etf.bars}
    out = []
    for k in range(i - n + 1, i + 1):
        a, b = stock.bars[k - 1], stock.bars[k]
        ea, eb = by_day.get(a.day), by_day.get(b.day)
        if ea is None or eb is None:
            continue
        out.append(math.log(b.adj_close / a.adj_close) - math.log(eb.adj_close / ea.adj_close))
    return out


def _stamp(day) -> datetime:
    return datetime.combine(day, CLOSE, tzinfo=NY)


def feature_adder(out: list[Feature], ticker: str, as_of: datetime):
    def add(name: str, value: float, source_id: str, available: datetime, retrieved: datetime) -> None:
        out.append(
            Feature(
                ticker=ticker,
                name=name,
                value=value,
                source_id=source_id,
                available_at=available,
                retrieved_at=retrieved,
                llm_derived=False,
                reconstructed=retrieved > as_of,
            )
        )

    return add


def build_signals(
    ticker: str,
    history: Sequence[Row],
    stock: PricePull | None,
    etf: PricePull | None,
    as_of: datetime,
    *,
    rows_retrieved_at: datetime,
) -> list[Feature]:
    """Every signal for ``ticker`` that can be computed from what was public at ``as_of``. Missing ones are absent."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    out: list[Feature] = []
    add = feature_adder(out, ticker, as_of)

    sue_rows = _known(history, ticker, SUE, as_of)
    if sue_rows:
        latest = sue_rows[-1]
        vals = [_clip(r.sue_value, SUE_CLIP) for r in sue_rows[-4:]]
        stamp = latest.label_known_at(SUE)
        add("last_sue", vals[-1], latest.eps_accession, stamp, rows_retrieved_at)
        add("mean_sue_4", statistics.fmean(vals), latest.eps_accession, stamp, rows_retrieved_at)

    ret_rows = _known(history, ticker, RETURN, as_of)
    if ret_rows:
        latest = ret_rows[-1]
        add(
            "last_reaction",
            _clip(latest.excess_return, REACTION_CLIP),
            latest.release_accession,
            latest.label_known_at(RETURN),
            rows_retrieved_at,
        )

    if stock is not None and etf is not None:
        d = _drift(stock, etf, as_of)
        if d is not None:
            add("pre_drift_20d", d[0], f"yahoo-finance:{stock.ticker}", d[1], max(stock.retrieved_at, etf.retrieved_at))
    return out


def build_magnitude_signals(
    ticker: str,
    history: Sequence[Row],
    stock: PricePull | None,
    etf: PricePull | None,
    as_of: datetime,
    *,
    rows_retrieved_at: datetime,
) -> list[Feature]:
    """The five reaction-size signals, same rules as ``build_signals``. Missing ones are absent, never imputed."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    out: list[Feature] = []
    add = feature_adder(out, ticker, as_of)

    ret_rows = _known(history, ticker, RETURN, as_of)
    if ret_rows:
        latest = ret_rows[-1]
        stamp = latest.label_known_at(RETURN)
        last_abs = min(abs(latest.excess_return), ABS_CLIP)
        add("last_abs_reaction", last_abs, latest.release_accession, stamp, rows_retrieved_at)
        if len(ret_rows) >= 2:
            add(
                "mean_abs_reaction_all",
                statistics.fmean(abs(r.excess_return) for r in ret_rows),
                latest.release_accession,
                stamp,
                rows_retrieved_at,
            )

    if stock is not None and etf is not None:
        i = _last_bar(stock, as_of)
        if i is not None:
            source = f"yahoo-finance:{stock.ticker}"
            when = _stamp(stock.bars[i].day)
            got = max(stock.retrieved_at, etf.retrieved_at)
            for name, (days, minimum) in RV_WINDOWS.items():
                rets = _daily_excess(stock, etf, i, days)
                if rets is not None and len(rets) >= minimum:
                    add(name, statistics.stdev(rets), source, when, got)
            if i >= VOLUME_LONG:
                short = [b.volume for b in stock.bars[i - VOLUME_SHORT + 1 : i + 1] if b.volume]
                long = [b.volume for b in stock.bars[i - VOLUME_LONG + 1 : i + 1] if b.volume]
                if len(short) >= VOLUME_SHORT - 2 and len(long) >= MIN_VOLUME_BARS:
                    ratio = math.log(statistics.fmean(short) / statistics.fmean(long))
                    add("log_volume_ratio", ratio, source, when, stock.retrieved_at)
    return out


def values(features: Sequence[Feature], names: Sequence[str] = FEATURES) -> dict[str, float]:
    return {f.name: float(f.value) for f in features if f.name in names and f.value is not None}


def complete(vals: dict[str, float], names: Sequence[str] = FEATURES) -> bool:
    """The model needs every signal; a row missing one is not scored, never imputed."""
    return all(name in vals for name in names)
