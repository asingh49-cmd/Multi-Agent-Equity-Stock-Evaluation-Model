"""The street-beat forward log: change detection, the release-day rule, grading, the reading threshold."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from test_consensus import history, world, yrow

from equity_agents.cli import CliError, Deps, main
from equity_agents.consensus import YRow
from equity_agents.forward import append_entries, verify_chain
from equity_agents.streetforward import (
    STREET_LOG,
    estimate_hash,
    fit_model,
    grade_entries,
    latest_fingerprints,
    live_pull,
    load_or_fit_model,
    make_bodies,
    model_from_dict,
    street_report,
)

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)


def fitted(tmp_path=None):
    rows, yahoo = world(names=6, n=14)
    d = fit_model(rows, yahoo, NOW, "f" * 64)
    return model_from_dict(d), d


def upcoming_row(ticker, day=(2027, 2, 4), est=1.20):
    r = yrow(ticker, day, est, None, None)
    return YRow(ticker, r.at, est, None, None)


def live_world(names=("T0", "T1"), n=10, est=1.20):
    """History of ``n`` quarters ending in 2021, plus one upcoming row each."""
    out = {}
    for t in names:
        out[t] = [*history(t, n), upcoming_row(t, est=est)]
    return out


PULL = {"pull_sha256": "a" * 64, "pulled_at": NOW.isoformat(), "path": "x", "failed": {}, "names": 2}


class TestFixedModel:
    def test_the_model_round_trips_and_is_fitted_once(self, tmp_path):
        calls = []

        def fit():
            calls.append(1)
            return fitted()[1]

        m1, info1 = load_or_fit_model(tmp_path, fit, write=True)
        m2, info2 = load_or_fit_model(tmp_path, fit, write=True)
        assert len(calls) == 1 and info1["id"] == info2["id"] and m1.id == m2.id
        x = [{"beat_rate_8": 0.7, "last_surprise_pct": 5.0, "mean_surprise_4": 4.0}]
        assert m1.predict_proba(x)[0] == pytest.approx(m2.predict_proba(x)[0])

    def test_a_dry_run_does_not_save_the_model(self, tmp_path):
        load_or_fit_model(tmp_path, lambda: fitted()[1], write=False)
        assert not (tmp_path / "street_model.json").exists()


class TestLogging:
    def test_logs_a_probability_and_the_baselines_and_hides_the_estimate(self):
        model, info = fitted()
        bodies, tally = make_bodies(NOW, live_world(), model, info, PULL, {}, ["T0", "T1"])
        assert tally["logged"] == 2 and len(bodies) == 2
        b = bodies[0]
        assert 0 < b["p_beat"] < 1 and b["expected_day"] == "2027-02-04"
        assert b["baselines"]["own_rate_recent_8"] is not None and b["baselines"]["known_quarters"] == 10
        assert "1.2" not in str(b) and b["estimate_sha256"] == estimate_hash("T0", datetime(2027, 2, 4).date(), 1.20)
        assert b["model"]["id"] == info["id"]

    def test_the_recent_bar_uses_only_the_last_eight_quarters(self):
        model, info = fitted()
        beats = [False] * 4 + [True] * 8  # 12 quarters: old misses, recent beats
        live = {"T0": [*history("T0", 12, beats=beats), upcoming_row("T0")]}
        b = make_bodies(NOW, live, model, info, PULL, {}, ["T0"])[0][0]["baselines"]
        assert b["own_rate_recent_8"] == pytest.approx((8 + 1) / (8 + 2))
        assert b["own_rate_all"] == pytest.approx((8 + 1) / (12 + 2))

    def test_an_unchanged_name_writes_nothing_on_the_next_run(self, tmp_path):
        model, info = fitted()
        live = live_world()
        bodies, _ = make_bodies(NOW, live, model, info, PULL, {}, ["T0", "T1"])
        written = append_entries(tmp_path, bodies, STREET_LOG)
        again, tally = make_bodies(
            NOW + timedelta(days=1), live, model, info, PULL, latest_fingerprints(written), ["T0", "T1"]
        )
        assert again == [] and tally["unchanged"] == 2

    def test_a_changed_estimate_writes_a_new_entry(self, tmp_path):
        model, info = fitted()
        first = append_entries(
            tmp_path, make_bodies(NOW, live_world(est=1.20), model, info, PULL, {}, ["T0"])[0], STREET_LOG
        )
        new, _ = make_bodies(NOW, live_world(est=1.25), model, info, PULL, latest_fingerprints(first), ["T0"])
        assert len(new) == 1 and new[0]["estimate_sha256"] != first[0]["estimate_sha256"]

    def test_skips_carry_a_reason_and_are_not_repeated(self):
        model, info = fitted()
        live = {
            "A": history("A", 3) + [upcoming_row("A")],
            "B": history("B", 8),
            "C": [],
            "D": [*history("D", 8), YRow("D", upcoming_row("D").at, None, None, None)],
        }
        bodies, tally = make_bodies(NOW, live, model, info, PULL, {}, ["A", "B", "C", "D", "E"])
        reasons = {b["ticker"]: b["skipped"] for b in bodies}
        assert tally["left out: Yahoo returned an empty table"] == 2  # C and E: an empty table is left out, not logged
        assert reasons == {
            "A": "fewer than 4 known quarters",
            "B": "no upcoming earnings row",
            "D": "the upcoming row has no estimate",
        }
        again, _ = make_bodies(
            NOW, live, model, info, PULL, {b["ticker"]: b["fingerprint"] for b in bodies}, ["A", "B", "C", "D", "E"]
        )
        assert again == []

    def test_a_quarter_reported_today_is_not_yet_a_signal(self):
        # the row that was upcoming has just reported: its figure counts as known only after the next New York day
        model, info = fitted()
        reported_today = YRow("T0", datetime(2027, 1, 5, 12, 0, tzinfo=UTC), 1.0, 1.2, 20.0)
        live = {"T0": [*history("T0", 8), reported_today, upcoming_row("T0", (2027, 4, 20))]}
        b = make_bodies(NOW, live, model, info, PULL, {}, ["T0"])[0][0]
        assert b["baselines"]["known_quarters"] == 8

    def test_the_log_is_a_separate_hash_chain(self, tmp_path):
        model, info = fitted()
        append_entries(tmp_path, make_bodies(NOW, live_world(), model, info, PULL, {}, ["T0"])[0], STREET_LOG)
        from equity_agents.forward import read_lines

        entries = read_lines(tmp_path / STREET_LOG)
        assert verify_chain(entries) == [] and not (tmp_path / "log.jsonl").exists()


def entry(ticker="T0", logged=NOW, expected=(2027, 2, 4), est=1.20, p=0.8, recent=0.7, h="h1"):
    from datetime import date

    return {
        "kind": "street_beat", "ticker": ticker, "logged_at": logged.isoformat(), "hash": h,
        "expected_day": date(*expected).isoformat(), "p_beat": p,
        "baselines": {"own_rate_recent_8": recent, "own_rate_all": 0.65, "pooled_rate": 0.79},
        "estimate_sha256": estimate_hash(ticker, date(*expected), est),
    }  # fmt: skip


class TestGrading:
    def test_grades_a_beat_and_records_that_the_estimate_matched(self):
        live = {"T0": [yrow("T0", (2027, 2, 4), 1.20, 1.31, 9.0)]}
        g = grade_entries([entry()], live, set(), NOW + timedelta(days=40))[0]
        assert g["status"] == "graded" and g["truth"] is True and g["estimate_unchanged"] is True
        assert g["release_day"] == "2027-02-04"

    def test_a_changed_estimate_is_recorded_not_hidden(self):
        live = {"T0": [yrow("T0", (2027, 2, 4), 1.18, 1.31, 9.0)]}
        g = grade_entries([entry()], live, set(), NOW + timedelta(days=40))[0]
        assert g["estimate_unchanged"] is False

    def test_a_miss_and_an_exact_match_are_not_beats(self):
        for rep, truth in ((1.10, False), (1.20, False)):
            live = {"T0": [yrow("T0", (2027, 2, 4), 1.20, rep, 0.0)]}
            assert grade_entries([entry()], live, set(), NOW + timedelta(days=40))[0]["truth"] is truth

    def test_an_entry_logged_on_the_release_day_does_not_count(self):
        late = datetime(2027, 2, 4, 14, 0, tzinfo=UTC)  # 9:00 in New York on the release day
        live = {"T0": [yrow("T0", (2027, 2, 4), 1.20, 1.31, 9.0, hours=16)]}
        g = grade_entries([entry(logged=late)], live, set(), NOW + timedelta(days=40))[0]
        assert g["status"] == "excluded" and "release day" in g["reason"]

    def test_the_release_a_day_later_than_expected_still_matches(self):
        live = {"T0": [yrow("T0", (2027, 2, 5), 1.20, 1.31, 9.0)]}
        assert grade_entries([entry()], live, set(), NOW + timedelta(days=40))[0]["status"] == "graded"

    def test_waits_until_released_then_gives_up_after_sixty_days(self):
        assert grade_entries([entry()], {"T0": history("T0", 4)}, set(), NOW + timedelta(days=30)) == []
        g = grade_entries([entry()], {"T0": history("T0", 4)}, set(), datetime(2027, 4, 20, tzinfo=UTC))
        assert g[0]["status"] == "excluded" and "60 days" in g[0]["reason"]

    def test_an_entry_already_graded_is_left_alone(self):
        live = {"T0": [yrow("T0", (2027, 2, 4), 1.20, 1.31, 9.0)]}
        assert grade_entries([entry()], live, {"h1"}, NOW + timedelta(days=40)) == []

    def test_skipped_entries_are_never_graded(self):
        e = {"ticker": "T0", "skipped": "x", "hash": "h"}
        assert grade_entries([e], {"T0": []}, set(), NOW) == []


def graded(i, p=0.8, recent=0.7, truth=True, day=(2027, 2, 4), logged=NOW):
    from datetime import date

    return {
        "status": "graded",
        "ticker": f"T{i}",
        "release_day": date(*day).isoformat(),
        "logged_at": (logged + timedelta(seconds=i)).isoformat(),
        "truth": truth,
        "p_beat": p,
        "own_rate_recent_8": recent,
        "own_rate_all": 0.6,
        "pooled_rate": 0.79,
        "estimate_unchanged": True,
    }


class TestReport:
    def test_below_the_threshold_it_prints_numbers_and_draws_no_conclusion(self):
        rep = street_report([], [graded(i) for i in range(20)])
        assert rep["releases_graded"] == 20 and "no conclusion" in rep["reading"]
        assert "model_vs_recent_own_rate" not in rep and rep["estimate_unchanged_share"] == 1.0

    def test_only_the_last_entry_before_a_release_counts(self):
        a, b = graded(0, p=0.1), graded(0, p=0.9)
        b["logged_at"] = (NOW + timedelta(days=3)).isoformat()
        rep = street_report([], [a, b])
        assert rep["releases_graded"] == 1 and rep["mean_log_loss"]["model"] == pytest.approx(
            -__import__("math").log(0.9)
        )

    def test_a_reading_needs_five_hundred_releases_and_two_quarters(self):
        many = [graded(i, day=(2027, 2, 4 + i % 20)) for i in range(520)]
        assert "no conclusion" in street_report([], many)["reading"]  # one quarter only
        two = [graded(i, day=(2027, 2, 4) if i % 2 else (2027, 5, 6)) for i in range(520)]
        assert "no conclusion" not in street_report([], two)["reading"]

    def test_a_model_no_better_than_the_bar_does_not_support_the_backtest(self):
        rows = [
            graded(
                i, p=0.7, recent=0.7, truth=i % 5 != 0, day=(2027, 2, 1 + i % 25) if i % 2 else (2027, 5, 1 + i % 25)
            )
            for i in range(600)
        ]
        rep = street_report([], rows)
        assert rep["reading"].startswith("does not support")


class TestLivePullAndCli:
    def test_the_pull_keeps_future_rows_and_records_failures(self, tmp_path):
        def fetch(t):
            if t == "BAD":
                raise RuntimeError("x")
            return [{"at": "2027-02-04T21:00:00+00:00", "estimate": 1.2, "reported": None, "surprise_pct": None}]

        live, meta = live_pull(tmp_path, ["a", "BAD"], fetch, NOW, sleep=lambda s: None)
        assert (
            live["A"][0].reported is None and list(meta["failed"]) == ["BAD"] and meta["pulled_at"] == NOW.isoformat()
        )
        assert (tmp_path / "live").is_dir()

    def test_a_broken_chain_stops_the_command_before_anything_is_fetched(self, tmp_path):
        d = tmp_path / "forward_log"
        d.mkdir()
        (d / STREET_LOG).write_text('{"seq":0,"prev_hash":"bad","hash":"bad","ticker":"A"}\n')
        calls = []
        deps = Deps(yahoo=lambda t: calls.append(t) or [], now=lambda: NOW)
        with pytest.raises(CliError):
            import argparse

            from equity_agents.cli import cmd_streetforward

            cmd_streetforward(
                argparse.Namespace(action="log", dry_run=True, data_dir=str(tmp_path)), deps, io.StringIO()
            )
        assert calls == []

    def test_report_works_on_an_empty_log(self, tmp_path):
        out = io.StringIO()
        assert main(["streetforward", "report", "--data-dir", str(tmp_path)], deps=Deps(), out=out) == 0
        assert "0 entries" in out.getvalue() and "no conclusion" in out.getvalue()


def as_dicts(rows):
    return [
        {"at": y.at.isoformat(), "estimate": y.estimate, "reported": y.reported, "surprise_pct": y.surprise_pct}
        for y in rows
    ]


class TestCommandEndToEnd:
    """The command as a CI runner sees it: committed universe and model files only, no local dataset."""

    def setup_root(self, tmp_path):
        import json

        (tmp_path / "universe").mkdir()
        order = {"order": [{"ticker": "T0"}, {"ticker": "T1"}]}
        (tmp_path / "universe" / "sample_order.json").write_text(json.dumps(order))
        (tmp_path / "universe" / "studied_names.json").write_text(json.dumps({"tickers": ["T2"]}))
        (tmp_path / "forward_log").mkdir()
        (tmp_path / "forward_log" / "street_model.json").write_text(json.dumps(fitted()[1]))
        return tmp_path

    def run(self, root, action, fetch, now=NOW, *flags):
        out = io.StringIO()
        code = main(
            ["streetforward", action, "--data-dir", str(root), *flags], deps=Deps(yahoo=fetch, now=lambda: now), out=out
        )
        return code, out.getvalue()

    def good_fetch(self):
        live = live_world(("T0", "T1", "T2"))
        return lambda t: as_dicts(live[t])

    def test_a_dry_run_writes_nothing_and_a_real_run_writes_each_name_once(self, tmp_path):
        from equity_agents.forward import read_lines

        root = self.setup_root(tmp_path)
        code, text = self.run(root, "log", self.good_fetch(), NOW, "--dry-run")
        assert code == 0 and "dry run: nothing was written" in text and "logged 3" in text
        assert not (root / "forward_log" / STREET_LOG).exists()
        code, text = self.run(root, "log", self.good_fetch())
        assert code == 0 and "appended 3 entries" in text
        entries = read_lines(root / "forward_log" / STREET_LOG)
        assert sorted(e["ticker"] for e in entries) == ["T0", "T1", "T2"] and verify_chain(entries) == []
        code, text = self.run(root, "log", self.good_fetch(), NOW + timedelta(days=7))
        assert code == 0 and "unchanged 3" in text and "appended 0 entries" in text

    def test_a_blocked_pull_writes_nothing_and_fails_loudly(self, tmp_path):
        root = self.setup_root(tmp_path)
        for action in ("log", "grade"):
            code, _ = self.run(root, action, lambda t: [])
            assert code != 0
        assert not (root / "forward_log" / STREET_LOG).exists()
        assert not (root / "forward_log" / "street_grades.jsonl").exists()

    def test_grading_after_the_releases_writes_grades_and_the_report_shows_them(self, tmp_path):
        from equity_agents.forward import read_lines

        root = self.setup_root(tmp_path)
        self.run(root, "log", self.good_fetch())
        released = {t: [*history(t, 10), yrow(t, (2027, 2, 4), 1.20, 1.31, 9.0)] for t in ("T0", "T1", "T2")}
        later = datetime(2027, 2, 20, tzinfo=UTC)
        code, text = self.run(root, "grade", lambda t: as_dicts(released[t]), later)
        assert code == 0 and "graded or excluded 3 entries" in text
        grades = read_lines(root / "forward_log" / "street_grades.jsonl")
        assert len(grades) == 3 and all(g["status"] == "graded" and g["estimate_unchanged"] for g in grades)
        code, text = self.run(root, "grade", lambda t: as_dicts(released[t]), later)
        assert "graded or excluded 0 entries" in text  # a second grading pass finds nothing new


def test_names_whose_pull_failed_are_left_out_not_logged_as_skips():
    model, info = fitted()
    pull = {**PULL, "failed": {"T1": "RuntimeError"}}
    bodies, tally = make_bodies(NOW, live_world(("T0",)), model, info, pull, {}, ["T0", "T1"])
    assert [b["ticker"] for b in bodies] == ["T0"] and tally["left out: the pull failed for this name"] == 1


def test_the_committed_studied_names_match_the_nine_in_the_dataset_when_it_is_present():
    import json
    from pathlib import Path

    committed = json.loads(Path("data/universe/studied_names.json").read_text())["tickers"]
    assert len(committed) == 9 and committed == sorted(committed)
    ds = Path("data/datasets/earnings_events.json")
    if ds.is_file():
        assert committed == sorted({r["ticker"] for r in json.loads(ds.read_text())["rows"]})


def test_the_run_says_why_a_name_changed(tmp_path):
    from equity_agents.streetforward import latest_entries

    model, info = fitted()
    first = append_entries(
        tmp_path, make_bodies(NOW, live_world(est=1.20), model, info, PULL, {}, ["T0"])[0], STREET_LOG
    )
    _, tally = make_bodies(
        NOW, live_world(est=1.25), model, info, PULL, latest_fingerprints(first), ["T0"], latest_entries(first)
    )
    assert tally["changed: estimate"] == 1 and "changed: expected date" not in tally and tally["logged"] == 1
