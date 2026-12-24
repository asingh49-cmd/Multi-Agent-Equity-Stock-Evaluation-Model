"""Prices, splits and the secondary target: 5-trading-day excess return after an earnings release (SPEC.md sections
3 and 6).

Yahoo's ``Close`` is already split-adjusted and ``Adj Close`` is also dividend-adjusted, and both are revised
retroactively, so a series is only consistent within **one pull**. Rules enforced here:
- a pull is stored whole, with its retrieval time, and visible only from that time (``published_at = retrieved_at``);
- a return is computed from the ``Adj Close`` of a single pull per series, never by splicing pulls;
- that pull must have been taken after the return window closed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from equity_agents.eps import Split
from equity_agents.store import RawStore

NY = ZoneInfo("America/New_York")
OPEN, CLOSE = time(9, 30), time(16, 0)
HORIZON = 5  # trading days after the release

# Default market adjustment per name (SPEC.md section 3). A starting choice, open to review.
SECTOR_ETF = {
    "NFLX": "XLC",
    "META": "XLC",
    "CMCSA": "XLC",
    "FOXA": "XLC",
    "VZ": "XLC",
    "SPOT": "XLC",
    "MSFT": "XLK",
    "PRGS": "XLK",
    "NVDA": "SMH",
    "AMD": "SMH",
    "SKHY": "SMH",
}


@dataclass(frozen=True)
class Bar:
    day: date
    close: float  # split-adjusted, as Yahoo reports it
    adj_close: float  # split- and dividend-adjusted
    volume: float | None = None  # shares; None in pulls stored before volume was kept, or when Yahoo gave none


@dataclass(frozen=True)
class PricePull:
    ticker: str
    retrieved_at: datetime
    bars: tuple[Bar, ...]
    splits: tuple[Split, ...]

    def to_bytes(self) -> bytes:
        return json.dumps(
            {
                "ticker": self.ticker,
                "retrieved_at": self.retrieved_at.isoformat(),
                "bars": [[b.day.isoformat(), b.close, b.adj_close, b.volume] for b in self.bars],
                "splits": [[s.effective.isoformat(), s.ratio] for s in self.splits],
            }
        ).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> PricePull:
        d = json.loads(data)
        return cls(
            ticker=d["ticker"],
            retrieved_at=datetime.fromisoformat(d["retrieved_at"]),
            bars=tuple(Bar(date.fromisoformat(row[0]), row[1], row[2], *row[3:4]) for row in d["bars"]),
            splits=tuple(Split(date.fromisoformat(a), r) for a, r in d["splits"]),
        )


Fetcher = Callable[[str, date, date], tuple[Sequence[Bar], Sequence[Split]]]


def yahoo_fetch(ticker: str, start: date, end: date) -> tuple[list[Bar], list[Split]]:
    """Daily bars for [start, end) and the full split history, from Yahoo Finance via yfinance."""
    import yfinance as yf  # imported here so tests and offline use never need it

    t = yf.Ticker(ticker)
    df = t.history(start=start.isoformat(), end=end.isoformat(), auto_adjust=False, actions=False)
    has_volume = "Volume" in df.columns
    bars = [
        Bar(
            idx.date(),
            float(row["Close"]),
            float(row["Adj Close"]),
            float(row["Volume"]) if has_volume and row["Volume"] == row["Volume"] else None,
        )
        for idx, row in df.iterrows()
        if row["Close"] == row["Close"] and row["Adj Close"] == row["Adj Close"]  # drop NaN rows
    ]
    splits = [Split(idx.date(), float(r)) for idx, r in t.splits.items() if r and r > 0]
    return bars, splits


def fetch_pull(
    ticker: str, start: date, end: date, *, fetcher: Fetcher = yahoo_fetch, now: datetime | None = None
) -> PricePull:
    bars, splits = fetcher(ticker, start, end)
    return PricePull(
        ticker=ticker.upper(),
        retrieved_at=(now or datetime.now(UTC)).astimezone(UTC),
        bars=tuple(sorted(bars, key=lambda b: b.day)),
        splits=tuple(sorted(splits, key=lambda s: s.effective)),
    )


def save_pull(store: RawStore, pull: PricePull) -> None:
    """Visible only from its retrieval time, which is the conservative point-in-time stamp for prices."""
    store.put(
        "prices",
        pull.ticker,
        pull.to_bytes(),
        url=f"yahoo-finance:{pull.ticker}",
        published_at=pull.retrieved_at,
        retrieved_at=pull.retrieved_at,
    )


def load_pull(store: RawStore, ticker: str, *, as_of: datetime | None = None) -> PricePull | None:
    rec = store.get("prices", ticker.upper(), as_of=as_of)
    return PricePull.from_bytes(rec.read_bytes()) if rec else None


# --- event window and return --------------------------------------------------------------------------------


@dataclass(frozen=True)
class EventReturn:
    timing: str  # "bmo" (before open), "amc" (after close) or "intraday" (flagged: part of the move came first)
    baseline_day: date
    end_day: date
    value: float


def release_timing(accepted_at: datetime) -> tuple[str, date]:
    """Classify a release time (timezone-aware) against the US market session. Returns (timing, New York date)."""
    local = accepted_at.astimezone(NY)
    t = local.time()
    if t >= CLOSE:
        return "amc", local.date()
    if t < OPEN:
        return "bmo", local.date()
    return "intraday", local.date()


def _baseline_index(days: list[date], timing: str, release_day: date) -> int | None:
    """Index of the last close before the release was public."""
    for i in range(len(days) - 1, -1, -1):
        d = days[i]
        if (d <= release_day) if timing == "amc" else (d < release_day):
            return i
    return None


def event_return(pull: PricePull, accepted_at: datetime, *, horizon: int = HORIZON) -> EventReturn | None:
    """Adj Close return from the last close before the release to ``horizon`` trading days later.

    Returns None when the pull does not have enough bars. Raises if the pull was taken before the window closed,
    because a revised or incomplete series must never become a label.
    """
    timing, release_day = release_timing(accepted_at)
    days = [b.day for b in pull.bars]
    i = _baseline_index(days, timing, release_day)
    if i is None or i + horizon >= len(days):
        return None
    base, end = pull.bars[i], pull.bars[i + horizon]
    window_closes = datetime.combine(end.day, CLOSE, tzinfo=NY)
    if pull.retrieved_at < window_closes:
        raise ValueError(
            f"{pull.ticker}: pull retrieved {pull.retrieved_at.isoformat()} is before the window closed at "
            f"{window_closes.isoformat()}"
        )
    return EventReturn(timing, base.day, end.day, end.adj_close / base.adj_close - 1.0)


def excess_event_return(
    stock: PricePull, etf: PricePull, accepted_at: datetime, *, horizon: int = HORIZON
) -> EventReturn | None:
    """Stock return minus the sector ETF return over the same two dates. Each from its own single pull."""
    s = event_return(stock, accepted_at, horizon=horizon)
    if s is None:
        return None
    by_day = {b.day: b for b in etf.bars}
    if s.baseline_day not in by_day or s.end_day not in by_day:
        return None
    if etf.retrieved_at < datetime.combine(s.end_day, CLOSE, tzinfo=NY):
        raise ValueError(f"{etf.ticker}: pull was taken before the window closed")
    e = by_day[s.end_day].adj_close / by_day[s.baseline_day].adj_close - 1.0
    return EventReturn(s.timing, s.baseline_day, s.end_day, s.value - e)


def register_etfs(mapping: dict[str, str]) -> None:
    """Add sector ETFs for names outside the original nine (the larger-universe sample); never changes one."""
    for ticker, etf in mapping.items():
        key = ticker.upper()
        if SECTOR_ETF.setdefault(key, etf) != etf:
            raise ValueError(f"{key} already maps to {SECTOR_ETF[key]}, not {etf}")


def sector_etf(ticker: str) -> str:
    try:
        return SECTOR_ETF[ticker.upper()]
    except KeyError:
        raise KeyError(f"no sector ETF configured for {ticker}") from None
