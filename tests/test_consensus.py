"""Street surprise (docs/eval_log.md, 2026-12-26): matching, the timing of every signal, the canary, fetch-once."""

from __future__ import annotations

import io
import random
from datetime import UTC, datetime

import pytest
from test_splits_baselines import make_row, ny

from equity_agents.cli import Deps, main
from equity_agents.consensus import (
    PRIMARY_SIGNALS,
    SECONDARY_SIGNALS,
    ConsensusError,
    YRow,
    audit,
    canary_guard,
    canary_passed,
    canary_teeth,
    fetch_and_save,
    format_audit,
    load_yahoo,
    match_rows,
    signal_table,
    street_folds,
    street_signals,
)
from equity_agents.prices import NY

FETCHED = datetime(2026, 12, 27, tzinfo=UTC)


def yrow(ticker, released, est=1.00, rep=1.10, sur=10.0, hours=16):
    """A Yahoo row on the release date (New York), with the figures given."""
    at = ny(*released, hours, 0).astimezone(UTC)
    return YRow(ticker, at, est, rep, sur)


def history(ticker, n=12, start=(2019, 1, 30), beats=None):
    """``n`` quarterly Yahoo rows, a beat unless ``beats`` says otherwise."""
    out = []
    y, m, d = start
    for i in range(n):
        beat = True if beats is None else beats[i]
        out.append(yrow(ticker, (y, m, d), 1.00, 1.10 if beat else 0.90, 10.0 if beat else -10.0))
        m += 3
        if m > 12:
            m, y = m - 12, y + 1
    return out


def rows_for(ticker, n=12, start=(2019, 1, 30)):
    out = []
    y, m, d = start
    for _ in range(n):
        out.append(make_row(ticker=ticker, released=(y, m, d), flags=()))
        m += 3
        if m > 12:
            m, y = m - 12, y + 1
    return out


def world(names=6, n=12, rng_seed=3):
    rng = random.Random(rng_seed)
    rows, yahoo = [], {}
    for i in range(names):
        t = f"T{i}"
        beats = [rng.random() < 0.7 for _ in range(n)]
        yahoo[t] = history(t, n, beats=beats)
        rows += rows_for(t, n)
    return rows, yahoo


class TestYRow:
    def test_beat_needs_one_cent_after_rounding(self):
        assert yrow("A", (2020, 1, 30), 1.00, 1.01).beat
        assert not yrow("A", (2020, 1, 30), 1.00, 1.00).beat
        assert not yrow("A", (2020, 1, 30), 1.00, 0.99).beat

    def test_a_float_gap_that_is_one_cent_counts(self):
        assert yrow("A", (2020, 1, 30), 1.14, 1.15).beat

    def test_tiny_restated_figures_are_below_the_floor(self):
        assert not yrow("A", (2020, 1, 30), 0.02, 0.03).usable
        assert yrow("A", (2020, 1, 30), 0.02, 0.12).usable  # the larger of the two is at the floor

    def test_a_row_is_known_only_after_the_next_new_york_day(self):
        y = yrow("A", (2020, 1, 30))
        assert y.known_at == datetime(2020, 2, 1, tzinfo=NY).astimezone(UTC)


