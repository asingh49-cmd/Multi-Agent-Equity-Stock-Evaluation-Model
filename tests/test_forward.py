"""The forward log: tamper-evident, append-only, graded only after an outcome exists."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from test_splits_baselines import make_row

from equity_agents.forward import (
    GENESIS,
    GRADES_NAME,
    LOG_NAME,
    ForwardLogError,
    append_entries,
    append_grades,
    format_forward,
    forward_report,
    grade_entries,
    graded_hashes,
    load,
    verify_chain,
)

LOGGED = datetime(2021, 1, 5, 12, tzinfo=UTC)


def body(ticker="AAA", logged=LOGGED, pred_class="up", pred_ret=0.02, **kw) -> dict:
    return {
        "logged_at": logged.isoformat(),
        "ticker": ticker,
        "skipped": None,
        "model": {"sue_id": "m1", "return_id": "r1"},
        "pred_class": pred_class,
        "pred_excess_return": pred_ret,
        "baselines": {"majority": "up", "last_class": "flat", "last_reaction_positive": False},
        **kw,
    }


def future_row(**kw):
    """A release after LOGGED, fully resolved by 2021-03-01."""
    return make_row(released=(2021, 1, 28), label="up", excess=0.05, **kw)


NOW = datetime(2021, 3, 1, tzinfo=UTC)


class TestChain:
    def test_entries_link_to_each_other_from_a_fixed_start(self, tmp_path):
        first = append_entries(tmp_path, [body("AAA"), body("BBB")])
        second = append_entries(tmp_path, [body("CCC")])
        assert [e["seq"] for e in first + second] == [0, 1, 2]
        assert first[0]["prev_hash"] == GENESIS and first[1]["prev_hash"] == first[0]["hash"]
        assert second[0]["prev_hash"] == first[1]["hash"]
        entries, _ = load(tmp_path)
        assert verify_chain(entries) == [] and len(entries) == 3

    def test_editing_an_earlier_entry_is_detected(self, tmp_path):
        append_entries(tmp_path, [body("AAA"), body("BBB")])
        path = tmp_path / LOG_NAME
        text = path.read_text(encoding="utf-8").replace('"pred_class":"up"', '"pred_class":"down"', 1)
        path.write_text(text, encoding="utf-8")
        problems = verify_chain(load(tmp_path)[0])
        assert any("edited" in p for p in problems)

    def test_removing_or_reordering_an_entry_is_detected(self, tmp_path):
        append_entries(tmp_path, [body("AAA"), body("BBB"), body("CCC")])
        entries, _ = load(tmp_path)
        assert verify_chain([entries[0], entries[2]])  # the middle one removed
        assert verify_chain([entries[1], entries[0], entries[2]])  # reordered

    def test_a_broken_chain_blocks_further_writes_and_writes_nothing(self, tmp_path):
        append_entries(tmp_path, [body("AAA")])
        path = tmp_path / LOG_NAME
        before = path.read_text(encoding="utf-8").replace("AAA", "ZZZ")
        path.write_text(before, encoding="utf-8")
        with pytest.raises(ForwardLogError, match="broken"):
            append_entries(tmp_path, [body("BBB")])
        assert path.read_text(encoding="utf-8") == before

    def test_garbage_in_the_file_is_named_not_swallowed(self, tmp_path):
        (tmp_path / LOG_NAME).write_text("{not json\n", encoding="utf-8")
        with pytest.raises(ForwardLogError, match="line 1"):
            load(tmp_path)

    def test_the_file_is_append_only_in_practice(self, tmp_path):
        append_entries(tmp_path, [body("AAA")])
        first_line = (tmp_path / LOG_NAME).read_text(encoding="utf-8").splitlines()[0]
        append_entries(tmp_path, [body("BBB")])
        assert (tmp_path / LOG_NAME).read_text(encoding="utf-8").splitlines()[0] == first_line


class TestGrading:
    def entries(self, **kw):
        return append_entries_in_memory([body(**kw)])

    def test_an_entry_is_graded_against_the_first_release_after_it_was_logged(self):
        before = make_row(released=(2020, 10, 29), label="down", excess=-0.2)  # earlier than LOGGED: ignored
        [g] = grade_entries(self.entries(), [before, future_row()], set(), NOW)
        assert g["release_accession"] == future_row().release_accession
        assert g["sue"] == {
            "status": "graded", "truth": "up", "model": "up", "model_hit": True, "last_class_hit": False,
            "majority_hit": True,
        }  # fmt: skip
        r = g["return"]
        assert r["truth"] == 0.05 and r["model_sign_hit"] is True and r["last_sign_hit"] is False
        assert r["model_abs_error"] == pytest.approx(0.03) and r["zero_abs_error"] == pytest.approx(0.05)

    def test_nothing_is_graded_before_the_release_exists(self):
        assert grade_entries(self.entries(), [], set(), NOW) == []
        assert grade_entries(self.entries(), [make_row(released=(2020, 10, 29))], set(), NOW) == []

    def test_a_release_whose_window_is_still_open_waits(self):
        pending = future_row(flags=("return_pending",), return_usable=False, excess_return=None, end_day=None)
        assert grade_entries(self.entries(), [pending], set(), NOW) == []

    def test_a_label_that_could_not_have_been_checked_yet_waits(self):
        row = future_row(eps_filed=date(2021, 3, 20))  # the 10-Q is not filed at NOW
        assert grade_entries(self.entries(), [row], set(), NOW) == []
        assert len(grade_entries(self.entries(), [row], set(), datetime(2021, 4, 1, tzinfo=UTC))) == 1

    def test_a_release_with_two_earnings_filings_is_recorded_as_excluded_not_left_waiting(self):
        row = future_row(n_releases=2, flags=("multiple_releases",), sue_usable=False, return_usable=False)
        [g] = grade_entries(self.entries(), [row], set(), NOW)
        assert g["sue"]["status"] == "excluded" and "multiple_releases" in g["sue"]["reason"]
        assert g["return"]["status"] == "excluded"

    def test_grading_is_idempotent_and_skipped_entries_are_never_graded(self):
        e = self.entries()
        first = grade_entries(e, [future_row()], set(), NOW)
        assert grade_entries(e, [future_row()], graded_hashes(first), NOW) == []
        skipped = append_entries_in_memory([body(skipped="no signals")])
        assert grade_entries(skipped, [future_row()], set(), NOW) == []

    def test_other_companies_releases_are_not_used(self):
        assert grade_entries(self.entries(), [replace(future_row(), ticker="ZZZ")], set(), NOW) == []

    def test_grades_go_to_their_own_file_and_the_log_is_untouched(self, tmp_path):
        append_entries(tmp_path, [body()])
        log_before = (tmp_path / LOG_NAME).read_text(encoding="utf-8")
        entries, _ = load(tmp_path)
        append_grades(tmp_path, grade_entries(entries, [future_row()], set(), NOW))
        assert (tmp_path / LOG_NAME).read_text(encoding="utf-8") == log_before
        assert len((tmp_path / GRADES_NAME).read_text(encoding="utf-8").splitlines()) == 1
        assert verify_chain(load(tmp_path)[0]) == []


def append_entries_in_memory(bodies):
    """Entries as they would be read back from disk, without a directory."""
    from equity_agents.forward import entry_hash

    out, prev = [], GENESIS
    for i, b in enumerate(bodies):
        rec = {**b, "seq": i, "prev_hash": prev}
        rec["hash"] = entry_hash(rec)
        prev = rec["hash"]
        out.append(rec)
    return out


class TestReport:
    def graded(self, n_up_hits: int, n: int, logged_extra=0):
        rows, entries = [], []
        for i in range(n):
            t = f"T{i}"
            entries += append_entries_in_memory([body(t, pred_class="up")])
            truth = "up" if i < n_up_hits else "down"
            rows.append(make_row(ticker=t, released=(2021, 1, 28), label=truth, excess=0.05))
        return entries, grade_entries(entries, rows, set(), NOW)

    def test_counts_and_accuracy(self):
        entries, grades = self.graded(6, 10)
        rep = forward_report(entries, grades)
        assert rep["releases_graded"] == 10 and rep["sue"]["model"]["correct"] == 6 and rep["sue"]["model"]["n"] == 10

    def test_a_small_n_is_labelled_as_supporting_no_conclusion(self):
        entries, grades = self.graded(6, 10)
        assert "support no conclusion" in forward_report(entries, grades)["reading"]
        lines = "\n".join(format_forward(forward_report(entries, grades), []))
        assert "support no conclusion" in lines and "chain: intact" in lines

    def test_only_the_last_entry_before_a_release_counts(self):
        early = append_entries_in_memory([body("AAA", logged=LOGGED, pred_class="down")])[0]
        late_body = body("AAA", logged=LOGGED + timedelta(days=10), pred_class="up")
        late = append_entries_in_memory([early, late_body])[1]
        row = future_row()
        grades = grade_entries([early, late], [replace(row, ticker="AAA")], set(), NOW)
        assert len(grades) == 2  # both are on file...
        assert forward_report([early, late], grades)["sue"]["model"] == {  # ...one is counted
            "correct": 1, "n": 1, "accuracy": 1.0, "ci95": [0.207, 1.0],
        }  # fmt: skip

    def test_a_broken_chain_is_shown(self):
        lines = "\n".join(format_forward(forward_report([], []), ["entry 1: edited"]))
        assert "BROKEN" in lines

    def test_skipped_entries_are_counted_separately(self):
        e = append_entries_in_memory([body(), body("BBB", skipped="no signals")])
        rep = forward_report(e, [])
        assert rep["entries_scored"] == 1 and rep["entries_skipped"] == 1 and rep["entries_waiting"] == 1


def test_json_roundtrip_of_a_written_entry(tmp_path):
    [w] = append_entries(tmp_path, [body()])
    on_disk = json.loads((tmp_path / LOG_NAME).read_text(encoding="utf-8").splitlines()[0])
    assert on_disk == w
