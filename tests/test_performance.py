"""The performance results file: copied from the saved reports, never recomputed, and every verdict agrees with the
interval shown beside it. Fixtures only: no report from data/models is needed."""

from __future__ import annotations

import copy
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from equity_agents import cli
from equity_agents import performance as perf
from equity_agents.dashboard_data import VERDICT_TEXT, performance_rows

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parent.parent


def ci(value, lo, hi, n=100, clusters=10, verdict="not distinguishable from the baseline", level="ci95"):
    """A report's interval dict. ``ci99`` is wider, as it is in the real reports."""
    d = {"value": value, "ci95": [lo, hi], "ci99": [lo - 0.01, hi + 0.01], "n": n, "clusters": clusters}
    if verdict:
        d["verdict"] = verdict
    return d


def beat_model(name, own, pooled, level="ci95"):
    return {
        "model": name,
        "set": "primary signals",
        "folds_scored": 39,
        "n_scored": 3476,
        "quarters_scored": 39,
        "accuracy": {"model": 0.7888, "own_rate": 0.7868, "pooled": 0.7914, "always": 0.7914},
        "beat_rate": 0.7914,
        "model_vs_own_rate": own,
        "model_vs_pooled_rate": pooled,
        "level": level,
    }


def filings_report(offset=0.0):
    return {
        "sue": {
            "n_scored": 258,
            "model_minus_last_quarter": ci(-0.04 + offset, -0.12, 0.04, 258, 31),
            "model_minus_most_common": ci(0.09 + offset, 0.02, 0.17, 258, 31, "beats the baseline"),
        },
        "return": {"zero_minus_model_abs_error": ci(-0.002, -0.004, -0.0006, 258, 31, "worse than the baseline")},
        "magnitude": {"primary_model_vs_name_mean": ci(0.0007, -0.0026, 0.0039, 259, 30)},
    }


def make_reports():
    return {
        "backtest": filings_report(),
        "sample": {"primary": filings_report(0.01)},
        "beat": {
            "primary": {
                "rows": 3574,
                "models": [
                    beat_model(
                        "logistic",
                        ci(0.0163, 0.0068, 0.0253, 3476, 39, "beats the baseline"),
                        ci(0.0417, 0.0323, 0.0511, 3476, 39, "beats the baseline"),
                    ),
                    # judged at 99%: the 95% interval excludes zero, the 99% one does not
                    beat_model(
                        "forest",
                        ci(0.012, 0.0019, 0.0216, 3476, 39, "not distinguishable from the baseline"),
                        ci(0.0374, 0.028, 0.0461, 3476, 39, "beats the baseline"),
                        level="ci99",
                    ),
                ],
            }
        },
        "validity": {
            "primary": {
                "rows": 3566,
                "street_surprise": ci(0.2465, 0.2149, 0.2765, 40, 40, None),
                "gaap_sue": ci(0.0866, 0.0557, 0.1197, 40, 40, None),
            }
        },
        "audit": {"primary": {"names": 100}},
        "intraday": {"experiment": {"n_scored": 245, "primary_b_vs_a": ci(-0.0004, -0.0009, 0.0001, 245, 28)}},
    }


@pytest.fixture
def reports():
    return make_reports()


HASHES = {k: f"{i:064x}" for i, k in enumerate(perf.REPORTS)}


def rows_of(doc):
    return [r for g in doc["groups"] for s in g["sections"] for r in s["rows"]]


def rule(lo, hi):
    return (
        "beats the baseline"
        if lo > 0
        else "worse than the baseline"
        if hi < 0
        else "not distinguishable from the baseline"
    )


def test_every_verdict_agrees_with_the_interval_shown_beside_it(reports):
    doc = perf.build_document(reports, HASHES, NOW)
    checked = 0
    for r in rows_of(doc):
        if r["verdict"] is not None:
            assert rule(*r["ci"]) == r["verdict"], r["label"]
            checked += 1
    assert checked == 12


def test_the_tree_family_is_shown_at_the_99_percent_interval_it_was_judged_on(reports):
    doc = perf.build_document(reports, HASHES, NOW)
    forest = next(r for r in rows_of(doc) if r["label"].startswith("Random forest"))
    assert forest["ci_level"] == 99 and forest["verdict"] == "not distinguishable from the baseline"
    assert (
        forest["ci"][0] < 0 < forest["ci"][1]
    )  # the 95% interval would have excluded zero, and contradicted the verdict
    logistic = next(r for r in rows_of(doc) if r["label"].startswith("Logistic model vs the company"))
    assert logistic["ci_level"] == 95


def test_numbers_are_copied_not_recomputed(reports):
    doc = perf.build_document(reports, HASHES, NOW)
    row = next(r for r in rows_of(doc) if r["label"].startswith("Logistic model vs the company"))
    assert (row["estimate"], row["ci"], row["n"], row["quarters"]) == (0.0163, [0.0068, 0.0253], 3476, 39)
    street = next(r for r in rows_of(doc) if r["label"].startswith("Street surprise"))
    assert street["verdict"] is None and street["n_unit"] == "quarters" and street["kind"] == "correlation"


