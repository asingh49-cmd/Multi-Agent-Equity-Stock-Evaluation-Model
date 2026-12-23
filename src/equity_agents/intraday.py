"""Intraday minute bars from Databento, reduced to per-session facts, and six signals built from them.

Pre-registered in docs/eval_log.md (2026-12-23, "intraday-data experiment") before any bar was pulled.

Data and its limits. ``ohlcv-1m`` from single-venue feeds (``XNAS.ITCH`` for the Nasdaq-listed names,
``XNYS.PILLAR`` for VZ), because consolidated history starts only in 2023. A venue sees part of the volume, so volume
and activity describe that venue, and a price path from one venue's trades is a noisy stand-in for the consolidated
one. Only the regular session (09:30 to 16:00 New York) is used, and a session counts only after its 16:00 close, the
same rule as daily bars.

Money. Every request is priced with Databento's own cost endpoint first, and the pull stops rather than exceed ``cap``.
A chunk already in the store is skipped, so a re-run does not pay twice. Raw minute bars are stored once, with their
retrieval time; the per-session facts are derived from them.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from equity_agents.features import Feature
from equity_agents.prices import CLOSE, NY
from equity_agents.signals import MAX_BAR_AGE_DAYS, feature_adder
from equity_agents.store import RawStore

OPEN = time(9, 30)
SESSION_MINUTES = 390
GRID_MINUTES = 5
DEFAULT_CAP_USD = 10.0
SINCE = date(2018, 5, 1)  # the single-venue feeds start here

INTRADAY_FEATURES = (
    "rv5m_5d",
    "rv5m_20d",
    "range_20d",
    "gap_vol_20d",
    "active_share_20d",
    "log_volume_surge",
)

# (ticker, dataset, symbol on that dataset, first day, last day or None for "now"). META traded as FB until 2022-06-08;
# FOXA has existed only since 2019-03-20. Everything else is Nasdaq-listed except VZ (NYSE).
PLAN: tuple[tuple[str, str, str, date, date | None], ...] = (
    ("NFLX", "XNAS.ITCH", "NFLX", SINCE, None),
    ("PRGS", "XNAS.ITCH", "PRGS", SINCE, None),
    ("CMCSA", "XNAS.ITCH", "CMCSA", SINCE, None),
    ("MSFT", "XNAS.ITCH", "MSFT", SINCE, None),
    ("AMD", "XNAS.ITCH", "AMD", SINCE, None),
    ("NVDA", "XNAS.ITCH", "NVDA", SINCE, None),
    ("FOXA", "XNAS.ITCH", "FOXA", date(2019, 3, 20), None),
    ("META", "XNAS.ITCH", "FB", SINCE, date(2022, 6, 8)),
    ("META", "XNAS.ITCH", "META", date(2022, 6, 9), None),
    ("VZ", "XNYS.PILLAR", "VZ", SINCE, None),
)


@dataclass(frozen=True)
class Bar1m:
    ts: datetime  # start of the minute, timezone-aware
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class SessionDay:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    rv5: float  # sum of squared 5-minute log returns across the session: a variance, not a volatility
    active: float  # share of the 390 session minutes with at least one trade on this venue

    def to_dict(self) -> dict:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> SessionDay:
        return cls(**{**d, "day": date.fromisoformat(d["day"])})


# --- minutes to sessions ------------------------------------------------------------------------------------


def aggregate_sessions(bars: Sequence[Bar1m]) -> list[SessionDay]:
    """One record per New York session, from regular-session minute bars only (extended hours are ignored).

    The 5-minute price grid takes, at each boundary, the close of the last bar that ended by then, carrying the previous
    price over minutes with no trade; the first price is the session's first open. A thin name therefore shows a low
    realised variance and a low ``active`` share together, which is why both are signals.
    """
    by_day: dict[date, dict[int, Bar1m]] = defaultdict(dict)
    for b in bars:
        local = b.ts.astimezone(NY)
        if not (OPEN <= local.time() < CLOSE) or b.close <= 0 or b.open <= 0:
            continue
        minute = local.hour * 60 + local.minute - (OPEN.hour * 60 + OPEN.minute)
        by_day[local.date()][minute] = b  # one bar per minute; a duplicate keeps the later one

    out: list[SessionDay] = []
    for day in sorted(by_day):
        minutes = by_day[day]
        order = sorted(minutes)
        first, last = minutes[order[0]], minutes[order[-1]]
        prices = [first.open]
        j, price = 0, first.open
        for g in range(GRID_MINUTES, SESSION_MINUTES + 1, GRID_MINUTES):
            while j < len(order) and order[j] <= g - 1:
                price = minutes[order[j]].close
                j += 1
            prices.append(price)
        rv = sum(math.log(b / a) ** 2 for a, b in zip(prices, prices[1:], strict=False))
        out.append(
            SessionDay(
                day=day,
                open=first.open,
                high=max(b.high for b in minutes.values()),
                low=min(b.low for b in minutes.values()),
                close=last.close,
                volume=float(sum(b.volume for b in minutes.values())),
                rv5=rv,
                active=len(minutes) / SESSION_MINUTES,
            )
        )
    return out


# --- storage ------------------------------------------------------------------------------------------------


def _gz(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)


def save_sessions(store: RawStore, ticker: str, sessions: Sequence[SessionDay], retrieved_at: datetime) -> None:
    body = json.dumps([s.to_dict() for s in sorted(sessions, key=lambda s: s.day)]).encode("utf-8")
    store.put(
        "intraday_sessions",
        ticker,
        _gz(body),
        url=f"databento:{ticker}",
        published_at=retrieved_at,
        retrieved_at=retrieved_at,
    )


def load_sessions(store: RawStore, ticker: str) -> tuple[list[SessionDay], datetime | None]:
    rec = store.get("intraday_sessions", ticker)
    if rec is None:
        return [], None
    data = json.loads(gzip.decompress(rec.read_bytes()))
    return [SessionDay.from_dict(d) for d in data], rec.retrieved_at


# --- the pull -----------------------------------------------------------------------------------------------


def year_chunks(start: date, end: date) -> list[tuple[date, date]]:
    """Calendar-year pieces of [start, end), so no request is large and a failure costs one piece."""
    out, cur = [], start
    while cur < end:
        nxt = min(date(cur.year + 1, 1, 1), end)
        out.append((cur, nxt))
        cur = nxt
    return out


def _bars_from_frame(df: Any) -> list[Bar1m]:
    ts = df.index.to_pydatetime()
    cols = df[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    return [Bar1m(t.astimezone(UTC), o, h, low, c, v) for t, (o, h, low, c, v) in zip(ts, cols, strict=True)]


def _frame_csv(df: Any) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ts", "open", "high", "low", "close", "volume"])
    for t, row in zip(df.index.to_pydatetime(), df[["open", "high", "low", "close", "volume"]].to_numpy(), strict=True):
        w.writerow([t.astimezone(UTC).isoformat(), *row])
    return _gz(buf.getvalue().encode("utf-8"))


@dataclass
class PullReport:
    estimated_usd: float = 0.0
    spent_usd: float = 0.0  # what Databento priced the requests that were made; the bill is theirs, not ours
    requests: int = 0
    skipped_already_stored: int = 0
    stopped_on_cap: bool = False
    failures: list[str] | None = None
    sessions: dict[str, int] | None = None

    def __post_init__(self):
        self.failures = self.failures or []
        self.sessions = self.sessions or {}


def pull(
    client: Any,
    store: RawStore,
    *,
    cap_usd: float = DEFAULT_CAP_USD,
    dry_run: bool = False,
    tickers: Sequence[str] | None = None,
    now: datetime | None = None,
) -> PullReport:
    """Fetch minute bars for the plan. ``client`` is a ``databento.Historical`` (or anything with its two calls)."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    end_all = now.astimezone(NY).date()  # exclusive: today's session is not complete
    wanted = {t.upper() for t in tickers} if tickers else None
    rep = PullReport()
    sessions: dict[str, dict[date, SessionDay]] = defaultdict(dict)
    for ticker, dataset, symbol, first, last in PLAN:
        if wanted and ticker not in wanted:
            continue
        end = min(end_all, (last + timedelta(days=1)) if last else end_all)
        for start, stop in year_chunks(first, end):
            key = f"{dataset}:{symbol}:{start}:{stop}"
            existing = store.get("databento_ohlcv1m", key)
            if existing is not None:  # already paid for: never priced or fetched again
                rep.skipped_already_stored += 1
                if not dry_run:
                    raw = gzip.decompress(existing.read_bytes()).decode("utf-8").splitlines()[1:]
                    bars = [Bar1m(datetime.fromisoformat(r[0]), *map(float, r[1:])) for r in csv.reader(raw)]
                    for s in aggregate_sessions(bars):
                        sessions[ticker][s.day] = s
                continue
            kw = {
                "dataset": dataset,
                "symbols": [symbol],
                "schema": "ohlcv-1m",
                "start": start.isoformat(),
                "end": stop.isoformat(),
            }
            try:
                cost = float(client.metadata.get_cost(**kw))
            except Exception as exc:
                rep.failures.append(f"{key}: pricing failed: {type(exc).__name__}: {str(exc)[:120]}")
                continue
            rep.estimated_usd += cost
            if dry_run:
                continue
            if rep.spent_usd + cost > cap_usd:
                rep.stopped_on_cap = True
                break
            try:
                df = client.timeseries.get_range(**kw).to_df()
            except Exception as exc:
                rep.failures.append(f"{key}: download failed: {type(exc).__name__}: {str(exc)[:120]}")
                continue
            rep.requests += 1
            rep.spent_usd += cost
            store.put(
                "databento_ohlcv1m", key, _frame_csv(df), url=f"databento:{key}", published_at=now, retrieved_at=now
            )
            for s in aggregate_sessions(_bars_from_frame(df)):
                sessions[ticker][s.day] = s
        if rep.stopped_on_cap:
            break
    for ticker, days in sessions.items():
        prev, _ = load_sessions(store, ticker)
        merged = {s.day: s for s in prev} | days
        save_sessions(store, ticker, list(merged.values()), now)
        rep.sessions[ticker] = len(merged)
    return rep


