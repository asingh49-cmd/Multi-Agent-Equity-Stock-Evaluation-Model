"""The run graph's score and reconcile nodes: they read the street-beat log, never rank, flag mechanical conflicts."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from test_consensus import history, yrow
from test_runner import deps, router, world
from test_streetforward import NOW, PULL, fitted, live_world

from equity_agents.cli import run_summary
from equity_agents.features import Feature
from equity_agents.forward import append_entries, append_grades
from equity_agents.logscore import reconcile_run, score_from_log
from equity_agents.runner import STUBS, run_pipeline
from equity_agents.streetforward import STREET_GRADES, STREET_LOG, grade_entries, make_bodies


def logged(tmp_path, names=("T0", "T1")):
    model, info = fitted()
    bodies, _ = make_bodies(NOW, live_world(names), model, info, PULL, {}, list(names))
    return append_entries(tmp_path, bodies, STREET_LOG)


class TestScoreFromLog:
    def test_shows_what_the_log_says_beside_its_baselines_and_never_ranks(self, tmp_path):
        logged(tmp_path)
        out = score_from_log(tmp_path, ["T0", "T1", "ZZZ"], NOW)
        assert out["status"] == "ok" and out["ranking"] == []
        s = out["scores"]["T0"]
        assert s["status"] == "predicted" and 0 < s["p_beat"] < 1 and s["data_version"] == PULL["pull_sha256"]
        assert s["baselines"]["own_rate_recent_8"] is not None and s["revised_history"] is False
        assert out["scores"]["ZZZ"] == {"status": "not_logged"}
        assert "support no conclusion" in out["reading"] and out["graded"] == 0 and out["needed"] == 500

    def test_a_skipped_name_shows_its_reason(self, tmp_path):
        model, info = fitted()
        bodies, _ = make_bodies(NOW, {"T0": history("T0", 2)}, model, info, PULL, {}, ["T0"])
        append_entries(tmp_path, bodies, STREET_LOG)
        s = score_from_log(tmp_path, ["T0"], NOW)["scores"]["T0"]
        assert s["status"] == "skipped" and s["reason"] == "no upcoming earnings row"

    def test_a_passed_release_is_awaiting_grading_and_then_graded(self, tmp_path):
        entries = logged(tmp_path, ("T0",))
        later = datetime(2027, 2, 20, tzinfo=UTC)
        assert score_from_log(tmp_path, ["T0"], later)["scores"]["T0"]["status"] == "awaiting_grading"
        released = {"T0": [*history("T0", 10), yrow("T0", (2027, 2, 4), 1.20, 1.31, 9.0)]}
        append_grades(tmp_path, grade_entries(entries, released, set(), later), STREET_GRADES)
        s = score_from_log(tmp_path, ["T0"], later)["scores"]["T0"]
        assert s["status"] == "graded" and s["truth"] is True

    def test_a_missing_or_broken_log_says_so_and_scores_nothing(self, tmp_path):
        assert score_from_log(tmp_path, ["T0"], NOW)["status"] == "no_log"
        logged(tmp_path)
        path = tmp_path / STREET_LOG
        lines = path.read_text().splitlines()
        row = json.loads(lines[0])
        row["p_beat"] = 0.123
        path.write_text("\n".join([json.dumps(row), *lines[1:]]) + "\n")
        out = score_from_log(tmp_path, ["T0"], NOW)
        assert out["status"] == "log_unreadable" and out["scores"] == {}


def sample_score(**over):
    base = {
        "status": "predicted",
        "p_beat": 0.8,
        "expected_day": "2027-02-04",
        "logged_at": NOW.isoformat(),
        "data_version": "a" * 64,
        "revised_history": False,
    }
    return {"status": "ok", "scores": {"T0": {**base, **over}}}


def by_ticker(published=NOW - timedelta(days=30)):
    return {
        "T0": {
            "filings": {
                "brief": {"claims": []},
                "filing": {"form": "8-K", "accession": "x-1", "published_at": published},
            }
        }
    }


class TestReconcile:
    def flags(self, rec):
        return {c["check"] for c in rec["conflicts"]}

    def test_a_quiet_run_flags_nothing_and_combines_nothing(self):
        rec = reconcile_run(by_ticker(), sample_score(), [], NOW + timedelta(days=1))
        assert rec["conflicts"] == [] and rec["combined_score"] is None
        assert {"coverage", "score_data_version", "not_combined"} <= {c["check"] for c in rec["checks"]}

    def test_a_filing_published_after_the_prediction_is_flagged(self):
        rec = reconcile_run(by_ticker(NOW + timedelta(days=3)), sample_score(), [], NOW + timedelta(days=5))
        assert "filing_newer_than_prediction" in self.flags(rec)
        graded = reconcile_run(by_ticker(NOW + timedelta(days=3)), sample_score(status="graded"), [], NOW)
        assert "filing_newer_than_prediction" not in self.flags(graded)

    def test_awaiting_grading_and_revised_history_are_flagged(self):
        rec = reconcile_run(
            by_ticker(), sample_score(status="awaiting_grading", revised_history=True), [], NOW + timedelta(days=60)
        )
        assert {"awaiting_grading", "revised_history"} <= self.flags(rec)

    def test_one_feature_from_two_data_versions_is_flagged(self):
        feats = [
            {"ticker": "T0", "name": "beat_rate_8", "data_version": "v1"},
            {"ticker": "T0", "name": "beat_rate_8", "data_version": "v2"},
            {"ticker": "T0", "name": "other", "data_version": None},
        ]
        assert "mixed_data_versions" in self.flags(reconcile_run(by_ticker(), sample_score(), feats, NOW))

    def test_a_name_with_no_logged_score_is_covered_without_error(self):
        rec = reconcile_run(by_ticker(), {"status": "no_log"}, [], NOW)
        assert rec["conflicts"] == [] and "score not available" in rec["checks"][0]["detail"]


class TestInsideTheGraph:
    def test_with_a_log_the_graph_reads_it_and_the_stubs_shrink(self, tmp_path):
        logged(tmp_path, ("PRGS", "NFLX"))
        report = run_pipeline(deps(world(), router(), forward_dir=tmp_path), ["PRGS", "NFLX"], as_of=NOW)
        assert report["score"]["status"] == "ok" and report["score"]["ranking"] == []
        assert {t: v["status"] for t, v in report["score"]["scores"].items()} == {
            "PRGS": "predicted",
            "NFLX": "predicted",
        }
        assert report["reconcile"]["status"] == "ok" and report["reconcile"]["combined_score"] is None
        assert set(report["stubs"]) == set(STUBS) - {"score", "reconcile"}
        text = "\n".join(run_summary(report))
        assert "score: street-beat log, not ranked: 2 predicted" in text and "reconcile:" in text

    def test_without_a_log_both_stay_stubs_as_before(self):
        report = run_pipeline(deps(world(), router()), ["PRGS", "NFLX"])
        assert report["score"]["status"] == "not_built" and report["reconcile"]["status"] == "not_built"
        assert report["stubs"] == STUBS


def test_a_feature_carries_its_data_version_and_defaults_to_none():
    t = datetime(2027, 1, 5, tzinfo=UTC)
    f = Feature("T0", "x", 1.0, "s", t, t, False)
    g = Feature("T0", "x", 1.0, "s", t, t, False, data_version="abc")
    assert f.data_version is None and f.to_dict()["data_version"] is None and g.to_dict()["data_version"] == "abc"