class TestMatching:
    def test_matches_the_nearest_row_within_four_days(self):
        r = make_row(ticker="A", released=(2020, 1, 30))
        near = yrow("A", (2020, 2, 2))
        far = yrow("A", (2020, 5, 1))
        got, why = match_rows([r], {"A": [near, far]})
        assert [s.y for s in got] == [near] and why == {}

    def test_five_days_away_is_no_match(self):
        r = make_row(ticker="A", released=(2020, 1, 30))
        got, why = match_rows([r], {"A": [yrow("A", (2020, 2, 4))]})
        assert got == [] and why == {"no Yahoo row within 4 days": 1}

    def test_two_equally_near_rows_exclude_the_row(self):
        r = make_row(ticker="A", released=(2020, 1, 30))
        got, why = match_rows([r], {"A": [yrow("A", (2020, 1, 28)), yrow("A", (2020, 2, 1))]})
        assert got == [] and why == {"two Yahoo rows equally near": 1}

    def test_each_exclusion_reason_is_counted(self):
        rows = [
            make_row(ticker="A", released=(2020, 1, 30), flags=("multiple_releases",)),
            make_row(ticker="B", released=(2020, 1, 30)),
            make_row(ticker="C", released=(2020, 1, 30)),
            make_row(ticker="D", released=(2020, 1, 30)),
        ]
        yahoo = {
            "A": [yrow("A", (2020, 1, 30))],
            "C": [YRow("C", yrow("C", (2020, 1, 30)).at, None, 1.0, None)],
            "D": [yrow("D", (2020, 1, 30), 0.02, 0.03)],
        }
        got, why = match_rows(rows, yahoo)
        assert got == []
        assert why == {
            "several earnings releases in the quarter": 1,
            "no Yahoo rows for the name": 1,
            "Yahoo row has no estimate or no reported figure": 1,
            "both figures under $0.10": 1,
        }

    def test_one_yahoo_row_claimed_twice_excludes_both(self):
        a = make_row(ticker="A", released=(2020, 1, 30))
        b = make_row(ticker="A", released=(2020, 2, 1), release_accession="A-second")
        got, why = match_rows([a, b], {"A": [yrow("A", (2020, 1, 31))]})
        assert got == [] and why == {"one Yahoo row claimed by two dataset rows": 2}


class TestSignalTiming:
    def test_a_rows_own_quarter_is_never_one_of_its_signals(self):
        rows, yahoo = world(names=1, n=10)
        srows, _ = match_rows(rows, yahoo)
        target = srows[6]
        feats = street_signals(target, yahoo["T0"], retrieved_at=FETCHED)
        assert feats and all(f.available_at <= target.row.prediction_time for f in feats)
        used = {f.source_id for f in feats}
        assert f"yahoo:T0:{target.y.day.isoformat()}" not in used

    def test_changing_the_rows_own_figures_changes_no_primary_signal(self):
        rows, yahoo = world(names=1, n=10)
        srows, _ = match_rows(rows, yahoo)
        t = 6
        base = {f.name: f.value for f in street_signals(srows[t], yahoo["T0"], retrieved_at=FETCHED)}
        altered = list(yahoo["T0"])
        i = altered.index(srows[t].y)
        altered[i] = YRow("T0", srows[t].y.at, 1.0, 9.99, 899.0)  # an absurd surprise in the row's own quarter
        again = {f.name: f.value for f in street_signals(srows[t], altered, retrieved_at=FETCHED)}
        assert base == again

    def test_a_row_with_fewer_than_four_known_quarters_has_no_signals(self):
        rows, yahoo = world(names=1, n=10)
        srows, _ = match_rows(rows, yahoo)
        assert street_signals(srows[3], yahoo["T0"], retrieved_at=FETCHED) == []
        assert street_signals(srows[4], yahoo["T0"], retrieved_at=FETCHED) != []

    def test_signal_values_by_hand(self):
        beats = [True, False, True, True, False, True, True, True, False, True]
        rows = rows_for("A", 10)
        yahoo = {"A": history("A", 10, beats=beats)}
        srows, _ = match_rows(rows, yahoo)
        f = {x.name: x.value for x in street_signals(srows[9], yahoo["A"], retrieved_at=FETCHED)}
        last8 = beats[1:9]
        assert f["beat_rate_8"] == pytest.approx(sum(last8) / 8)
        assert f["last_surprise_pct"] == -10.0  # quarter 8 was a miss
        assert f["mean_surprise_4"] == pytest.approx((10.0 + 10.0 + 10.0 - 10.0) / 4)  # quarters 5..8

    def test_surprises_are_clipped(self):
        rows = rows_for("A", 6)
        yahoo = {"A": [YRow("A", y.at, y.estimate, y.reported, 400.0) for y in history("A", 6)]}
        srows, _ = match_rows(rows, yahoo)
        f = {x.name: x.value for x in street_signals(srows[5], yahoo["A"], retrieved_at=FETCHED)}
        assert f["last_surprise_pct"] == 50.0 and f["mean_surprise_4"] == 50.0

    def test_est_growth_uses_the_year_ago_reported_figure_and_is_floored_and_clipped(self):
        rows = rows_for("A", 8)
        yahoo = {"A": history("A", 8)}  # every quarter: estimate 1.00, reported 1.10
        srows, _ = match_rows(rows, yahoo)
        sec = {x.name: x.value for x in street_signals(srows[6], yahoo["A"], retrieved_at=FETCHED, with_estimate=True)}
        assert sec["est_growth"] == pytest.approx((1.00 - 1.10) / 1.10)
        assert "est_growth" not in {x.name for x in street_signals(srows[6], yahoo["A"], retrieved_at=FETCHED)}
        near_zero = [
            YRow("A", y.at, y.estimate, 0.0 if i == 2 else y.reported, y.surprise_pct) for i, y in enumerate(yahoo["A"])
        ]
        got = street_signals(srows[6], near_zero, retrieved_at=FETCHED, with_estimate=True)
        assert {x.name: x.value for x in got}["est_growth"] == 1.0  # (1.00 - 0) / 0.10 = 10, clipped to 1

    def test_the_table_passes_the_guard_with_no_rejects(self):
        rows, yahoo = world()
        srows, _ = match_rows(rows, yahoo)
        table, rep = signal_table(srows, yahoo, FETCHED, PRIMARY_SIGNALS)
        assert rep["guard_rejects"] == 0 and rep["complete"] == len(table) > 0
        _, rep2 = signal_table(srows, yahoo, FETCHED, SECONDARY_SIGNALS)
        assert rep2["guard_rejects"] == 0


