"""What the dashboard shows: unranked, no estimates, chain status, honest states."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from equity_agents.dashboard_data import (
    NOT_ADVICE,
    STATE_AWAITING,
    STATE_EXCLUDED,
    STATE_GRADED,
    STATE_SKIPPED,
    STATE_UPCOMING,
    data_age_text,
    earlier_log_rows,
    evidence_progress,
    in_window,
    load_street,
    name_history,
    name_rows,
    next_release,
    release_calendar,
)
from equity_agents.forward import GRADES_NAME, LOG_NAME, append_entries
from equity_agents.streetforward import STREET_GRADES, STREET_LOG

NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)


def street(ticker, day="2027-02-01", p=0.7, logged=NOW - timedelta(days=1), est="e1", **kw) -> dict:
    return {
        "kind": "street_beat",
        "logged_at": logged.isoformat(),
        "ticker": ticker,
        "expected_day": day,
        "expected_release_at": f"{day}T21:00:00+00:00",
        "p_beat": p,
        "estimate_sha256": est,
        "signals": {"beat_rate_8": 0.75, "last_surprise_pct": 5.0, "mean_surprise_4": 4.0},
        "baselines": {
            "own_rate_recent_8": 0.7,
            "own_rate_all": 0.72,
            "pooled_rate": 0.73,
            "last_quarter_beat": True,
            "known_quarters": 40,
        },
        "model": {"id": "m1", "frozen_pull_sha256": "f"},
        "pull_sha256": "p",
        "fingerprint": "fp" + ticker + est,
        **kw,
    }


def skipped(ticker, reason="no upcoming earnings row") -> dict:
    return {
        "kind": "street_beat",
        "logged_at": (NOW - timedelta(days=1)).isoformat(),
        "ticker": ticker,
        "skipped": reason,
        "fingerprint": "s" + ticker,
    }


def write_street(d, bodies):
    return append_entries(d, bodies, log_name=STREET_LOG)


def grade(entry, status="graded", **kw) -> dict:
    return {
        "entry_hash": entry["hash"],
        "ticker": entry["ticker"],
        "logged_at": entry["logged_at"],
        "graded_at": NOW.isoformat(),
        "expected_day": entry["expected_day"],
        "status": status,
        **kw,
    }


class TestLoad:
    def test_intact_chain_and_counts(self, tmp_path):
        write_street(tmp_path, [street("AAA"), street("BBB"), skipped("CCC")])
        v = load_street(tmp_path)
        assert v.problems == []
        assert v.report["entries"] == 3 and v.report["names_logged"] == 2
        assert v.skipped_reasons == {"no upcoming earnings row": 1}
        assert v.last_logged_at == NOW - timedelta(days=1)

    def test_an_edited_line_is_reported(self, tmp_path):
        write_street(tmp_path, [street("AAA"), street("BBB")])
        path = tmp_path / STREET_LOG
        lines = path.read_text().splitlines()
        first = json.loads(lines[0])
        first["p_beat"] = 0.99
        lines[0] = json.dumps(first)
        path.write_text("\n".join(lines) + "\n")
        assert load_street(tmp_path).problems

    def test_an_empty_folder_is_not_an_error(self, tmp_path):
        v = load_street(tmp_path)
        assert v.entries == [] and v.problems == [] and v.last_logged_at is None

    def test_the_reading_says_when_n_is_too_small(self, tmp_path):
        write_street(tmp_path, [street("AAA")])
        assert "support no conclusion" in load_street(tmp_path).report["reading"]


class TestRows:
    def test_ordered_by_release_date_never_by_p_beat(self, tmp_path):
        es = write_street(
            tmp_path,
            [
                street("LOW", day="2027-02-01", p=0.10),
                street("HIGH", day="2027-03-01", p=0.99),
                street("MID", day="2027-02-15", p=0.50),
            ],
        )
        rows = name_rows(es, [], NOW)
        assert [r["ticker"] for r in rows] == ["LOW", "MID", "HIGH"]

    def test_same_day_breaks_ties_by_ticker(self, tmp_path):
        es = write_street(tmp_path, [street("ZZZ", p=0.9), street("AAA", p=0.1), street("MMM", p=0.5)])
        assert [r["ticker"] for r in name_rows(es, [], NOW)] == ["AAA", "MMM", "ZZZ"]

    def test_no_rank_and_no_estimate_fields(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("BBB")])
        for r in name_rows(es, [], NOW):
            for k in r:
                assert "rank" not in k and "estimate" not in k and "score" not in k

    def test_skipped_names_come_last_with_a_reason(self, tmp_path):
        es = write_street(tmp_path, [skipped("AAA", "fewer than 4 known quarters"), street("ZZZ", day="2027-06-01")])
        rows = name_rows(es, [], NOW)
        assert [r["ticker"] for r in rows] == ["ZZZ", "AAA"]
        assert rows[1]["state"] == STATE_SKIPPED and rows[1]["skipped_reason"] == "fewer than 4 known quarters"
        assert "p_beat" not in rows[1]

    def test_states(self, tmp_path):
        es = write_street(
            tmp_path,
            [
                street("UP", day="2027-02-01"),
                street("PAST", day="2027-01-05"),
                street("DONE", day="2027-01-05"),
                street("OUT", day="2027-01-05"),
            ],
        )
        by = {e["ticker"]: e for e in es}
        grades = [grade(by["DONE"]), grade(by["OUT"], status="excluded", reason="x")]
        state = {r["ticker"]: r["state"] for r in name_rows(es, grades, NOW)}
        assert state == {
            "UP": STATE_UPCOMING,
            "PAST": STATE_AWAITING,
            "DONE": STATE_GRADED,
            "OUT": STATE_EXCLUDED,
        }

    def test_days_to_release_and_data_age(self, tmp_path):
        es = write_street(tmp_path, [street("AAA", day="2027-01-20", logged=NOW - timedelta(days=3))])
        r = name_rows(es, [], NOW)[0]
        assert r["days_to_release"] == 10
        assert r["data_age_days"] == 3.0

    def test_latest_entry_wins_and_entries_are_counted(self, tmp_path):
        es = write_street(tmp_path, [street("AAA", p=0.5), street("AAA", p=0.6, est="e2")])
        rows = name_rows(es, [], NOW)
        assert len(rows) == 1 and rows[0]["p_beat"] == 0.6 and rows[0]["entries_logged"] == 2

    def test_a_revision_flag_on_any_entry_is_shown(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), street("AAA", est="e2", revised_history=True)])
        assert name_rows(es, [], NOW)[0]["revised_history"] is True

    def test_a_name_scored_then_skipped_shows_as_skipped(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("AAA")])
        assert name_rows(es, [], NOW)[0]["state"] == STATE_SKIPPED


class TestHistory:
    def test_what_moved(self, tmp_path):
        old = street("AAA", day="2027-02-01", est="e1")
        new = street("AAA", day="2027-02-03", est="e2")
        new["signals"] = {**new["signals"], "last_surprise_pct": 6.0}
        es = write_street(tmp_path, [old, new, street("BBB")])
        h = name_history(es, "AAA")
        assert [r["changed"] for r in h] == [
            "first entry",
            "expected date, estimate (value not stored), signal last_surprise_pct",
        ]
        assert all(r["entry"] and len(r["entry"]) == 12 for r in h)

    def test_an_entry_that_moved_only_an_unscored_field(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), street("AAA", p=0.71)])
        assert name_history(es, "AAA")[1]["changed"] == "nothing that is scored"

    def test_skip_rows_carry_their_reason(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("AAA", "the upcoming row has no estimate")])
        h = name_history(es, "AAA")
        assert h[1]["skipped_reason"] == "the upcoming row has no estimate"
        assert h[1]["changed"] == "scored status changed"
        assert "p_beat" not in h[1]

    def test_history_has_no_estimate_value(self, tmp_path):
        es = write_street(tmp_path, [street("AAA")])
        assert not any(k for k in name_history(es, "AAA")[0] if "sha" in k)


class TestEarlierLog:
    def sue(self, t, skipped=None) -> dict:
        b = {"logged_at": NOW.isoformat(), "ticker": t, "skipped": skipped}
        if not skipped:
            b |= {
                "pred_class": "up",
                "proba": {"up": 0.6, "flat": 0.3, "down": 0.1},
                "rank_sue": 1,
                "rank_return": 2,
                "score_sue": 0.5,
                "baselines": {"majority": "up", "last_class": "flat"},
            }
        return b

    def test_rows_have_no_rank_and_are_alphabetical(self, tmp_path):
        append_entries(tmp_path, [self.sue("ZZZ"), self.sue("AAA"), self.sue("MMM", skipped="no data")], LOG_NAME)
        rows, problems = earlier_log_rows(tmp_path)
        assert problems == []
        assert [r["ticker"] for r in rows] == ["AAA", "MMM", "ZZZ"]
        for r in rows:
            assert not any("rank" in k or "score" in k for k in r)
        assert rows[1]["skipped_reason"] == "no data"

    def test_graded_flag_and_broken_chain(self, tmp_path):
        es = append_entries(tmp_path, [self.sue("AAA"), self.sue("BBB")], LOG_NAME)
        (tmp_path / GRADES_NAME).write_text(json.dumps({"entry_hash": es[0]["hash"]}) + "\n")
        rows, _ = earlier_log_rows(tmp_path)
        assert [r["graded"] for r in rows] == [True, False]
        path = tmp_path / LOG_NAME
        lines = path.read_text().splitlines()
        e = json.loads(lines[0])
        e["pred_class"] = "down"
        path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
        assert earlier_log_rows(tmp_path)[1]

    def test_missing_files_give_no_rows(self, tmp_path):
        assert earlier_log_rows(tmp_path) == ([], [])


class TestText:
    @pytest.mark.parametrize(
        ("delta", "text"),
        [(timedelta(hours=5), "5 hours ago"), (timedelta(days=4), "4 days ago")],
    )
    def test_data_age(self, delta, text):
        assert data_age_text(NOW - delta, NOW) == text

    def test_data_age_when_empty(self):
        assert data_age_text(None, NOW) == "nothing logged yet"

    def test_the_disclaimer_is_not_advice(self):
        assert "not investment advice" in NOT_ADVICE


def test_grades_file_name_is_the_one_the_workflow_writes():
    assert STREET_GRADES == "street_grades.jsonl"


class TestTopSection:
    def rows(self, tmp_path, *bodies, grades=()):
        return name_rows(write_street(tmp_path, list(bodies)), list(grades), NOW)

    def test_progress_toward_a_first_reading(self):
        p = evidence_progress({"releases_comparable": 125, "quarters_spanned": 1})
        assert p["graded_needed"] == 500 and p["quarters_needed"] == 2
        assert p["graded_share"] == 0.25 and p["quarters_share"] == 0.5 and p["ready"] is False

    def test_progress_is_capped_and_ready_needs_both(self):
        assert evidence_progress({"releases_comparable": 900, "quarters_spanned": 1})["ready"] is False
        done = evidence_progress({"releases_comparable": 900, "quarters_spanned": 3})
        assert done["ready"] is True and done["graded_share"] == 1.0 and done["quarters_share"] == 1.0

    def test_progress_with_nothing_graded(self):
        assert evidence_progress({})["graded_share"] == 0.0

    def test_calendar_counts_upcoming_names_per_monday_week(self, tmp_path):
        rows = self.rows(
            tmp_path,
            street("A", day="2027-01-12"),  # a Tuesday: week of Mon 2027-01-11
            street("B", day="2027-01-15"),  # same week
            street("C", day="2027-01-18"),  # next Monday
            skipped("D"),
            street("PAST", day="2027-01-05"),  # released: not counted
        )
        assert release_calendar(rows) == [
            {"week_starting": "2027-01-11", "releases": 2},
            {"week_starting": "2027-01-18", "releases": 1},
        ]

    def test_calendar_is_empty_with_nothing_ahead(self, tmp_path):
        assert release_calendar(self.rows(tmp_path, street("PAST", day="2027-01-05"))) == []

    def test_next_release_lists_every_name_that_day(self, tmp_path):
        rows = self.rows(
            tmp_path, street("B", day="2027-01-20"), street("A", day="2027-01-20"), street("Z", day="2027-02-01")
        )
        assert next_release(rows) == {"day": "2027-01-20", "days_to_release": 10, "tickers": ["A", "B"]}

    def test_next_release_ignores_released_and_skipped(self, tmp_path):
        rows = self.rows(tmp_path, street("PAST", day="2027-01-05"), skipped("X"))
        assert next_release(rows) is None

    def test_windows(self, tmp_path):
        rows = self.rows(
            tmp_path,
            street("NEAR", day="2027-01-14"),
            street("MID", day="2027-02-05"),
            street("FAR", day="2027-04-01"),
            skipped("NS"),
        )
        names = lambda w: [r["ticker"] for r in in_window(rows, w)]  # noqa: E731
        assert names("Next 7 days") == ["NEAR"]  # 4 days ahead
        assert names("Next 30 days") == ["NEAR", "MID"]
        assert names("Next 60 days") == ["NEAR", "MID"]
        assert names("All") == ["NEAR", "MID", "FAR", "NS"]
