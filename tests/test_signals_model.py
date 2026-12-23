"""The four signals (point in time, no leakage) and the two transparent models (correct, deterministic, readable)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from test_dataset import NOW, ny, weekday_bars
from test_splits_baselines import make_row as _make_row

from equity_agents.features import Feature
from equity_agents.model import CLASSES, L2, ModelError, RidgeModel, SoftmaxModel
from equity_agents.prices import NY, PricePull
from equity_agents.signals import FEATURES, REACTION_CLIP, SUE_CLIP, build_signals, complete, values
from equity_agents.splits import features_for


def make_row(**kw):
    return _make_row(**{"ticker": "MSFT", **kw})


AS_OF = ny(2021, 2, 1, 9, 0)
BUILT = datetime(2026, 12, 23, tzinfo=UTC)  # a backtest builds its rows long after the fact


def history() -> list:
    """Four old quarters for one company, all fully known before AS_OF."""
    return [
        make_row(released=d, label="up", excess=x, sue_value=v)
        for d, x, v in zip(
            [(2020, 1, 30), (2020, 4, 30), (2020, 7, 30), (2020, 10, 29)],
            [0.02, -0.03, 0.04, 0.30],  # the last reaction is beyond the clip
            [0.4, 1.0, -0.2, 9.0],  # the last SUE is beyond the clip
            strict=True,
        )
    ]


def pair(days_stock=0.01, days_etf=0.0, retrieved=NOW, start=date(2020, 11, 1), end=date(2021, 3, 31)):
    stock = PricePull("MSFT", retrieved, weekday_bars(start, end, days_stock), ())
    etf = PricePull("XLK", retrieved, weekday_bars(start, end, days_etf, flat=days_etf == 0.0), ())
    return stock, etf


class TestSignals:
    def test_sue_signals_use_the_latest_known_rows_and_are_clipped(self):
        feats = {f.name: f for f in build_signals("MSFT", history(), None, None, AS_OF, rows_retrieved_at=BUILT)}
        assert feats["last_sue"].value == SUE_CLIP  # 9.0 clipped to 3
        assert feats["mean_sue_4"].value == pytest.approx((0.4 + 1.0 - 0.2 + SUE_CLIP) / 4)
        assert feats["last_reaction"].value == REACTION_CLIP  # 0.30 clipped to 0.25
        assert "pre_drift_20d" not in feats  # no prices given: absent, never imputed

    def test_a_row_whose_release_is_after_as_of_is_never_used_even_if_its_10q_came_first(self):
        early_10q = make_row(
            released=(2021, 2, 10), sue_value=2.5, eps_filed=date(2021, 1, 20), end_day=date(2021, 1, 25)
        )
        feats = build_signals("MSFT", [*history(), early_10q], None, None, AS_OF, rows_retrieved_at=BUILT)
        assert {f.name: f.value for f in feats}["last_sue"] == SUE_CLIP  # still the old row, not 2.5

    def test_a_label_not_yet_known_is_not_used(self):
        pending = make_row(released=(2021, 1, 28), sue_value=1.5, eps_filed=date(2021, 2, 20), end_day=date(2021, 2, 4))
        feats = build_signals("MSFT", [*history(), pending], None, None, AS_OF, rows_retrieved_at=BUILT)
        assert {f.name: f.value for f in feats}["last_sue"] == SUE_CLIP

    def test_unusable_and_other_company_rows_are_ignored(self):
        junk = [
            make_row(released=(2020, 12, 1), sue_value=-3.0, sue_usable=False, return_usable=False, n_releases=2),
            make_row(ticker="OTHER", released=(2020, 12, 2), sue_value=-3.0),
        ]
        feats = build_signals("MSFT", [*history(), *junk], None, None, AS_OF, rows_retrieved_at=BUILT)
        assert {f.name: f.value for f in feats}["last_sue"] == SUE_CLIP

    def test_no_history_gives_no_row_signals(self):
        assert build_signals("MSFT", [], None, None, AS_OF, rows_retrieved_at=BUILT) == []

    def test_drift_is_the_stock_minus_the_etf_over_twenty_trading_days(self):
        stock, etf = pair()
        feats = {f.name: f for f in build_signals("MSFT", [], stock, etf, AS_OF, rows_retrieved_at=BUILT)}
        assert feats["pre_drift_20d"].value == pytest.approx(1.01**20 - 1)

    def test_a_bar_whose_close_has_not_passed_is_not_used(self):
        stock, etf = pair()
        before_close = ny(2021, 2, 2, 15, 0)  # 2021-02-02 is a Tuesday; its 16:00 close is still ahead
        f = {x.name: x for x in build_signals("MSFT", [], stock, etf, before_close, rows_retrieved_at=BUILT)}
        assert f["pre_drift_20d"].available_at == datetime(2021, 2, 1, 16, tzinfo=NY)  # Monday's close, not Tuesday's

    def test_a_stale_pull_does_not_pass_for_current_data(self):
        stock, etf = pair(end=date(2021, 1, 4))
        assert build_signals("MSFT", [], stock, etf, AS_OF, rows_retrieved_at=BUILT) == []

    def test_an_etf_missing_a_day_gives_no_drift(self):
        stock, etf = pair(start=date(2021, 1, 20))  # the ETF starts too late to cover the 20-day window
        stock_full, _ = pair()
        assert build_signals("MSFT", [], stock_full, etf, AS_OF, rows_retrieved_at=BUILT) == []

    def test_reconstructed_is_set_exactly_when_the_data_was_fetched_after_as_of(self):
        stock, etf = pair(retrieved=ny(2021, 1, 30, 12, 0))  # fetched before AS_OF: a live feature
        f = build_signals("MSFT", history(), stock, etf, AS_OF, rows_retrieved_at=ny(2021, 1, 31, 12, 0))
        assert all(not x.reconstructed for x in f)
        g = build_signals("MSFT", history(), *pair(), AS_OF, rows_retrieved_at=BUILT)
        assert all(x.reconstructed for x in g)

    def test_a_naive_as_of_is_refused(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            build_signals("MSFT", [], None, None, datetime(2021, 2, 1), rows_retrieved_at=BUILT)

    def test_values_and_complete(self):
        feats = build_signals("MSFT", history(), *pair(), AS_OF, rows_retrieved_at=BUILT)
        v = values(feats)
        assert complete(v) and set(v) == set(FEATURES)
        assert not complete({k: 1.0 for k in FEATURES[:-1]})


class TestGuardWithReconstructedFeatures:
    def feat(self, available, reconstructed, retrieved=BUILT):
        return Feature("MSFT", "x", 1.0, "s", available, retrieved, False, reconstructed)

    def test_a_reconstructed_feature_is_judged_by_when_it_became_public(self):
        row = make_row(released=(2020, 4, 30))
        ok = self.feat(row.release_published_at - timedelta(days=1), True)
        late = self.feat(row.release_published_at + timedelta(minutes=1), True)
        kept, rejected = features_for(row, [ok, late])
        assert kept == [ok] and "after the release" in rejected[0]["reason"]

    def test_a_live_feature_fetched_after_the_release_is_still_refused(self):
        row = make_row(released=(2020, 4, 30))
        live_but_late = self.feat(row.release_published_at - timedelta(days=1), False, retrieved=BUILT)
        kept, rejected = features_for(row, [live_but_late])
        assert kept == [] and "fetched" in rejected[0]["reason"]


def blobs(n=200, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, 2))
    score = 2.0 * x[:, 0] - 1.0 * x[:, 1]
    labels = ["up" if s > 0.8 else "down" if s < -0.8 else "flat" for s in score]
    return [{"a": float(r[0]), "b": float(r[1])} for r in x], labels, score


class TestSoftmax:
    def test_it_learns_a_known_pattern_and_the_signs_are_readable(self):
        rows, labels, _ = blobs()
        m = SoftmaxModel.fit(rows, labels, ["a", "b"])
        assert m.converged
        pred = m.predict_class(rows)
        assert np.mean([p == t for p, t in zip(pred, labels, strict=True)]) > 0.8
        c = m.coefficients()
        assert c["up"]["a"] > 0 > c["down"]["a"] and c["up"]["b"] < 0 < c["down"]["b"]

    def test_probabilities_sum_to_one_and_the_score_is_up_minus_down(self):
        rows, labels, _ = blobs()
        m = SoftmaxModel.fit(rows, labels, ["a", "b"])
        p = m.predict_proba(rows)
        assert np.allclose(p.sum(axis=1), 1.0)
        assert np.allclose(m.score(rows), p[:, 2] - p[:, 0]) and (np.abs(m.score(rows)) <= 1).all()

    def test_it_is_deterministic_and_the_id_names_the_fit(self):
        rows, labels, _ = blobs()
        a, b = SoftmaxModel.fit(rows, labels, ["a", "b"]), SoftmaxModel.fit(rows, labels, ["a", "b"])
        assert a.id == b.id and len(a.id) == 12
        assert SoftmaxModel.fit(rows[:150], labels[:150], ["a", "b"]).id != a.id

    def test_regularisation_shrinks_the_weights(self):
        rows, labels, _ = blobs(60)
        assert L2 > 0
        w = SoftmaxModel.fit(rows, labels, ["a", "b"]).weights
        assert np.abs(w).max() < 6  # unpenalised separable-ish data would push these towards infinity

    def test_standardisation_uses_the_training_rows_only(self):
        rows, labels, _ = blobs()
        m = SoftmaxModel.fit(rows, labels, ["a", "b"])
        assert m.scaler.mean[0] == pytest.approx(np.mean([r["a"] for r in rows]))

    def test_a_constant_signal_does_not_blow_up(self):
        rows = [{"a": 1.0, "b": float(i % 3)} for i in range(30)]
        labels = [CLASSES[i % 3] for i in range(30)]
        m = SoftmaxModel.fit(rows, labels, ["a", "b"])
        assert np.isfinite(m.weights).all() and m.coefficients()["up"]["a"] == pytest.approx(0.0, abs=1e-9)

    def test_bad_input_is_refused_not_guessed(self):
        rows, labels, _ = blobs(10)
        with pytest.raises(ModelError, match="unknown class"):
            SoftmaxModel.fit(rows, ["sideways"] * 10, ["a", "b"])
        with pytest.raises(ModelError, match="missing signal"):
            SoftmaxModel.fit([{"a": 1.0}] * 10, labels, ["a", "b"])
        with pytest.raises(ModelError, match="at least two"):
            SoftmaxModel.fit(rows[:1], labels[:1], ["a", "b"])
        m = SoftmaxModel.fit(rows, labels, ["a", "b"])
        with pytest.raises(ModelError, match="missing signal"):
            m.predict_proba([{"a": 1.0}])


class TestRidge:
    def test_it_matches_the_closed_form_on_standardised_data(self):
        rows, _, score = blobs(100)
        m = RidgeModel.fit(rows, score, ["a", "b"])
        x = np.array([[r["a"], r["b"]] for r in rows])
        z = (x - x.mean(0)) / x.std(0)
        w = np.linalg.solve(z.T @ z + L2 * np.eye(2), z.T @ (score - score.mean()))
        assert np.allclose(m.weights, w) and m.intercept == pytest.approx(score.mean())
        assert np.allclose(m.predict(rows), z @ w + score.mean())

    def test_it_recovers_the_direction_of_the_relationship(self):
        rows, _, score = blobs(300)
        c = RidgeModel.fit(rows, score, ["a", "b"]).coefficients()
        assert c["a"] > 0 > c["b"]

    def test_bad_input_is_refused(self):
        with pytest.raises(ModelError, match="differ in length"):
            RidgeModel.fit([{"a": 1.0, "b": 1.0}] * 3, [0.0, 1.0], ["a", "b"])
