"""The Streamlit page, run headless against a scratch log. Skipped when the dashboard group is not installed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_dashboard_data import skipped, street, write_street

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")


def run(monkeypatch, directory) -> AppTest:
    monkeypatch.setenv("EQUITY_FORWARD_LOG_DIR", str(directory))
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    return at


def texts(elements) -> str:
    return " | ".join(str(e.value) for e in elements)


def test_the_page_loads_and_says_what_it_is(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB", day="2027-03-01"), skipped("CCC")])
    at = run(monkeypatch, tmp_path)
    assert not at.exception
    assert at.title[0].value == "Forward log"
    assert {m.label: m.value for m in at.metric}["Chain"] == "intact"
    assert "support no conclusion" in texts(at.warning)
    assert "not investment advice" in texts(at.caption)


def test_footer_and_beat_definition_are_present(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA")])
    at = run(monkeypatch, tmp_path)
    caps = texts(at.caption)
    assert "A beat means the reported EPS came in above the consensus estimate" in caps
    assert "Not ranked" in caps


def test_a_broken_chain_is_an_error_not_a_footnote(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB")])
    path = tmp_path / "street_log.jsonl"
    lines = path.read_text().splitlines()
    e = json.loads(lines[0])
    e["p_beat"] = 0.01
    path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
    at = run(monkeypatch, tmp_path)
    assert {m.label: m.value for m in at.metric}["Chain"] == "BROKEN"
    assert "hash chain is broken" in texts(at.error)


def test_an_empty_folder_says_nothing_is_logged(monkeypatch, tmp_path):
    at = run(monkeypatch, tmp_path)
    assert not at.exception
    assert "Nothing has been logged yet" in texts(at.info)


def test_a_garbled_file_is_reported_not_a_traceback(monkeypatch, tmp_path):
    (tmp_path / "street_log.jsonl").write_text("{not json\n")
    at = run(monkeypatch, tmp_path)
    assert not at.exception
    assert "could not be read" in texts(at.error)


def test_choosing_a_name_shows_its_history(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("AAA", est="e2"), street("BBB")])
    at = run(monkeypatch, tmp_path)
    at.selectbox[0].select("AAA").run()
    assert not at.exception
    assert "The analyst estimate for the coming release is not shown" in texts(at.caption)
    assert len(at.dataframe) >= 3  # names, this name's history, earlier log


def test_the_real_committed_log_renders():
    """The log in the repo today, not a fixture: the page must not break on what the workflow actually wrote."""
    real = Path(__file__).resolve().parent.parent / "data" / "forward_log"
    if not (real / "street_log.jsonl").is_file():
        pytest.skip("no committed street log in this checkout")
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception
    assert {m.label: m.value for m in at.metric}["Chain"] == "intact"