class TestFoldsAndCanary:
    def test_training_rows_have_their_label_known_before_the_quarter(self):
        rows, yahoo = world()
        srows, _ = match_rows(rows, yahoo)
        from equity_agents.splits import quarter_start

        folds = street_folds(srows, min_train=5)
        assert folds
        for f in folds:
            start = quarter_start(f.test_quarter)
            assert all(s.row.release_published_at < start and s.y.known_at <= start for s in f.train)

    def test_a_label_that_becomes_known_inside_the_test_quarter_is_not_trained_on(self):
        # Released 31 March, its figure counts as public from 2 April: after Q2 began, so Q2 cannot train on it.
        late = make_row(ticker="A", released=(2020, 3, 31), flags=())
        test = make_row(ticker="A", released=(2020, 4, 20), flags=())
        srows, _ = match_rows([late, test], {"A": [yrow("A", (2020, 3, 31)), yrow("A", (2020, 4, 20))]})
        assert street_folds(srows, min_train=1) == []
        # Released 25 March, known 27 March: in Q2's training set.
        early = make_row(ticker="A", released=(2020, 3, 25), flags=())
        srows, _ = match_rows([early, test], {"A": [yrow("A", (2020, 3, 25)), yrow("A", (2020, 4, 20))]})
        folds = street_folds(srows, min_train=1)
        assert [f.test_quarter for f in folds] == ["2020Q2"] and len(folds[0].train) == 1

    def test_the_canary_guard_rejects_every_planted_leak_and_the_teeth_are_real(self):
        rows, yahoo = world(names=8, n=16)
        srows, _ = match_rows(rows, yahoo)
        g, t = canary_guard(srows), canary_teeth(srows, min_train=10)
        assert g == {"rows": len(srows), "accepted_by_guard": 0}
        assert t["scored"] > 20 and t["accuracy"] >= 0.95 and canary_passed(g, t)

    def test_the_canary_fails_if_the_guard_accepts_a_leak(self, monkeypatch):
        import equity_agents.consensus as c

        rows, yahoo = world(names=4, n=10)
        srows, _ = match_rows(rows, yahoo)
        monkeypatch.setattr(c, "features_for", lambda row, feats: (list(feats), []))
        g = canary_guard(srows)
        assert g["accepted_by_guard"] == len(srows) and not canary_passed(g, {"accuracy": 1.0})


