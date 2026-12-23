"""The reaction-size experiment's signals and backtest (pre-registered in docs/eval_log.md, 2026-12-23)."""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from test_backtest import DATES
from test_dataset import ny
from test_splits_baselines import make_row

from equity_agents.backtest import backtest_magnitude, run_backtest, top_capture
from equity_agents.prices import NY, Bar, PricePull
from equity_agents.signals import MAGNITUDE_FEATURES, build_magnitude_signals, complete, values

AS_OF = ny(2021, 6, 15, 9, 0)  # a Tuesday morning; the last closed bar is Monday 2021-06-14
BUILT = datetime(2026, 12, 24, tzinfo=UTC)


def mk(**kw):
    return make_row(**{"ticker": "MSFT", **kw})


def bars(n=200, end=date(2021, 6, 14), growth=None, volume=None):
    """``n`` weekday bars ending ``end``. ``growth(i)`` is bar i's price multiplier; ``volume(i)`` its volume."""
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    out, px = [], 100.0
    for i, day in enumerate(days):
        px *= growth(i) if growth else 1.0
        out.append(Bar(day, px, px, volume(i) if volume else None))
    return tuple(out)


FETCHED = ny(2021, 6, 14, 20, 0)


def pull(ticker, b, retrieved=FETCHED):
    return PricePull(ticker, retrieved, b, ())


def alternating(i):
    return 1.01 if i % 2 else 1 / 1.01


class TestPriceVolume:
    def test_volume_survives_a_round_trip(self):
        p = pull("MSFT", bars(5, volume=lambda i: 1000.0 + i))
        back = PricePull.from_bytes(p.to_bytes())
        assert [b.volume for b in back.bars] == [1000.0, 1001.0, 1002.0, 1003.0, 1004.0]

    def test_pulls_stored_before_volume_was_kept_still_load_with_none(self):
        old = {"ticker": "MSFT", "retrieved_at": "2021-06-14T20:00:00+00:00",
               "bars": [["2021-06-14", 100.0, 99.0]], "splits": []}  # fmt: skip
        back = PricePull.from_bytes(json.dumps(old).encode())
        assert back.bars[0].volume is None and back.bars[0].adj_close == 99.0


