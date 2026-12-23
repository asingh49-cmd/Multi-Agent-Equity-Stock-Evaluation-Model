"""Tree and forest models and the pre-registered family comparison (docs/eval_log.md, 2026-12-23)."""

from __future__ import annotations

import numpy as np
import pytest
from test_backtest import DATES
from test_dataset import NOW
from test_splits_baselines import make_row

from equity_agents.backtest import (
    FAMILIES,
    _sue,
    cluster_mean_ci,
    format_tree_family,
    run_tree_family,
    verdict,
)
from equity_agents.model import (
    CLASSES,
    FOREST_PARAMS,
    TREE_PARAMS,
    ForestClassifierModel,
    ForestRegressorModel,
    ModelError,
    SoftmaxModel,
    TreeClassifierModel,
    TreeRegressorModel,
)
from equity_agents.signals import FEATURES

NAMES = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III"]


def xor_data(n=240, seed=0):
    """The label is "up" when two signals share a sign and "down" otherwise: no linear rule can express that."""
    rng = np.random.default_rng(seed)
    a, b = rng.normal(size=n), rng.normal(size=n)
    rows = [{"a": float(x), "b": float(y)} for x, y in zip(a, b, strict=True)]
    return rows, ["up" if x * y > 0 else "down" for x, y in zip(a, b, strict=True)]


def band_data(n=240, seed=0):
    """"up" when the signal is extreme in either direction, "flat" otherwise: a threshold rule, not a linear one."""
    rng = np.random.default_rng(seed)
    a, b = rng.normal(size=n), rng.normal(size=n)
    rows = [{"a": float(x), "b": float(y)} for x, y in zip(a, b, strict=True)]
    return rows, ["up" if abs(x) > 0.8 else "flat" for x in a]


class TestAdapters:
    def test_a_tree_learns_a_threshold_rule_a_linear_model_cannot(self):
        rows, labels = band_data()
        tree = TreeClassifierModel.fit(rows, labels, ["a", "b"])
        lin = SoftmaxModel.fit(rows, labels, ["a", "b"])
        acc = lambda m: np.mean([p == t for p, t in zip(m.predict_class(rows), labels, strict=True)])  # noqa: E731
        assert acc(tree) > 0.95 and acc(lin) < 0.8

    def test_the_forest_also_finds_an_interaction_that_defeats_a_linear_model(self):
        rows, labels = xor_data()
        forest = ForestClassifierModel.fit(rows, labels, ["a", "b"])
        lin = SoftmaxModel.fit(rows, labels, ["a", "b"])
        acc = lambda m: np.mean([p == t for p, t in zip(m.predict_class(rows), labels, strict=True)])  # noqa: E731
        assert acc(forest) > 0.85 and acc(lin) < 0.65

    def test_probabilities_follow_the_fixed_class_order_and_sum_to_one(self):
        rows, labels = xor_data()
        p = TreeClassifierModel.fit(rows, labels, ["a", "b"]).predict_proba(rows)
        assert p.shape == (len(rows), 3) and np.allclose(p.sum(axis=1), 1.0)
        assert CLASSES == ("down", "flat", "up") and (p[:, 1] == 0).all()  # "flat" never seen: probability 0

    def test_score_is_p_up_minus_p_down(self):
        rows, labels = xor_data()
        m = TreeClassifierModel.fit(rows, labels, ["a", "b"])
        p = m.predict_proba(rows)
        assert np.allclose(m.score(rows), p[:, 2] - p[:, 0])

    def test_models_are_deterministic_and_the_id_names_the_fit(self):
        rows, labels = xor_data()
        for cls in (TreeClassifierModel, ForestClassifierModel):
            a, b = cls.fit(rows, labels, ["a", "b"]), cls.fit(rows, labels, ["a", "b"])
            assert a.id == b.id and len(a.id) == 12
            assert np.array_equal(a.predict_proba(rows), b.predict_proba(rows))

    def test_importances_sum_to_one_and_point_at_the_signals_that_matter(self):
        rows, labels = xor_data()
        rows = [{**r, "noise": float(i % 7)} for i, r in enumerate(rows)]
        imp = TreeClassifierModel.fit(rows, labels, ["a", "b", "noise"]).coefficients()
        assert sum(imp.values()) == pytest.approx(1.0) and imp["noise"] < 0.1

    def test_a_single_tree_can_be_printed_as_rules_and_a_forest_cannot(self):
        rows, labels = xor_data()
        assert "a <=" in TreeClassifierModel.fit(rows, labels, ["a", "b"]).describe()
        assert ForestClassifierModel.fit(rows, labels, ["a", "b"]).describe() == ""

    def test_the_regressors_learn_a_step(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=200)
        rows, y = [{"a": float(v)} for v in x], [1.0 if v > 0 else -1.0 for v in x]
        for cls in (TreeRegressorModel, ForestRegressorModel):
            m = cls.fit(rows, y, ["a"])
            assert np.mean(np.sign(m.predict(rows)) == np.sign(y)) > 0.95

    def test_the_hyper_parameters_are_the_registered_constants(self):
        assert TREE_PARAMS == {"max_depth": 3, "min_samples_leaf": 20, "random_state": 0}
        assert FOREST_PARAMS["n_estimators"] == 300 and FOREST_PARAMS["max_depth"] == 3
        assert FOREST_PARAMS["min_samples_leaf"] == 10 and FOREST_PARAMS["max_features"] == "sqrt"

    def test_bad_input_is_refused_like_the_linear_models(self):
        rows, labels = xor_data(10)
        with pytest.raises(ModelError, match="unknown class"):
            TreeClassifierModel.fit(rows, ["sideways"] * 10, ["a", "b"])
        with pytest.raises(ModelError, match="differ in length"):
            TreeRegressorModel.fit(rows, [0.0], ["a", "b"])
        with pytest.raises(ModelError, match="missing signal"):
            TreeClassifierModel.fit([{"a": 1.0}] * 10, labels, ["a", "b"])


