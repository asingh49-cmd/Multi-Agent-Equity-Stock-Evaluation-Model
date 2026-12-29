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
        slept = self.__dict__.setdefault("slept", [])  # pauses asked for between pull attempts; none are really waited
        code = main(
            ["streetforward", action, "--data-dir", str(root), *flags],
            deps=Deps(yahoo=fetch, now=lambda: now, sleep=slept.append),
            out=out,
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


def revised_world(names=("T0", "T1"), n=10, new_surprise=40.0):
    """The same history, but the most recent past quarter's surprise figure is different: a revision, no new quarter."""
    from dataclasses import replace

    out = {}
    for t in names:
        past = history(t, n)
        past[-1] = replace(past[-1], surprise_pct=new_surprise)
        out[t] = [*past, upcoming_row(t)]
    return out


class TestRevisedHistory:
    def first_entries(self, tmp_path, names=("T0", "T1")):
        model, info = fitted()
        bodies, _ = make_bodies(NOW, live_world(names), model, info, PULL, {}, list(names))
        return append_entries(tmp_path, bodies, STREET_LOG), model, info

    def test_a_moved_past_figure_with_no_new_quarter_is_flagged_and_labelled(self, tmp_path):
        from equity_agents.streetforward import REVISED_KEY, latest_entries

        first, model, info = self.first_entries(tmp_path)
        bodies, tally = make_bodies(
            NOW, revised_world(), model, info, PULL, latest_fingerprints(first), ["T0", "T1"], latest_entries(first)
        )
        assert tally[REVISED_KEY] == 2 and all(b["revised_history"] is True for b in bodies)

    def test_a_new_reported_quarter_is_not_a_revision(self, tmp_path):
        from equity_agents.streetforward import REVISED_KEY, latest_entries

        first, model, info = self.first_entries(tmp_path)
        bodies, tally = make_bodies(
            NOW,
            live_world(n=11),
            model,
            info,
            PULL,
            latest_fingerprints(first),
            ["T0", "T1"],
            latest_entries(first),
        )
        assert REVISED_KEY not in tally and not any("revised_history" in b for b in bodies)

    def test_a_few_revisions_are_allowed_and_many_are_not(self):
        from equity_agents.streetforward import REVISED_KEY, revision_check

        last = {f"N{i}": {"signals": {}} for i in range(50)}
        names = list(last)
        assert revision_check({REVISED_KEY: 1}, last, names) == (1, 50, False)
        assert revision_check({REVISED_KEY: 2}, last, names) == (2, 50, True)
        assert revision_check({}, {**last, "S": {"skipped": "x"}}, [*names, "S"])[1] == 50  # skips are not judged

    def run_twice(self, tmp_path, flags=()):
        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        t.run(root, "log", t.good_fetch())
        bad = revised_world(("T0", "T1", "T2"))
        return t, root, t.run(root, "log", lambda n: as_dicts(bad[n]), NOW + timedelta(days=7), *flags)

    def test_the_command_refuses_to_write_when_too_many_names_are_revised(self, tmp_path, capsys):
        from equity_agents.forward import read_lines

        t, root, (code, _) = self.run_twice(tmp_path)
        assert code != 0 and "3 of 3 names have revised history" in capsys.readouterr().err
        assert len(read_lines(root / "forward_log" / STREET_LOG)) == 3  # nothing was added
        bad = revised_world(("T0", "T1", "T2"))
        code, _ = t.run(root, "log", lambda n: as_dicts(bad[n]), NOW + timedelta(days=8), "--dry-run")
        assert code != 0 and "revised history" in capsys.readouterr().err  # a dry run refuses too, so it fails visibly

    def test_accepting_revisions_writes_and_labels_the_entries(self, tmp_path):
        from equity_agents.forward import read_lines

        _, root, (code, text) = self.run_twice(tmp_path, ("--accept-revisions",))
        assert code == 0 and "appended 3 entries" in text and "[revised history]" in text
        entries = read_lines(root / "forward_log" / STREET_LOG)
        assert len(entries) == 6 and [e.get("revised_history") for e in entries[3:]] == [True] * 3
        assert verify_chain(entries) == []


class TestSameRunCheck:
    def test_the_second_pull_in_a_run_is_compared_with_the_first(self, tmp_path):
        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        _, first = t.run(root, "grade", t.good_fetch(), NOW, "--dry-run")
        assert "same-run check" not in first  # nothing earlier to compare with
        _, same = t.run(root, "log", t.good_fetch(), NOW + timedelta(minutes=4), "--dry-run")
        assert "same-run check: identical to the pull from 4 min earlier (3 names)" in same
        moved = live_world(("T0", "T1", "T2"), est=1.25)
        _, differs = t.run(root, "log", lambda n: as_dicts(moved[n]), NOW + timedelta(minutes=8), "--dry-run")
        assert "WARNING, 3 of 3 names differ" in differs and "T0 (estimate)" in differs

    def test_an_old_pull_is_not_a_same_run_pull(self, tmp_path):
        from equity_agents.streetforward import previous_pull

        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        t.run(root, "grade", t.good_fetch(), NOW, "--dry-run")
        assert previous_pull(root / "consensus", NOW + timedelta(hours=3)) is None
        assert previous_pull(root / "consensus", NOW + timedelta(hours=1)) is not None

    def test_compare_pulls_names_the_field_and_row_set_changes(self, tmp_path):
        import json

        from equity_agents.streetforward import compare_pulls

        rows = as_dicts(history("T0", 3))
        a = {"T0": rows, "T1": rows, "T2": rows}
        b = {"T0": [{**rows[0], "surprise_pct": 99.0}, *rows[1:]], "T1": rows[:2], "T3": rows}
        (tmp_path / "a.json").write_text(json.dumps(a))
        (tmp_path / "b.json").write_text(json.dumps(b))
        cmp = compare_pulls(tmp_path / "a.json", tmp_path / "b.json")
        assert cmp["differ"] == {"T0": ["surprise_pct"], "T1": ["row set"]}
        assert cmp["only_in_one"] == ["T2", "T3"] and cmp["compared"] == 2

    def test_a_pull_is_never_compared_with_itself(self, tmp_path):
        """Real clocks have fractions of a second; the file name drops them, so the file looks slightly earlier."""
        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        _, text = t.run(root, "log", t.good_fetch(), NOW + timedelta(microseconds=400_000), "--dry-run")
        assert "same-run check" not in text


def released_world(names=("T0", "T1", "T2"), revise=False):
    """Each name's history plus its 2027-02-04 release; ``revise`` changes a past quarter's surprise figure."""
    from dataclasses import replace

    out = {}
    for t in names:
        past = history(t, 10)
        if revise:
            past[-1] = replace(past[-1], surprise_pct=40.0)
        out[t] = [*past, yrow(t, (2027, 2, 4), 1.20, 1.31, 9.0)]
    return out


class TestGradingGuard:
    def logged_root(self, tmp_path):
        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        t.run(root, "log", t.good_fetch())
        return t, root

    def test_a_new_release_is_not_a_revision_but_a_changed_past_quarter_is(self, tmp_path):
        from equity_agents.forward import read_lines
        from equity_agents.streetforward import replay_check

        _, root = self.logged_root(tmp_path)
        entries = read_lines(root / "forward_log" / STREET_LOG)
        assert set(replay_check(entries, released_world(), set()).values()) == {True}
        assert set(replay_check(entries, released_world(revise=True), set()).values()) == {False}
        assert replay_check(entries, released_world(), {entries[0]["hash"]}).keys() == {e["hash"] for e in entries[1:]}

    def test_grading_refuses_when_too_many_entries_no_longer_reproduce(self, tmp_path, capsys):
        t, root = self.logged_root(tmp_path)
        bad = released_world(revise=True)
        later = datetime(2027, 2, 20, tzinfo=UTC)
        code, _ = t.run(root, "grade", lambda n: as_dicts(bad[n]), later)
        assert code != 0 and "cannot be reproduced from today's pull" in capsys.readouterr().err
        assert not (root / "forward_log" / "street_grades.jsonl").exists()

    def test_accepting_grades_the_entries_and_records_the_pull_and_the_mismatch(self, tmp_path):
        from equity_agents.forward import read_lines

        t, root = self.logged_root(tmp_path)
        bad = released_world(revise=True)
        later = datetime(2027, 2, 20, tzinfo=UTC)
        code, text = t.run(root, "grade", lambda n: as_dicts(bad[n]), later, "--accept-revisions")
        assert code == 0 and "graded or excluded 3 entries" in text
        grades = read_lines(root / "forward_log" / "street_grades.jsonl")
        assert all(g["replay_matches"] is False and len(g["pull_sha256"]) == 64 for g in grades)

    def test_a_good_pull_grades_normally_and_marks_the_replay_as_matching(self, tmp_path):
        from equity_agents.forward import read_lines

        t, root = self.logged_root(tmp_path)
        good = released_world()
        code, _ = t.run(root, "grade", lambda n: as_dicts(good[n]), datetime(2027, 2, 20, tzinfo=UTC))
        grades = read_lines(root / "forward_log" / "street_grades.jsonl")
        assert code == 0 and len(grades) == 3 and all(g["replay_matches"] is True for g in grades)

    def test_the_replay_count_is_always_printed(self, tmp_path):
        t, root = self.logged_root(tmp_path)
        good = released_world()
        _, text = t.run(root, "grade", lambda n: as_dicts(good[n]), datetime(2027, 2, 20, tzinfo=UTC), "--dry-run")
        assert "replay check: 3 of 3 ungraded entries reproduce from this pull" in text

    def test_the_replay_count_shows_the_entries_that_do_not_reproduce(self, tmp_path):
        t, root = self.logged_root(tmp_path)
        bad = released_world(revise=True)
        later = datetime(2027, 2, 20, tzinfo=UTC)
        _, text = t.run(root, "grade", lambda n: as_dicts(bad[n]), later, "--accept-revisions", "--dry-run")
        assert "replay check: 0 of 3 ungraded entries reproduce from this pull" in text

    def test_the_replay_count_says_so_when_there_is_nothing_to_replay(self, tmp_path):
        t, root = self.logged_root(tmp_path)
        good = released_world()
        later = datetime(2027, 2, 20, tzinfo=UTC)
        t.run(root, "grade", lambda n: as_dicts(good[n]), later)
        _, text = t.run(root, "grade", lambda n: as_dicts(good[n]), later)
        assert "replay check: no ungraded scored entries to replay" in text

    def test_a_held_entry_is_neither_graded_nor_given_up_on(self):
        model, info = fitted()
        bodies, _ = make_bodies(NOW, live_world(("T0",)), model, info, PULL, {}, ["T0"])
        e = [{**bodies[0], "hash": "h-held"}]
        far = NOW + timedelta(days=400)  # past the give-up date with no release in the pull
        assert grade_entries(e, {"T0": []}, set(), far) != []  # not held: it would be excluded as never released
        assert grade_entries(e, {"T0": []}, set(), far, hold={"h-held"}) == []


def test_the_forward_signals_are_stamped_with_the_pull_they_came_from():
    from unittest.mock import patch

    from equity_agents import streetforward

    model, info = fitted()
    seen = {}
    real = streetforward.history_signals

    def spy(*a, **kw):
        seen["v"] = kw.get("data_version")
        return real(*a, **kw)

    with patch.object(streetforward, "history_signals", spy):
        make_bodies(NOW, live_world(("T0",)), model, info, PULL, {}, ["T0"])
    assert seen["v"] == PULL["pull_sha256"]


class TestPullRetry:
    """Yahoo sometimes serves an alternate version of past figures. A pull that no longer matches the log is pulled
    again after a pause, and the report says how many attempts it took."""

    NAMES = ("T0", "T1", "T2")

    def logged_root(self, tmp_path):
        t = TestCommandEndToEnd()
        root = t.setup_root(tmp_path)
        t.run(root, "log", t.good_fetch())
        return root

    def go(self, root, action, worlds, *flags, start=NOW + timedelta(days=7)):
        """Run ``action`` with a fetch that serves ``worlds[k]`` on the k-th pull (the last one repeats)."""
        from collections import Counter

        calls: Counter = Counter()
        slept: list[float] = []
        ticks = iter(range(1, 1000))

        def fetch(t):
            w = worlds[min(calls[t], len(worlds) - 1)]
            calls[t] += 1
            return as_dicts(w[t])

        def clock():
            return start + timedelta(minutes=5 * next(ticks))  # each attempt gets its own pull file

        out = io.StringIO()
        code = main(
            ["streetforward", action, "--data-dir", str(root), *flags],
            deps=Deps(yahoo=fetch, now=clock, sleep=slept.append),
            out=out,
        )
        return code, out.getvalue(), slept, calls

    def test_a_pull_that_matches_the_log_is_not_retried(self, tmp_path):
        root = self.logged_root(tmp_path)
        code, text, slept, calls = self.go(root, "log", [live_world(self.NAMES)])
        assert code == 0 and slept == [] and calls["T0"] == 1
        assert "attempt 1" not in text and "pull attempts" not in text

    def test_the_log_step_pulls_again_when_the_first_pull_has_revised_history(self, tmp_path):
        from equity_agents.forward import read_lines

        root = self.logged_root(tmp_path)
        code, text, slept, calls = self.go(root, "log", [revised_world(self.NAMES), live_world(self.NAMES)])
        assert code == 0 and slept == [120.0] and calls["T0"] == 2
        assert "attempt 1 of 3: 3 of 3 names no longer match what was logged" in text
        assert "looks like Yahoo's alternate version; waiting 120s" in text
        assert "pull attempts: #1" in text and "#2" in text and "3 of 3 names not matching" in text
        assert "0 of 3 names not matching" in text
        entries = read_lines(root / "forward_log" / STREET_LOG)
        assert len(entries) == 3 and not any(e.get("revised_history") for e in entries)  # nothing was labelled revised

    def test_when_every_attempt_is_bad_nothing_is_written_and_the_message_says_so(self, tmp_path, capsys):
        from equity_agents.forward import read_lines

        root = self.logged_root(tmp_path)
        before = len(read_lines(root / "forward_log" / STREET_LOG))
        code, text, slept, calls = self.go(root, "log", [revised_world(self.NAMES)])
        assert code != 0 and slept == [120.0, 120.0] and calls["T0"] == 3
        assert "pull attempts: #1" in text and "#3" in text
        err = capsys.readouterr().err
        assert "all 3 pulls had revised history: 3 of 3, 3 of 3, 3 of 3" in err and "nothing was written" in err
        assert len(read_lines(root / "forward_log" / STREET_LOG)) == before

    def test_accepting_revisions_means_one_attempt(self, tmp_path):
        root = self.logged_root(tmp_path)
        code, text, slept, calls = self.go(root, "log", [revised_world(self.NAMES)], "--accept-revisions")
        assert code == 0 and slept == [] and calls["T0"] == 1 and "[revised history]" in text

    def test_the_number_of_attempts_and_the_wait_are_options(self, tmp_path, capsys):
        root = self.logged_root(tmp_path)
        code, _, slept, calls = self.go(
            root, "log", [revised_world(self.NAMES)], "--pull-attempts", "2", "--pull-wait", "7"
        )
        assert code != 0 and slept == [7.0] and calls["T0"] == 2
        code, _, slept, calls = self.go(root, "log", [revised_world(self.NAMES)], "--pull-attempts", "1")
        assert code != 0 and slept == [] and calls["T0"] == 1

    def test_the_grade_step_pulls_again_when_entries_no_longer_reproduce(self, tmp_path):
        from equity_agents.forward import read_lines

        root = self.logged_root(tmp_path)
        later = datetime(2027, 2, 20, tzinfo=UTC)
        code, text, slept, calls = self.go(root, "grade", [released_world(revise=True), released_world()], start=later)
        assert code == 0 and slept == [120.0] and calls["T0"] == 2
        assert "attempt 1 of 3: 3 of 3 entries no longer match what was logged" in text
        assert "replay check: 3 of 3 ungraded entries reproduce from this pull" in text
        grades = read_lines(root / "forward_log" / "street_grades.jsonl")
        assert len(grades) == 3 and all(g["replay_matches"] is True for g in grades)

    def test_the_grade_step_refuses_after_the_last_attempt_and_grades_nothing(self, tmp_path, capsys):
        root = self.logged_root(tmp_path)
        code, _, slept, _ = self.go(
            root, "grade", [released_world(revise=True)], start=datetime(2027, 2, 20, tzinfo=UTC)
        )
        assert code != 0 and slept == [120.0, 120.0]
        assert "all 3 pulls had revised history" in capsys.readouterr().err
        assert not (root / "forward_log" / "street_grades.jsonl").exists()

    def test_a_blocked_pull_is_not_retried(self, tmp_path):
        root = self.logged_root(tmp_path)
        code, _, slept, calls = self.go(root, "log", [{t: [] for t in self.NAMES}])
        assert code != 0 and slept == [] and calls["T0"] == 1