class TestFetchOnce:
    def fake(self, calls):
        def fetch(t):
            calls.append(t)
            if t == "BAD":
                raise RuntimeError("boom")
            if t == "NONE":
                return []
            return [{"at": "2020-01-30T21:00:00+00:00", "estimate": 1.0, "reported": 1.1, "surprise_pct": 10.0}]

        return fetch

    def test_saves_a_hashed_file_records_failures_and_refuses_a_second_pull(self, tmp_path):
        calls = []
        m = fetch_and_save(tmp_path, ["a", "BAD", "NONE"], self.fake(calls), now=FETCHED, sleep=lambda s: None)
        assert m["names_with_rows"] == 1 and m["names_empty"] == ["NONE"] and list(m["names_failed"]) == ["BAD"]
        assert calls.count("BAD") == 3  # retried inside the one run
        yahoo, manifest = load_yahoo(tmp_path)
        assert manifest["sha256"] == m["sha256"] and yahoo["A"][0].beat
        with pytest.raises(ConsensusError, match="already exists"):
            fetch_and_save(tmp_path, ["A"], self.fake([]), now=FETCHED)

    def test_a_file_changed_after_the_pull_is_refused(self, tmp_path):
        fetch_and_save(tmp_path, ["A"], self.fake([]), now=FETCHED, sleep=lambda s: None)
        p = tmp_path / "yahoo_earnings.json"
        p.write_text(p.read_text().replace("1.1", "1.2"))
        with pytest.raises(ConsensusError, match="does not match the hash"):
            load_yahoo(tmp_path)


class TestAudit:
    def test_the_audit_counts_and_prints(self):
        rows, yahoo = world()
        a = audit(rows, yahoo, FETCHED)
        assert a["matched"] == len(rows) and a["canary_passed"] and a["scorable_rows"] > 0
        text = "\n".join(format_audit("x", a))
        assert "canary: PASSED" in text and "must be 0" in text


class TestCli:
    def test_without_the_frozen_dataset_the_command_refuses_and_fetches_nothing(self, tmp_path):
        calls = []
        deps = Deps(yahoo=lambda t: calls.append(t) or [], now=lambda: FETCHED)
        code = main(["consensus", "fetch", "--data-dir", str(tmp_path)], deps=deps, out=io.StringIO())
        assert code != 0 and calls == [] and not (tmp_path / "consensus").exists()


class TestLogisticModel:
    def test_learns_a_clear_rule_and_returns_probabilities(self):
        from equity_agents.model import LogisticModel

        rng = random.Random(0)
        xs = [{"a": rng.uniform(-1, 1)} for _ in range(300)]
        ys = [x["a"] + rng.gauss(0, 0.3) > 0 for x in xs]
        m = LogisticModel.fit(xs, ys, ("a",))
        p = m.predict_proba([{"a": -0.9}, {"a": 0.0}, {"a": 0.9}])
        assert m.converged and p[0] < 0.2 < 0.8 < p[2] and 0.3 < p[1] < 0.7
        assert m.coefficients()["a"] > 0

    def test_a_constant_signal_falls_back_to_the_base_rate(self):
        from equity_agents.model import LogisticModel

        xs = [{"a": 1.0}] * 100
        ys = [i < 80 for i in range(100)]
        m = LogisticModel.fit(xs, ys, ("a",))
        assert m.predict_proba([{"a": 1.0}])[0] == pytest.approx(0.8, abs=0.02)


class TestValidity:
    def build(self, slope, names=8, quarters=12, seed=5):
        """Rows whose return is ``slope`` times the surprise plus noise, so the check has a known answer."""
        from equity_agents.consensus import validity

        rng = random.Random(seed)
        rows, yahoo = [], {}
        for i in range(names):
            t = f"T{i}"
            ys, y, m = [], 2019, 1
            for _ in range(quarters):
                sur = rng.uniform(-20, 30)
                ys.append(yrow(t, (y, m, 28), 1.00, 1.0 + sur / 100, sur))
                rows.append(
                    make_row(ticker=t, released=(y, m, 28), excess=slope * sur + rng.gauss(0, 0.5), flags=())
                )
                m += 3
                if m > 12:
                    m, y = m - 12, y + 1
            yahoo[t] = ys
        srows, _ = match_rows(rows, yahoo)
        return validity(srows)

    def test_passes_when_returns_follow_surprise(self):
        v = self.build(slope=0.05)
        assert v["passed"] and v["street_surprise"]["value"] > 0.3

    def test_does_not_pass_when_returns_ignore_surprise(self):
        v = self.build(slope=0.0)
        assert not v["passed"]

    def test_a_quarter_with_too_few_names_gives_no_correlation(self):
        from equity_agents.consensus import validity

        rows = [make_row(ticker=f"T{i}", released=(2020, 1, 28), excess=0.01 * i, flags=()) for i in range(3)]
        yahoo = {f"T{i}": [yrow(f"T{i}", (2020, 1, 28), 1.0, 1.1, float(i))] for i in range(3)}
        v = validity(match_rows(rows, yahoo)[0])
        assert v["street_surprise"]["quarters_with_a_cross_section"] == 0 and not v["passed"]

    def test_the_frozen_hash_is_enforced(self):
        from equity_agents.consensus import require_frozen

        with pytest.raises(ConsensusError, match="not the frozen pull"):
            require_frozen({"sha256": "0" * 64})