def test_scope_text_and_sources_come_from_the_reports(reports):
    doc = perf.build_document(reports, HASHES, NOW)
    street = doc["groups"][0]["sections"][0]
    assert street["scope"] == "Backtest on 100 large US companies, 39 quarters, 3,476 releases scored."
    assert "78.9%" in street["notes"][0] and "79.1%" in street["notes"][0]
    assert [s["report"] for s in doc["sources"]] == list(perf.REPORTS.values())
    assert doc["sources"][0]["sha256"] == HASHES["backtest"] and doc["built_at"] == NOW.isoformat()


def write_reports(directory: Path, reports: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for key, name in perf.REPORTS.items():
        (directory / name).write_text(json.dumps(reports[key]), encoding="utf-8")


def test_build_reads_the_files_and_hashes_them(tmp_path, reports):
    write_reports(tmp_path, reports)
    doc = perf.build(tmp_path, NOW)
    import hashlib

    assert doc["sources"][0]["sha256"] == hashlib.sha256((tmp_path / "backtest.json").read_bytes()).hexdigest()


def test_a_missing_report_is_named(tmp_path, reports):
    write_reports(tmp_path, reports)
    (tmp_path / "intraday.json").unlink()
    with pytest.raises(perf.PerformanceError, match="intraday.json"):
        perf.build(tmp_path, NOW)


def test_a_report_of_the_wrong_shape_is_an_error_not_a_crash(tmp_path, reports):
    broken = copy.deepcopy(reports)
    del broken["beat"]["primary"]["models"][0]["model_vs_own_rate"]
    write_reports(tmp_path, broken)
    with pytest.raises(perf.PerformanceError, match="expected shape"):
        perf.build(tmp_path, NOW)


def test_a_comparison_missing_its_interval_is_refused(tmp_path, reports):
    broken = copy.deepcopy(reports)
    del broken["backtest"]["return"]["zero_minus_model_abs_error"]["ci95"]
    write_reports(tmp_path, broken)
    with pytest.raises(perf.PerformanceError, match="ci95"):
        perf.build(tmp_path, NOW)


def test_save_then_load_round_trips_and_bad_files_load_as_none(tmp_path, reports):
    doc = perf.build_document(reports, HASHES, NOW)
    path = perf.save(doc, tmp_path)
    assert path == tmp_path / "performance" / "results.json"
    assert perf.load(path) == doc
    assert perf.load(tmp_path / "nope.json") is None
    path.write_text("{not json")
    assert perf.load(path) is None
    bad = copy.deepcopy(doc)
    bad["version"] = 99
    path.write_text(json.dumps(bad))
    assert perf.load(path) is None
    bad = copy.deepcopy(doc)
    bad["groups"][0]["sections"][0]["rows"][0]["verdict"] = "wins big"
    path.write_text(json.dumps(bad))
    assert perf.load(path) is None
    bad = copy.deepcopy(doc)
    bad["groups"][0]["sections"][0]["rows"][0]["ci_level"] = 90
    path.write_text(json.dumps(bad))
    assert perf.load(path) is None


def test_the_table_rows_are_formatted_without_changing_a_number(reports):
    doc = perf.build_document(reports, HASHES, NOW)
    street_beat, street_signal = doc["groups"][0]["sections"]
    rows = performance_rows(street_beat)
    assert rows[0]["estimate"] == "+0.0163" and rows[0]["interval"] == "+0.0068 to +0.0253 (95%)"
    assert rows[0]["result"] == VERDICT_TEXT["beats the baseline"] and rows[0]["n"] == "3,476 releases"
    assert rows[2]["interval"].endswith("(99%)") and rows[2]["result"] == "Not distinguishable"
    corr = performance_rows(street_signal)
    assert corr[0]["estimate"] == "+0.246" and corr[0]["result"] == "Reference, no baseline"
    assert corr[0]["n"] == "40 quarters"


def run_cli(tmp_path, *argv):
    out = io.StringIO()
    code = cli.main(
        ["performance", "build", "--data-dir", str(tmp_path), *argv], deps=cli.Deps(now=lambda: NOW), out=out
    )
    return code, out.getvalue()


def test_the_command_writes_the_file_and_a_dry_run_writes_nothing(tmp_path, reports):
    write_reports(tmp_path / "models", reports)
    code, text = run_cli(tmp_path, "--dry-run")
    assert code == cli.EXIT_OK and "nothing written" in text and not (tmp_path / "performance").exists()
    code, text = run_cli(tmp_path)
    assert code == cli.EXIT_OK and "14 comparisons from 6 reports" in text
    assert perf.load(tmp_path / "performance" / "results.json") is not None


def test_the_command_says_what_is_missing(tmp_path, capsys):
    code, _ = run_cli(tmp_path)
    assert code == cli.EXIT_USAGE and "missing from" in capsys.readouterr().err


def test_the_committed_results_file_loads_and_every_verdict_matches_its_interval():
    """The file the live dashboard reads. CI cannot rebuild it (the reports are gitignored), so check what is there."""
    path = ROOT / "data" / "performance" / "results.json"
    doc = perf.load(path)
    assert doc is not None, "data/performance/results.json is missing or not the expected shape"
    assert len(doc["sources"]) == len(perf.REPORTS) and all(len(s["sha256"]) == 64 for s in doc["sources"])
    for r in rows_of(doc):
        if r["verdict"] is not None:
            assert rule(*r["ci"]) == r["verdict"], r["label"]