# --- signals ------------------------------------------------------------------------------------------------


def _window(closed: Sequence[SessionDay], n: int, max_span_days: int) -> list[SessionDay] | None:
    """The last ``n`` sessions, or None when there are too few or a hole in the data makes them span too long."""
    if len(closed) < n:
        return None
    w = list(closed[-n:])
    return w if (w[-1].day - w[0].day).days <= max_span_days else None


def build_intraday_signals(
    ticker: str, sessions: Sequence[SessionDay], as_of: datetime, *, retrieved_at: datetime
) -> list[Feature]:
    """The six intraday signals as of ``as_of``. A missing or stale window leaves its signals absent, never imputed."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    closed = sorted((s for s in sessions if datetime.combine(s.day, CLOSE, tzinfo=NY) <= as_of), key=lambda s: s.day)
    if not closed or (as_of.astimezone(NY).date() - closed[-1].day).days > MAX_BAR_AGE_DAYS:
        return []
    out: list[Feature] = []
    add = feature_adder(out, ticker, as_of)
    when = datetime.combine(closed[-1].day, CLOSE, tzinfo=NY)
    source = f"databento:{ticker}"

    w5 = _window(closed, 5, 10)
    if w5:
        add("rv5m_5d", math.sqrt(statistics.fmean(s.rv5 for s in w5)), source, when, retrieved_at)
    w20 = _window(closed, 20, 35)
    if w20:
        add("rv5m_20d", math.sqrt(statistics.fmean(s.rv5 for s in w20)), source, when, retrieved_at)
        add("range_20d", statistics.fmean((s.high - s.low) / s.close for s in w20), source, when, retrieved_at)
        add("active_share_20d", statistics.fmean(s.active for s in w20), source, when, retrieved_at)
    w21 = _window(closed, 21, 36)
    if w21:
        gaps = [b.open / a.close - 1.0 for a, b in zip(w21, w21[1:], strict=False)]
        add("gap_vol_20d", statistics.stdev(gaps), source, when, retrieved_at)
    w60 = _window(closed, 60, 100)
    if w60 and w5:
        recent, base = statistics.fmean(s.volume for s in w5), statistics.fmean(s.volume for s in w60)
        if recent > 0 and base > 0:
            add("log_volume_surge", math.log(recent / base), source, when, retrieved_at)
    return out