class TestIntervals:
    def test_the_99_interval_is_at_least_as_wide_as_the_95(self):
        ci = cluster_mean_ci({f"q{i}": [float(i % 3 == 0), 0.2] for i in range(12)})
        assert ci["ci99"][0] <= ci["ci95"][0] and ci["ci99"][1] >= ci["ci95"][1]

    def test_the_family_verdict_reads_the_99_interval(self):
        ci = {"ci95": [0.01, 0.2], "ci99": [-0.01, 0.2]}
        assert verdict(ci) == "beats the baseline"
        assert verdict(ci, "ci99") == "not distinguishable from the baseline"


def band_world(seed=0, planted=True):
    """"up" when ``last_sue`` is extreme in either direction (a threshold rule), else "flat"; or pure noise."""
    rng = np.random.default_rng(seed)
    rows, table = [], {}
    for t in NAMES:
        for d in DATES:
            a, b = float(rng.normal()), float(rng.normal())
            up = (abs(a) > 0.8) if planted else bool(rng.integers(0, 2))
            ex = float(rng.normal(0, 0.05))
            r = make_row(ticker=t, released=d, label="up" if up else "flat", excess=ex, sue_value=1.0 if up else 0.0)
            rows.append(r)
            table[r.release_accession] = {
                "last_sue": a, "mean_sue_4": float(rng.normal()), "last_reaction": float(rng.normal()) * 0.05,
                "pre_drift_20d": b,
            }  # fmt: skip
    return rows, table


class TestFamilyOnSyntheticData:
    def test_a_planted_threshold_rule_is_found_by_trees_and_beats_the_baseline_and_the_linear_model(self):
        rows, table = band_world()
        rep, recs = _sue(rows, table, 20, TreeClassifierModel, "ci99")
        assert rep["model_minus_last_quarter"]["verdict"] == "beats the baseline"
        lin_rep, lin = _sue(rows, table, 20, SoftmaxModel, "ci99")
        assert rep["on_the_same_rows"]["model"]["accuracy"] > lin_rep["on_the_same_rows"]["model"]["accuracy"] + 0.2
        assert len(recs) == len(lin)

    def test_noise_does_not_beat_anything_at_99(self):
        rows, table = band_world(seed=3, planted=False)
        rep, _ = _sue(rows, table, 20, TreeClassifierModel, "ci99")
        assert rep["model_minus_last_quarter"]["verdict"] != "beats the baseline"

    def test_the_family_report_has_all_six_primary_comparisons_and_the_linear_pairing(self):
        rows = [make_row(ticker="MSFT", released=d) for d in DATES]
        rep = run_tree_family(rows, {}, NOW, min_train=20)
        assert set(rep) == {"design", *FAMILIES}
        assert "99%" in rep["design"]["interval"] and "none" in rep["design"]["tuning"]
        for fam in FAMILIES:
            assert set(rep[fam]["versus_linear"]) == {"sue_accuracy", "return_abs_error", "size_abs_error"}
            assert {"sue", "return", "magnitude"} <= set(rep[fam])

    def test_the_text_names_the_level_and_marks_the_primary_comparisons(self):
        rows = [make_row(ticker="MSFT", released=d) for d in DATES]
        lines = "\n".join(format_tree_family(run_tree_family(rows, {}, NOW, min_train=20)))
        assert "99% interval" in lines and "tree (" in lines and "forest (" in lines


def test_the_signals_the_trees_see_are_exactly_the_linear_models():
    assert len(FEATURES) == 4  # trees were given no extra signals: any difference is the model class, not the inputs