class TestMagnitudeSignals:
    def sigs(self, history=(), stock=None, etf=None, as_of=AS_OF):
        f = build_magnitude_signals("MSFT", list(history), stock, etf, as_of, rows_retrieved_at=BUILT)
        return {x.name: x for x in f}

    def history(self):
        dates, excess = [(2020, 4, 15), (2020, 7, 15), (2020, 10, 15)], [0.04, -0.10, 0.02]
        return [mk(released=d, excess=x) for d, x in zip(dates, excess, strict=True)]

    def test_reaction_signals_use_absolute_values_and_the_last_is_clipped(self):
        h = [*self.history(), mk(released=(2021, 1, 15), excess=-0.45)]
        f = self.sigs(h)
        assert f["last_abs_reaction"].value == 0.30
        # the average itself is not clipped, only the single last value is
        assert f["mean_abs_reaction_all"].value == pytest.approx((0.04 + 0.10 + 0.02 + 0.45) / 4)

    def test_the_average_needs_two_reactions_and_the_last_needs_one(self):
        one = self.sigs([mk(released=(2020, 4, 15), excess=-0.07)])
        assert one["last_abs_reaction"].value == pytest.approx(0.07) and "mean_abs_reaction_all" not in one
        assert self.sigs([]) == {}

    def test_realised_volatility_is_the_std_of_daily_excess_log_returns(self):
        stock, etf = pull("MSFT", bars(growth=alternating)), pull("XLK", bars())
        f = self.sigs(stock=stock, etf=etf)
        step = math.log(1.01)
        want20 = statistics.stdev([step if i % 2 else -step for i in range(20)])
        assert f["rv_20d"].value == pytest.approx(want20) and f["rv_60d"].value > 0

    def test_a_constant_drift_has_no_volatility(self):
        stock, etf = pull("MSFT", bars(growth=lambda i: 1.01)), pull("XLK", bars())
        assert self.sigs(stock=stock, etf=etf)["rv_60d"].value == pytest.approx(0.0, abs=1e-12)

    def test_the_etf_is_subtracted(self):
        stock, etf = pull("MSFT", bars(growth=alternating)), pull("XLK", bars(growth=alternating))
        assert self.sigs(stock=stock, etf=etf)["rv_20d"].value == pytest.approx(0.0, abs=1e-12)

    def test_volume_ratio_compares_the_last_20_days_with_the_last_120(self):
        n = 200
        vol = lambda i: 200.0 if i >= n - 20 else 100.0  # noqa: E731
        f = self.sigs(stock=pull("MSFT", bars(n, volume=vol)), etf=pull("XLK", bars(n)))
        long_mean = (100 * 100.0 + 20 * 200.0) / 120
        assert f["log_volume_ratio"].value == pytest.approx(math.log(200.0 / long_mean))

    def test_no_volume_means_no_volume_signal_but_volatility_survives(self):
        f = self.sigs(stock=pull("MSFT", bars(growth=alternating)), etf=pull("XLK", bars()))
        assert "log_volume_ratio" not in f and "rv_60d" in f

    def test_too_short_a_history_gives_no_signal_rather_than_a_noisy_one(self):
        f = self.sigs(stock=pull("MSFT", bars(40, growth=alternating)), etf=pull("XLK", bars(40)))
        assert "rv_20d" in f and "rv_60d" not in f and "log_volume_ratio" not in f

    def test_a_bar_whose_close_has_not_passed_is_not_used(self):
        stock, etf = pull("MSFT", bars(growth=alternating)), pull("XLK", bars())
        before_close = ny(2021, 6, 14, 15, 0)  # Monday afternoon: Monday's own bar is still open
        f = self.sigs(stock=stock, etf=etf, as_of=before_close)
        assert f["rv_20d"].available_at == datetime(2021, 6, 11, 16, tzinfo=NY)  # Friday's close, not Monday's

    def test_a_stale_pull_gives_nothing(self):
        stock, etf = pull("MSFT", bars(end=date(2021, 5, 20))), pull("XLK", bars(end=date(2021, 5, 20)))
        assert self.sigs(stock=stock, etf=etf) == {}

    def test_a_reaction_that_was_not_yet_known_is_not_used(self):
        later = mk(released=(2021, 6, 10), excess=0.20, eps_filed=date(2021, 7, 1), end_day=date(2021, 6, 17))
        f = self.sigs([*self.history(), later])
        assert f["last_abs_reaction"].value == pytest.approx(0.02)

    def test_complete_requires_all_five(self):
        stock = pull("MSFT", bars(growth=alternating, volume=lambda i: 100.0 + i))
        feats = build_magnitude_signals(
            "MSFT", self.history(), stock, pull("XLK", bars()), AS_OF, rows_retrieved_at=BUILT
        )
        v = values(feats, MAGNITUDE_FEATURES)
        assert complete(v, MAGNITUDE_FEATURES) and len(MAGNITUDE_FEATURES) == 5
        v.pop("rv_60d")
        assert not complete(v, MAGNITUDE_FEATURES)


NAMES = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III"]


def world(planted: bool, seed=0):
    """Nine names x sixteen quarters. With ``planted`` the size follows ``rv_60d``; otherwise every signal is noise."""
    rng = np.random.default_rng(seed)
    rows, table = [], {}
    for t in NAMES:
        base = 0.05 + float(rng.normal(0, 0.003))  # companies look alike: their own average says little
        for d in DATES:
            rv = float(abs(rng.normal(0.02, 0.01)))
            if planted:
                m = float(np.clip(rv * 2.5 + rng.normal(0, 0.005), 0.001, 0.4))
            else:
                m = float(abs(rng.normal(0.05, 0.03)))
            r = make_row(ticker=t, released=d, excess=m * float(rng.choice([-1, 1])))
            rows.append(r)
            table[r.release_accession] = {
                "mean_abs_reaction_all": base,
                "last_abs_reaction": float(abs(rng.normal(0.05, 0.03))),
                "rv_60d": rv if planted else float(abs(rng.normal(0.02, 0.01))),
                "rv_20d": float(abs(rng.normal(0.02, 0.01))),
                "log_volume_ratio": float(rng.normal()),
            }
    return rows, table


