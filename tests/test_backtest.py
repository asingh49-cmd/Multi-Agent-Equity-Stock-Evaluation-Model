"""The backtest's statistics and its walk-forward discipline, on synthetic tables with known answers."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

import numpy as np
import pytest
from test_dataset import NOW, pulls
from test_splits_baselines import make_row

from equity_agents.backtest import (
    backtest_return,
    backtest_sue,
    cluster_mean_ci,
    rankdata,
    run_backtest,
    signal_table,
    spearman,
    verdict,
)
from equity_agents.signals import FEATURES

NAMES = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III"]
DATES = [(y, m, d) for y in (2018, 2019, 2020, 2021) for m, d in ((1, 15), (4, 15), (7, 15), (10, 15))]


def label_of(v: float) -> str:
    return "up" if v > 0.5 else "down" if v < -0.5 else "flat"


def world(signal_noise: float, seed: int = 0):
    """Nine names x sixteen quarters. The signal equals the outcome plus noise of the given size (0 = a perfect one)."""
    rng = np.random.default_rng(seed)
    rows, table = [], {}
    for i, t in enumerate(NAMES):
        for d in DATES:
            v = float(rng.normal(0, 1.5))
            ex = float(np.clip(v * 0.02 + rng.normal(0, 0.01), -0.25, 0.25))
            r = make_row(ticker=t, released=(d[0], d[1], d[2] + (i % 3)), label=label_of(v), excess=ex, sue_value=v)
            rows.append(r)
            s = v + float(rng.normal(0, signal_noise)) if signal_noise else v
            table[r.release_accession] = {
                "last_sue": s, "mean_sue_4": s, "last_reaction": ex + float(rng.normal(0, 0.001)), "pre_drift_20d": 0.0
            }  # fmt: skip
    return rows, table


def scramble(v: dict, rng) -> None:
    v.update(last_sue=float(rng.normal()), mean_sue_4=float(rng.normal()), last_reaction=float(rng.normal()) * 0.05)


class TestStatistics:
    def test_rankdata_averages_ties(self):
        assert rankdata([10, 20, 20, 30]).tolist() == [1.0, 2.5, 2.5, 4.0]
        assert rankdata([3, 1, 2]).tolist() == [3.0, 1.0, 2.0]

    def test_spearman_known_values(self):
        assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
        assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
        assert spearman([1, 1, 1], [1, 2, 3]) is None  # a constant score has no rank correlation

    def test_cluster_bootstrap_is_deterministic_and_centred_on_the_pooled_mean(self):
        clusters = {"q1": [1.0, 1.0], "q2": [0.0], "q3": [1.0, 0.0, 1.0], "q4": [0.0, 0.0]}
        a, b = cluster_mean_ci(clusters), cluster_mean_ci(clusters)
        assert a == b
        assert a["value"] == pytest.approx(4 / 8) and a["n"] == 8 and a["clusters"] == 4
        assert a["ci95"][0] <= a["value"] <= a["ci95"][1]

    def test_identical_clusters_give_a_zero_width_interval(self):
        ci = cluster_mean_ci({f"q{i}": [0.5] for i in range(5)})
        assert ci["ci95"] == pytest.approx([0.5, 0.5])

    def test_empty_input_says_so(self):
        assert cluster_mean_ci({}) == {"value": None, "ci95": None, "ci99": None, "n": 0, "clusters": 0}

    @pytest.mark.parametrize(
        ("ci", "word"),
        [
            ([0.01, 0.2], "beats"),
            ([-0.2, -0.01], "worse"),
            ([-0.1, 0.1], "not distinguishable"),
            ([0.0, 0.2], "not distinguishable"),  # touching zero is not beating it
        ],
    )
    def test_the_fixed_reading_rule(self, ci, word):
        assert word in verdict({"ci95": ci})
        assert verdict({"ci95": None}) == "not enough data"


class TestSignalTable:
    def test_a_real_world_table_passes_the_guard_with_no_rejects(self):
        rows = [make_row(ticker="MSFT", released=d, sue_value=0.5) for d in DATES[:8]]
        stock, etf = pulls(start=date(2017, 6, 1), end=date(2021, 3, 31))
        table, audit = signal_table(rows, {"MSFT": stock, "XLK": etf}, datetime(2026, 12, 23, tzinfo=UTC))
        assert audit["guard_rejects"] == 0 and audit["rows"] == 8
        assert audit["complete"] == 7  # the first quarter has no history, so it cannot be scored
        assert audit["missing_by_signal"]["last_sue"] == 1

    def test_missing_prices_leave_the_row_unscored_with_the_reason(self):
        rows = [make_row(ticker="MSFT", released=d) for d in DATES[:4]]
        _, audit = signal_table(rows, {}, NOW)
        assert audit["complete"] == 0 and audit["missing_by_signal"]["pre_drift_20d"] == 4


class TestBacktestSue:
    def test_a_perfect_signal_is_learned_and_beats_the_most_common_class(self):
        rows, table = world(signal_noise=0.0)
        out = backtest_sue(rows, table, min_train=20)
        assert out["folds_scored"] > 5 and out["converged"]
        assert out["on_the_same_rows"]["model"]["accuracy"] > 0.85
        assert out["model_minus_most_common"]["verdict"] == "beats the baseline"
        assert out["rank_correlation_with_realised_sue"]["value"] > 0.8

    def test_a_signal_of_pure_noise_does_not_beat_anything(self):
        rows, table = world(signal_noise=0.0, seed=1)
        rng = np.random.default_rng(99)
        for v in table.values():  # replace every signal with noise unrelated to the outcome
            scramble(v, rng)
        out = backtest_sue(rows, table, min_train=20)
        assert out["model_minus_most_common"]["verdict"] != "beats the baseline"
        assert out["model_minus_last_quarter"]["verdict"] != "beats the baseline"
        assert abs(out["rank_correlation_with_realised_sue"]["value"]) < 0.2

    def test_a_fold_never_sees_its_own_labels(self):
        rows, table = world(signal_noise=0.5, seed=2)
        base = backtest_sue(rows, table, min_train=20)
        last_q = {
            r.release_accession
            for r in rows
            if (r.release_published_at.year, r.release_published_at.month) == (2021, 10)
        }

        def flip(r):
            return replace(r, sue_label="down" if r.sue_label == "up" else "up") if r.release_accession in last_q else r

        flipped = [flip(r) for r in rows]
        again = backtest_sue(flipped, table, min_train=20)
        assert again["predicted_class_counts"] == base["predicted_class_counts"]  # predictions unchanged...
        assert again["model_all_scored"]["correct"] != base["model_all_scored"]["correct"]  # ...only the grading moved

    def test_too_few_complete_training_rows_skips_the_fold_rather_than_fitting_on_scraps(self):
        rows, table = world(signal_noise=0.0)
        out = backtest_sue(rows, {k: table[k] for k in list(table)[:20]}, min_train=5)
        assert out["n_scored"] == 0 and out["folds_skipped_too_few_complete_rows"] > 0

    def test_same_inputs_give_the_same_report(self):
        rows, table = world(signal_noise=1.0, seed=3)
        assert backtest_sue(rows, table, min_train=20) == backtest_sue(rows, table, min_train=20)


class TestBacktestReturn:
    def test_a_real_linear_relation_gives_a_smaller_error_than_predicting_zero(self):
        rows, table = world(signal_noise=0.0, seed=4)
        out = backtest_return(rows, table, min_train=20)
        assert out["mean_abs_error_model"] < out["mean_abs_excess_return_predict_zero"]
        assert out["zero_minus_model_abs_error"]["verdict"] == "beats the baseline"

    def test_noise_is_reported_as_not_beating_zero(self):
        rows, table = world(signal_noise=0.0, seed=5)
        rng = np.random.default_rng(7)
        for v in table.values():
            scramble(v, rng)
        out = backtest_return(rows, table, min_train=20)
        assert out["zero_minus_model_abs_error"]["verdict"] != "beats the baseline"


class TestRunBacktest:
    def test_the_report_states_what_was_tried_and_that_nothing_was_tuned(self):
        rows = [make_row(ticker="MSFT", released=d) for d in DATES]  # a real ticker: the ETF lookup needs one
        rep = run_backtest(rows, {}, NOW, min_train=20)
        d = rep["design"]
        assert d["features_tried"] == len(FEATURES) == 4 and "none" in d["tuning"]
        assert rep["signals"]["guard_rejects"] == 0


class TestMaterialityTable:
    """The pre-registered 'material' rule: the whole interval above zero AND a big enough point estimate."""

    def cmp(self, value, verdict):
        if value is None:
            return {"value": None, "ci95": None, "ci99": None, "verdict": verdict}
        ci95, ci99 = [value - 0.01, value + 0.01], [value - 0.02, value + 0.02]
        return {"value": value, "ci95": ci95, "ci99": ci99, "verdict": verdict}

    def report(self, sue, ret, mag):
        return {
            "sue": {"model_minus_last_quarter": sue},
            "return": {"zero_minus_model_abs_error": ret},
            "magnitude": {"primary_model_vs_name_mean": mag},
            "tree_family": {"design": {}, "forest": {"sue": {"model_minus_last_quarter": sue},
                            "return": {"zero_minus_model_abs_error": ret},
                            "magnitude": {"primary_model_vs_name_mean": mag}}},
        }  # fmt: skip

    def test_a_win_must_clear_the_threshold_to_count_as_material(self):
        from equity_agents.backtest import materiality_table

        win, no = "beats the baseline", "not distinguishable"
        rep = self.report(self.cmp(0.025, win), self.cmp(0.0005, win), self.cmp(0.002, no))
        got = {(r["model"], r["target"]): r["material"] for r in materiality_table(rep)}
        assert got[("linear", "SUE class")] is True  # +2.5 points clears 2.0
        assert got[("linear", "signed return")] is False  # a win, but 0.05 points is under 0.10
        assert got[("linear", "reaction size")] is False  # big enough but the interval includes zero
        assert ("forest", "SUE class") in got and len(got) == 6

    def test_a_loss_is_never_material_and_text_lists_every_line(self):
        from equity_agents.backtest import format_materiality, materiality_table

        worse, missing, flat = "worse than the baseline", "not enough data", "not distinguishable"
        rep = self.report(self.cmp(-0.05, worse), self.cmp(None, missing), self.cmp(0.0, flat))
        rows = materiality_table(rep)
        assert not any(r["material"] for r in rows)
        assert len(format_materiality(rows)) == 1 + len(rows)
