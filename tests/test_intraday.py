"""Minute bars to sessions, the six intraday signals, the pull's money rules, and the pre-registered comparison."""

from __future__ import annotations

import io
import math
import statistics
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from test_backtest import DATES
from test_splits_baselines import make_row

from equity_agents import cli
from equity_agents.backtest import INTRADAY_ALL, backtest_intraday
from equity_agents.intraday import (
    INTRADAY_FEATURES,
    PLAN,
    Bar1m,
    SessionDay,
    aggregate_sessions,
    build_intraday_signals,
    load_sessions,
    pull,
    year_chunks,
)
from equity_agents.prices import NY
from equity_agents.signals import MAGNITUDE_FEATURES
from equity_agents.store import RawStore


def at(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY).astimezone(UTC)


def bar(day, hour, minute, o=100.0, h=None, low=None, c=None, v=10.0):
    c = o if c is None else c
    high = h if h is not None else max(o, c)
    lo = low if low is not None else min(o, c)
    return Bar1m(at(day, hour, minute), o, high, lo, c, v)


WINTER, SUMMER = date(2021, 1, 20), date(2021, 7, 20)


class TestAggregate:
    def test_a_flat_full_session_has_no_variance_and_full_activity(self):
        bars = [bar(WINTER, 9 + (30 + i) // 60, (30 + i) % 60) for i in range(390)]
        (s,) = aggregate_sessions(bars)
        assert s.rv5 == 0.0 and s.active == 1.0 and s.open == s.close == 100.0 and s.volume == 3900.0

    def test_realised_variance_is_the_sum_of_squared_five_minute_log_returns(self):
        # One trade in the first five minutes moves the price 1%, and nothing else happens all day.
        (s,) = aggregate_sessions([bar(WINTER, 9, 34, o=100.0, c=101.0)])
        assert s.rv5 == pytest.approx(math.log(1.01) ** 2)
        assert s.active == pytest.approx(1 / 390) and s.close == 101.0

    def test_two_moves_add_up(self):
        bars = [bar(WINTER, 9, 34, o=100.0, c=101.0), bar(WINTER, 10, 4, o=101.0, c=99.0)]
        (s,) = aggregate_sessions(bars)
        assert s.rv5 == pytest.approx(math.log(1.01) ** 2 + math.log(99 / 101) ** 2)

    def test_only_regular_session_bars_count(self):
        bars = [
            bar(WINTER, 8, 0, o=50.0),  # pre-market
            bar(WINTER, 9, 29, o=60.0),  # one minute before the open
            bar(WINTER, 9, 30, o=100.0),
            bar(WINTER, 15, 59, o=100.0, c=102.0),
            bar(WINTER, 16, 0, o=999.0),  # the closing-auction minute and after are outside
            bar(WINTER, 18, 0, o=200.0),
        ]
        (s,) = aggregate_sessions(bars)
        assert s.open == 100.0 and s.close == 102.0 and s.high == 102.0 and s.low == 100.0 and s.volume == 20.0

    def test_summer_time_is_handled_by_new_york_time_not_a_fixed_offset(self):
        bars = [bar(SUMMER, 9, 30, o=100.0), bar(SUMMER, 15, 59, o=101.0)]
        assert bars[0].ts.hour == 13  # 09:30 EDT is 13:30 UTC; in winter it would be 14:30
        (s,) = aggregate_sessions(bars)
        assert s.open == 100.0 and s.close == 101.0

    def test_days_come_out_in_order_and_a_duplicate_minute_keeps_the_later_bar(self):
        d2 = WINTER + timedelta(days=1)
        bars = [bar(d2, 10, 0, o=5.0), bar(WINTER, 10, 0, o=3.0), bar(WINTER, 10, 0, o=4.0)]
        out = aggregate_sessions(bars)
        assert [s.day for s in out] == [WINTER, d2] and out[0].open == 4.0

    def test_unusable_prices_are_dropped(self):
        assert aggregate_sessions([bar(WINTER, 10, 0, o=0.0), bar(WINTER, 11, 0, o=-1.0)]) == []

    def test_session_round_trips_through_a_dict(self):
        (s,) = aggregate_sessions([bar(WINTER, 10, 0)])
        assert SessionDay.from_dict(s.to_dict()) == s


def sessions(n=70, end=date(2021, 3, 31), volume=1000.0, last5=2000.0, gap=0.01):
    """``n`` consecutive weekday sessions ending ``end``; opens alternate +-gap against the prior close."""
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    out = []
    for i, day in enumerate(days):
        sign = 1 if i % 2 else -1
        out.append(
            SessionDay(day, 100.0 * (1 + sign * gap), 103.0, 99.0, 100.0, last5 if i >= n - 5 else volume, 0.0001, 0.8)
        )
    return out


AS_OF = datetime(2021, 4, 1, 14, 0, tzinfo=UTC)  # Thursday 2021-04-01, 10:00 New York
FETCHED = datetime(2026, 12, 23, tzinfo=UTC)


class TestSignals:
    def feats(self, ses=None, as_of=AS_OF):
        f = build_intraday_signals("MSFT", ses if ses is not None else sessions(), as_of, retrieved_at=FETCHED)
        return {x.name: x for x in f}

    def test_every_signal_has_the_value_the_inputs_imply(self):
        f = self.feats()
        assert set(f) == set(INTRADAY_FEATURES)
        assert f["rv5m_5d"].value == pytest.approx(math.sqrt(0.0001)) == pytest.approx(0.01)
        assert f["rv5m_20d"].value == pytest.approx(0.01)
        assert f["range_20d"].value == pytest.approx(4.0 / 100.0)
        assert f["active_share_20d"].value == pytest.approx(0.8)
        gaps = [100.0 * (1 + (1 if i % 2 else -1) * 0.01) / 100.0 - 1 for i in range(20)]
        assert f["gap_vol_20d"].value == pytest.approx(statistics.stdev(gaps))
        recent, base = 2000.0, (55 * 1000.0 + 5 * 2000.0) / 60
        assert f["log_volume_surge"].value == pytest.approx(math.log(recent / base))

    def test_a_session_counts_only_after_its_close(self):
        morning = datetime(2021, 3, 31, 18, 0, tzinfo=UTC)  # 14:00 New York on the last session: still open
        f = self.feats(as_of=morning)
        assert f["rv5m_5d"].available_at == datetime(2021, 3, 30, 16, tzinfo=NY)  # the day before's close

    def test_a_stale_set_of_sessions_gives_nothing(self):
        assert self.feats(sessions(end=date(2021, 3, 1))) == {}

    def test_too_few_sessions_leaves_the_longer_windows_absent(self):
        f = self.feats(sessions(n=10))
        assert "rv5m_5d" in f and "rv5m_20d" not in f and "log_volume_surge" not in f

    def test_a_hole_in_the_data_is_not_papered_over(self):
        ses = sessions(n=70)
        gapped = ses[:40] + ses[55:]  # fifteen sessions missing in the middle of the 20-session window
        f = self.feats(gapped)
        assert "rv5m_5d" in f and "rv5m_20d" not in f and "gap_vol_20d" not in f

    def test_the_provenance_stamps(self):
        f = self.feats()
        assert all(x.reconstructed and not x.llm_derived and x.source_id == "databento:MSFT" for x in f.values())
        live = build_intraday_signals("MSFT", sessions(), AS_OF, retrieved_at=AS_OF - timedelta(hours=1))
        assert all(not x.reconstructed for x in live)

    def test_a_naive_time_is_refused(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            build_intraday_signals("MSFT", sessions(), datetime(2021, 4, 1), retrieved_at=FETCHED)


class FakeDatabento:
    """Prices every request, and returns one session of three minute bars for each download."""

    def __init__(self, cost=1.0, fail_pricing=(), fail_download=()):
        self.cost, self.fail_pricing, self.fail_download = cost, set(fail_pricing), set(fail_download)
        self.cost_calls, self.range_calls = [], []
        self.metadata, self.timeseries = self, self

    def get_cost(self, **kw):
        self.cost_calls.append(kw)
        if kw["symbols"][0] in self.fail_pricing:
            raise RuntimeError("pricing is down")
        return self.cost

    def get_range(self, **kw):
        self.range_calls.append(kw)
        if kw["symbols"][0] in self.fail_download:
            raise RuntimeError("download is down")
        day = date.fromisoformat(kw["start"])
        idx = pd.DatetimeIndex([at(day, 10, 0), at(day, 10, 1), at(day, 10, 2)], tz="UTC")
        frame = pd.DataFrame(
            {"open": [100.0, 101.0, 102.0], "high": [101.0, 102.0, 103.0], "low": [99.0, 100.0, 101.0],
             "close": [101.0, 102.0, 103.0], "volume": [5, 5, 5]}, index=idx,
        )  # fmt: skip

        class Result:
            def to_df(self_inner):
                return frame

        return Result()


NOW = datetime(2020, 3, 11, 15, tzinfo=UTC)  # a Wednesday; the last complete session is 2020-03-10


class TestPull:
    def test_a_dry_run_prices_everything_and_fetches_nothing(self, tmp_path):
        client = FakeDatabento(cost=0.5)
        rep = pull(client, RawStore(tmp_path), dry_run=True, now=NOW)
        assert client.range_calls == [] and rep.requests == 0 and rep.spent_usd == 0.0
        assert rep.estimated_usd == pytest.approx(0.5 * len(client.cost_calls)) and len(client.cost_calls) == 26
        assert not (tmp_path / "intraday_sessions").exists()

    def test_the_plan_uses_the_right_venue_and_ticker_history(self, tmp_path):
        client = FakeDatabento()
        pull(client, RawStore(tmp_path), dry_run=True, now=NOW)
        seen = {(c["dataset"], c["symbols"][0], c["schema"]) for c in client.cost_calls}
        assert ("XNYS.PILLAR", "VZ", "ohlcv-1m") in seen and ("XNAS.ITCH", "FB", "ohlcv-1m") in seen
        assert not any(sym == "META" for _, sym, _ in seen)  # the META ticker only exists from 2022-06
        foxa = min(c["start"] for c in client.cost_calls if c["symbols"] == ["FOXA"])
        assert foxa == "2019-03-20"
        # `end` is exclusive and is today (2020-03-11), so the last session requested is the 10th, never today's
        assert max(c["end"] for c in client.cost_calls) == "2020-03-11"

    def test_the_cap_stops_the_pull_before_it_is_exceeded(self, tmp_path):
        client = FakeDatabento(cost=1.0)
        rep = pull(client, RawStore(tmp_path), cap_usd=3.0, now=NOW)
        assert rep.stopped_on_cap and rep.spent_usd == 3.0 and rep.requests == 3 and len(client.range_calls) == 3

    def test_a_rerun_never_pays_for_a_piece_it_already_has(self, tmp_path):
        store = RawStore(tmp_path)
        first = FakeDatabento()
        pull(first, store, tickers=["MSFT"], now=NOW)
        second = FakeDatabento()
        rep = pull(second, store, tickers=["MSFT"], now=NOW)
        assert second.cost_calls == [] and second.range_calls == [] and rep.requests == 0
        assert rep.skipped_already_stored == 3 and rep.spent_usd == 0.0

    def test_a_failed_piece_is_reported_and_the_others_still_run(self, tmp_path):
        client = FakeDatabento(fail_download={"NFLX"}, fail_pricing={"PRGS"})
        rep = pull(client, RawStore(tmp_path), tickers=["NFLX", "PRGS", "MSFT"], now=NOW)
        assert len(rep.failures) == 6 and any("download failed" in f for f in rep.failures)
        assert any("pricing failed" in f for f in rep.failures)
        assert rep.sessions == {"MSFT": 3} and rep.requests == 3

    def test_sessions_are_stored_and_load_back(self, tmp_path):
        store = RawStore(tmp_path)
        pull(FakeDatabento(), store, tickers=["VZ"], now=NOW)
        got, when = load_sessions(store, "VZ")
        assert len(got) == 3 and when == NOW and all(s.volume == 15.0 for s in got)
        assert load_sessions(store, "ZZZ") == ([], None)

    def test_year_chunks_cover_the_range_exactly(self):
        chunks = year_chunks(date(2018, 5, 1), date(2020, 3, 10))
        assert chunks == [(date(2018, 5, 1), date(2019, 1, 1)), (date(2019, 1, 1), date(2020, 1, 1)),
                          (date(2020, 1, 1), date(2020, 3, 10))]  # fmt: skip
        assert year_chunks(date(2022, 6, 9), date(2020, 3, 10)) == []

    def test_every_evaluated_domestic_name_is_in_the_plan(self):
        assert {p[0] for p in PLAN} == {"NFLX", "PRGS", "CMCSA", "MSFT", "AMD", "NVDA", "FOXA", "META", "VZ"}


NAMES = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III"]


def exp_world(planted: bool, seed=0):
    """Size follows ``rv5m_20d`` (an intraday signal) when planted, so the daily-only forest cannot see it."""
    rng = np.random.default_rng(seed)
    rows, table = [], {}
    for t in NAMES:
        base = 0.05 + float(rng.normal(0, 0.003))
        for d in DATES:
            iv = float(abs(rng.normal(0.02, 0.01)))
            if planted:
                m = float(np.clip(iv * 2.5 + rng.normal(0, 0.005), 0.001, 0.4))
            else:
                m = float(abs(rng.normal(0.05, 0.03)))
            r = make_row(ticker=t, released=d, excess=m * float(rng.choice([-1, 1])))
            rows.append(r)
            vals = {n: float(abs(rng.normal(0.02, 0.01))) for n in INTRADAY_ALL}
            vals.update(mean_abs_reaction_all=base, last_abs_reaction=float(abs(rng.normal(0.05, 0.03))))
            if planted:
                vals["rv5m_20d"] = iv
            table[r.release_accession] = vals
    return rows, table


class TestExperiment:
    def test_the_same_rows_feed_both_variants(self):
        rows, table = exp_world(planted=True)
        rep = backtest_intraday(rows, table, min_train=20)
        assert rep["daily_only"]["n_scored"] == rep["daily_plus_intraday"]["n_scored"] == rep["n_scored"] > 50

    def test_an_intraday_signal_that_matters_is_found_and_beats_the_daily_only_forest(self):
        rows, table = exp_world(planted=True)
        rep = backtest_intraday(rows, table, min_train=20)
        assert rep["primary_b_vs_a"]["verdict"] == "beats the baseline"
        assert rep["daily_plus_intraday"]["mae"]["pred"] < rep["daily_only"]["mae"]["pred"]

    def test_noise_in_the_intraday_signals_does_not_beat_the_daily_only_forest(self):
        rows, table = exp_world(planted=False, seed=4)
        assert backtest_intraday(rows, table, min_train=20)["primary_b_vs_a"]["verdict"] != "beats the baseline"

    def test_it_is_deterministic(self):
        rows, table = exp_world(planted=True, seed=2)
        assert backtest_intraday(rows, table, min_train=20) == backtest_intraday(rows, table, min_train=20)

    def test_the_signal_set_is_the_registered_eleven(self):
        assert len(INTRADAY_ALL) == 11 == len(MAGNITUDE_FEATURES) + len(INTRADAY_FEATURES)


class TestCommands:
    def run(self, argv, tmp_path, client=None, now=NOW):
        out = io.StringIO()
        d = cli.Deps(databento=(lambda: client) if client else None, now=lambda: now)
        return cli.main([*argv, "--data-dir", str(tmp_path)], deps=d, out=out), out.getvalue()

    def test_a_dry_run_reports_the_estimate_and_writes_nothing(self, tmp_path):
        code, text = self.run(["intraday", "pull", "--dry-run", "--tickers", "VZ"], tmp_path, FakeDatabento(cost=0.5))
        assert code == cli.EXIT_OK and "estimated $1.50" in text and "Nothing was fetched" in text

    def test_hitting_the_cap_exits_incomplete_and_says_so(self, tmp_path):
        code, text = self.run(["intraday", "pull", "--cap", "1", "--tickers", "VZ"], tmp_path, FakeDatabento(cost=0.6))
        assert code == cli.EXIT_INCOMPLETE and "stopped: the next piece would have passed the cap" in text

    def test_a_pull_reports_what_it_fetched(self, tmp_path):
        code, text = self.run(["intraday", "pull", "--tickers", "VZ"], tmp_path, FakeDatabento(cost=0.5))
        assert code == cli.EXIT_OK and "fetched 3 piece(s)" in text and "VZ 3" in text

    def test_an_unknown_ticker_is_a_clean_error(self, tmp_path, capsys):
        code, _ = self.run(["intraday", "pull", "--tickers", "ZZZ"], tmp_path, FakeDatabento())
        assert code == cli.EXIT_USAGE and "not in the intraday plan" in capsys.readouterr().err

    def test_a_missing_key_is_a_clean_error_that_names_the_setting_only(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("DATABENTO_API_KEY", raising=False)
        code, _ = self.run(["intraday", "pull", "--dry-run"], tmp_path)
        assert code == cli.EXIT_USAGE and "DATABENTO_API_KEY is not set" in capsys.readouterr().err

    def test_the_backtest_needs_a_dataset_first(self, tmp_path, capsys):
        code, _ = self.run(["intraday", "backtest"], tmp_path)
        assert code == cli.EXIT_USAGE and "dataset build" in capsys.readouterr().err