class TestBacktestMagnitude:
    def test_a_planted_relationship_is_found_and_beats_the_companys_own_average(self):
        rows, table = world(planted=True)
        out = backtest_magnitude(rows, table, min_train=20)
        assert out["folds_scored"] > 5
        assert out["mae"]["pred"] < out["mae"]["b_name"]
        assert out["primary_model_vs_name_mean"]["verdict"] == "beats the baseline"
        assert out["secondary"]["rank_correlation_model"]["value"] > 0.5

    def test_noise_is_reported_as_not_beating_it(self):
        rows, table = world(planted=False, seed=1)
        out = backtest_magnitude(rows, table, min_train=20)
        assert out["primary_model_vs_name_mean"]["verdict"] != "beats the baseline"

    def test_a_fold_never_sees_its_own_outcomes(self):
        rows, table = world(planted=True, seed=2)
        base = backtest_magnitude(rows, table, min_train=20)
        last = {
            r.release_accession
            for r in rows
            if (r.release_published_at.year, r.release_published_at.month) == (2021, 10)
        }
        flipped = [replace(r, excess_return=0.39) if r.release_accession in last else r for r in rows]
        again = backtest_magnitude(flipped, table, min_train=20)
        assert again["last_fold_model_id"] == base["last_fold_model_id"]  # the last fold is fitted without that quarter
        assert again["mae"]["pred"] != base["mae"]["pred"]  # only the grading moved

    def test_too_little_complete_history_skips_the_folds(self):
        rows, table = world(planted=True)
        out = backtest_magnitude(rows, {k: table[k] for k in list(table)[:20]}, min_train=5)
        assert out["n_scored"] == 0 and out["folds_skipped_too_few_complete_rows"] > 0

    def test_same_inputs_give_the_same_report(self):
        rows, table = world(planted=True, seed=3)
        assert backtest_magnitude(rows, table, min_train=20) == backtest_magnitude(rows, table, min_train=20)


class TestTopCapture:
    def recs(self, pred, truth):
        return [{"ticker": t, "quarter": "2020Q1", "p": pred[t], "m": truth[t]} for t in pred]

    def test_hand_calculated_capture_and_chance(self):
        pred = dict(zip("ABCDEF", [6, 5, 4, 3, 2, 1], strict=True))
        truth = dict(zip("ABCDEF", [6, 5, 1, 4, 3, 2], strict=True))  # truth top three: A, B, D; predicted: A, B, C
        out = top_capture(self.recs(pred, truth), "p", "m")
        assert out["mean_captured"] == 2.0 and out["chance"] == pytest.approx(9 / 6) and out["quarters"] == 1

    def test_a_quarter_with_too_few_names_is_skipped(self):
        pred = dict(zip("ABCDE", [5, 4, 3, 2, 1], strict=True))
        assert top_capture(self.recs(pred, pred), "p", "m")["mean_captured"] is None


def test_run_backtest_reports_the_size_experiment_and_sums_the_guard_rejects():
    rows = [mk(released=d) for d in DATES]
    rep = run_backtest(rows, {}, BUILT, min_train=20)
    assert rep["magnitude"]["n_scored"] == 0 and rep["design"]["magnitude"]["signals"] == list(MAGNITUDE_FEATURES)
    assert rep["signals"]["guard_rejects"] == 0 and "magnitude" in rep["signals"]
