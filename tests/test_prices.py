from datetime import UTC, date, datetime, timedelta

import pytest

from equity_agents.eps import Split
from equity_agents.prices import (
    NY,
    Bar,
    PricePull,
    event_return,
    excess_event_return,
    fetch_pull,
    load_pull,
    release_timing,
    save_pull,
    sector_etf,
)
from equity_agents.store import RawStore

LATE = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)  # far after every window below


def weekdays(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def pull(ticker="AAA", start=date(2027, 1, 4), n=20, base=100.0, step=1.0, retrieved=LATE, skip=()):
    days = [d for d in weekdays(start, n + len(skip)) if d not in skip][:n]
    bars = tuple(Bar(d, base + step * i, base + step * i) for i, d in enumerate(days))
    return PricePull(ticker, retrieved, bars, ())


def ny(day, hh, mm=0):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=NY)


# --- timing -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hh,mm,expected",
    [(6, 0, "bmo"), (9, 29, "bmo"), (9, 30, "intraday"), (15, 59, "intraday"), (16, 0, "amc"), (21, 5, "amc")],
)
def test_release_timing(hh, mm, expected):
    assert release_timing(ny(date(2027, 1, 21), hh, mm))[0] == expected


def test_release_timing_converts_utc_to_new_york():
    # 21:05 UTC in January is 16:05 New York: after the close.
    assert release_timing(datetime(2027, 1, 21, 21, 5, tzinfo=UTC)) == ("amc", date(2027, 1, 21))


# --- event return -------------------------------------------------------------------------------------------


def test_after_close_release_uses_that_days_close_as_baseline():
    p = pull()  # closes 100, 101, 102, ... on Jan 4, 5, 6, ...
    r = event_return(p, ny(date(2027, 1, 6), 17))  # Wednesday after close
    assert r.timing == "amc" and r.baseline_day == date(2027, 1, 6)
    assert r.end_day == date(2027, 1, 13)  # five trading days later
    assert r.value == pytest.approx(107.0 / 102.0 - 1)


def test_before_open_release_uses_the_previous_close_as_baseline():
    p = pull()
    r = event_return(p, ny(date(2027, 1, 6), 7))  # Wednesday before the open
    assert r.timing == "bmo" and r.baseline_day == date(2027, 1, 5)
    assert r.end_day == date(2027, 1, 12)


def test_intraday_release_is_flagged_and_uses_the_previous_close():
    r = event_return(pull(), ny(date(2027, 1, 6), 12))
    assert r.timing == "intraday" and r.baseline_day == date(2027, 1, 5)


def test_weekend_release_baselines_on_the_friday_close():
    r = event_return(pull(), ny(date(2027, 1, 9), 10))  # Saturday
    assert r.baseline_day == date(2027, 1, 8)


def test_a_market_holiday_is_skipped_because_the_calendar_comes_from_the_bars():
    p = pull(skip=(date(2027, 1, 11),))  # pretend Monday the 11th was a holiday
    r = event_return(p, ny(date(2027, 1, 8), 17))  # Friday after close
    assert r.baseline_day == date(2027, 1, 8)
    assert r.end_day == date(2027, 1, 18)  # the five trading days after the 8th are 12, 13, 14, 15 and 18


def test_not_enough_bars_returns_none():
    p = pull(n=6)
    assert event_return(p, ny(date(2027, 1, 6), 17)) is None


def test_release_before_the_first_bar_returns_none():
    assert event_return(pull(), ny(date(2027, 1, 4), 7)) is None


def test_a_pull_taken_before_the_window_closed_is_refused():
    early = pull(retrieved=datetime(2027, 1, 7, 12, 0, tzinfo=UTC))
    with pytest.raises(ValueError, match="before the window closed"):
        event_return(early, ny(date(2027, 1, 6), 17))


def test_a_pull_taken_just_after_the_closing_bell_is_accepted():
    end = date(2027, 1, 13)
    ok = pull(retrieved=datetime(end.year, end.month, end.day, 16, 1, tzinfo=NY))
    assert event_return(ok, ny(date(2027, 1, 6), 17)) is not None