class TestStreetBeat:
    def alternating_world(self, names=12, n=24):
        """Every company beats and misses in turn, so earlier quarters predict the next one."""
        rows, yahoo = [], {}
        for i in range(names):
            beats = [(k + i) % 2 == 0 for k in range(n)]
            yahoo[f"T{i}"] = history(f"T{i}", n, beats=beats)
            rows += rows_for(f"T{i}", n)
        return rows, yahoo

    def test_the_own_rate_baseline_is_smoothed_and_ignores_the_rows_own_quarter(self):
        from equity_agents.streetbeat import own_rate

        rows = rows_for("A", 8)
        yahoo = {"A": history("A", 8, beats=[True, True, True, True, False, True, True, True])}
        srows, _ = match_rows(rows, yahoo)
        assert own_rate(srows[3], yahoo["A"]) is None  # only 3 earlier quarters
        assert own_rate(srows[4], yahoo["A"]) == pytest.approx(5 / 6)  # 4 beats of 4: (4 + 1) / (4 + 2)
        flipped = list(yahoo["A"])
        flipped[4] = YRow("A", flipped[4].at, 1.0, 0.5, -50.0)  # the row's own quarter changes
        assert own_rate(srows[4], flipped) == pytest.approx(5 / 6)

    def test_log_loss_is_clipped_so_one_miss_cannot_be_infinite(self):
        import math

        from equity_agents.streetbeat import log_loss

        assert log_loss(1.0, False) == pytest.approx(-math.log(0.001))
        assert log_loss(0.8, True) == pytest.approx(-math.log(0.8))

    def test_the_pooled_rate_uses_only_quarters_known_by_the_date(self):
        from equity_agents.streetbeat import pooled_rate

        yahoo = {"A": history("A", 4, beats=[True, False, False, False])}
        early = datetime(2019, 2, 5, tzinfo=UTC)
        assert pooled_rate(yahoo, early) == 1.0  # only the first quarter (30 Jan) is known
        assert pooled_rate(yahoo, datetime(2018, 1, 1, tzinfo=UTC)) is None

    def test_it_finds_a_real_pattern_and_calls_it_material(self):
        from equity_agents.streetbeat import run_beat

        rows, yahoo = self.alternating_world()
        srows, _ = match_rows(rows, yahoo)
        rep = run_beat(srows, yahoo, FETCHED)
        assert rep["guard_rejects"] == 0
        lin = next(m for m in rep["models"] if m["model"] == "logistic" and m["set"] == "primary signals")
        assert lin["model_vs_own_rate"]["verdict"] == "beats the baseline" and lin["material"]
        assert lin["mean_log_loss"]["model"] < lin["mean_log_loss"]["own_rate"]

    def test_it_does_not_invent_a_pattern_in_noise(self):
        from equity_agents.streetbeat import run_beat

        rows, yahoo = world(names=12, n=24, rng_seed=11)  # independent beats, each name a 70% coin
        srows, _ = match_rows(rows, yahoo)
        rep = run_beat(srows, yahoo, FETCHED)
        for m in rep["models"]:
            assert not m["material"], m
            assert m["model_vs_own_rate"]["verdict"] != "beats the baseline"

    def test_the_report_names_every_comparison_and_the_levels(self):
        from equity_agents.streetbeat import format_beat, run_beat

        rows, yahoo = self.alternating_world(names=8, n=20)
        srows, _ = match_rows(rows, yahoo)
        rep = run_beat(srows, yahoo, FETCHED)
        assert [(m["model"], m["level"]) for m in rep["models"]] == [
            ("logistic", "ci95"),
            ("forest", "ci99"),
            ("logistic", "ci95"),
        ]
        text = "\n".join(format_beat("x", rep))
        assert "guard rejects 0 (must be 0)" in text and "own rate (B1)" in text