def test_adj_close_not_close_drives_the_return():
    bars = tuple(
        Bar(d, 100.0, 50.0 + 5 * i) for i, d in enumerate(weekdays(date(2027, 1, 4), 12))
    )  # close is flat, adj_close rises
    r = event_return(PricePull("AAA", LATE, bars, ()), ny(date(2027, 1, 5), 17))
    assert r.value == pytest.approx((50 + 5 * 6) / (50 + 5 * 1) - 1)


# --- excess return ------------------------------------------------------------------------------------------


def test_excess_return_subtracts_the_etf_over_the_same_dates():
    stock = pull("AAA", step=2.0)  # 100, 102, 104, ...
    etf = pull("XLC", base=50.0, step=0.5)
    when = ny(date(2027, 1, 6), 17)
    r = excess_event_return(stock, etf, when)
    s = (100 + 2 * 7) / (100 + 2 * 2) - 1
    e = (50 + 0.5 * 7) / (50 + 0.5 * 2) - 1
    assert r.value == pytest.approx(s - e)


def test_excess_return_none_when_the_etf_lacks_the_dates():
    stock = pull("AAA")
    etf = pull("XLC", start=date(2027, 1, 11))
    assert excess_event_return(stock, etf, ny(date(2027, 1, 6), 17)) is None


def test_excess_return_refuses_an_early_etf_pull():
    stock = pull("AAA")
    etf = pull("XLC", retrieved=datetime(2027, 1, 7, 12, 0, tzinfo=UTC))
    with pytest.raises(ValueError):
        excess_event_return(stock, etf, ny(date(2027, 1, 6), 17))


# --- fetch, store, config -----------------------------------------------------------------------------------


def fake_fetcher(ticker, start, end):
    return [Bar(date(2027, 1, 5), 10.0, 9.5), Bar(date(2027, 1, 4), 9.0, 8.5)], [Split(date(2020, 1, 1), 2.0)]


def test_fetch_pull_sorts_and_uppercases_and_stamps_utc():
    when = datetime(2027, 2, 1, 12, tzinfo=NY)
    p = fetch_pull("nflx", date(2027, 1, 1), date(2027, 2, 1), fetcher=fake_fetcher, now=when)
    assert p.ticker == "NFLX"
    assert [b.day for b in p.bars] == [date(2027, 1, 4), date(2027, 1, 5)]
    assert p.retrieved_at.utcoffset().total_seconds() == 0


def test_bytes_roundtrip():
    p = fetch_pull("AAA", date(2027, 1, 1), date(2027, 2, 1), fetcher=fake_fetcher, now=LATE)
    assert PricePull.from_bytes(p.to_bytes()) == p


def test_saved_pull_is_invisible_before_it_was_retrieved(tmp_path):
    store = RawStore(tmp_path)
    p = fetch_pull("AAA", date(2027, 1, 1), date(2027, 2, 1), fetcher=fake_fetcher, now=LATE)
    save_pull(store, p)
    assert load_pull(store, "aaa", as_of=LATE - timedelta(days=1)) is None
    assert load_pull(store, "aaa", as_of=LATE) == p


def test_two_pulls_are_kept_as_separate_versions_and_never_spliced(tmp_path):
    store = RawStore(tmp_path)
    a = fetch_pull("AAA", date(2027, 1, 1), date(2027, 2, 1), fetcher=fake_fetcher, now=LATE)

    def revised(t, s, e):
        return [Bar(date(2027, 1, 4), 9.0, 8.0), Bar(date(2027, 1, 5), 10.0, 9.0)], []

    b = fetch_pull("AAA", date(2027, 1, 1), date(2027, 2, 1), fetcher=revised, now=LATE + timedelta(days=30))
    save_pull(store, a)
    save_pull(store, b)
    assert len(store.versions("prices", "AAA")) == 2
    assert load_pull(store, "AAA", as_of=LATE + timedelta(days=1)) == a
    assert load_pull(store, "AAA") == b


def test_sector_etf_mapping_and_unknown_ticker():
    assert sector_etf("nflx") == "XLC"
    assert sector_etf("NVDA") == "SMH"
    with pytest.raises(KeyError):
        sector_etf("ZZZZ")
