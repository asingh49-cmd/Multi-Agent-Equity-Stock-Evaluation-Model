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


def walk(node):
    for child in getattr(node, "children", {}).values():
        yield child
        yield from walk(child)


def blob(at) -> str:
    """Every element's protobuf text, badges and card captions included (AppTest has no typed accessor for them)."""
    return "\n".join(str(getattr(e, "proto", "")) for e in walk(at.main))


def metrics(at) -> dict:
    return {m.label: m.value for m in at.metric}


def test_the_page_loads_and_says_what_it_is(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB", day="2027-03-01"), skipped("CCC")])
    at = run(monkeypatch, tmp_path)
    assert not at.exception
    assert at.title[0].value == "Forward log"
    assert "Chain intact" in blob(at)
    assert "support no conclusion" in texts(at.warning)
    assert "not investment advice" in texts(at.caption)


def test_the_top_section_shows_the_counts_and_the_next_release(monkeypatch, tmp_path):
    write_street(tmp_path, [street("LATE", day="2027-03-01"), street("SOON", day="2027-01-20"), skipped("CCC")])
    at = run(monkeypatch, tmp_path)
    m = metrics(at)
    assert m["Names scored"] == "2"
    assert m["Next release"] == "2027-01-20"
    assert m["Releases graded"] == "0"
    assert m["Names awaiting a grade"] == "0"
    assert len(at.get("progress")) == 2  # graded releases and quarters, toward a first reading
    assert len(at.get("echarts_chart")) == 1  # releases expected per week


def test_the_how_to_read_panel_states_the_limits(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA")])
    text = blob(run(monkeypatch, tmp_path))
    assert "A beat means the reported EPS came in above the consensus estimate" in text
    assert "Why nothing is ranked" in text
    assert "single source" in text
    assert "Ordered by expected release date, not ranked" in text


def test_a_broken_chain_is_an_error_not_a_footnote(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB")])
    path = tmp_path / "street_log.jsonl"
    lines = path.read_text().splitlines()
    e = json.loads(lines[0])
    e["p_beat"] = 0.01
    path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
    at = run(monkeypatch, tmp_path)
    assert "Chain broken" in blob(at) and "Chain intact" not in blob(at)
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


def test_the_release_window_narrows_the_table(monkeypatch, tmp_path):
    write_street(tmp_path, [street("NEAR", day="2027-01-14"), street("FAR", day="2027-03-20")])
    at = run(monkeypatch, tmp_path)
    assert list(at.dataframe[0].value["ticker"]) == ["NEAR", "FAR"]
    at.segmented_control[0].set_value("Next 30 days").run()
    assert not at.exception
    assert list(at.dataframe[0].value["ticker"]) == ["NEAR"]


def test_the_ticker_search_filters_the_table(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAPL"), street("MSFT"), street("AAL")])
    at = run(monkeypatch, tmp_path)
    at.text_input[0].input("aa").run()
    assert not at.exception
    assert sorted(at.dataframe[0].value["ticker"]) == ["AAL", "AAPL"]


def test_choosing_a_name_shows_its_history(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("AAA", est="e2"), street("BBB")])
    at = run(monkeypatch, tmp_path)
    at.selectbox[0].select("AAA").run()
    assert not at.exception
    assert "The analyst estimate for the coming release is not shown" in texts(at.caption)
    assert len(at.dataframe) >= 3  # names, this name's history, earlier log


def test_the_table_never_carries_an_estimate_or_a_rank_column(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB")])
    cols = list(run(monkeypatch, tmp_path).dataframe[0].value.columns)
    assert not [c for c in cols if "estimate" in c or "rank" in c or "score" in c]


def test_the_real_committed_log_renders():
    """The log in the repo today, not a fixture: the page must not break on what the workflow actually wrote."""
    real = Path(__file__).resolve().parent.parent / "data" / "forward_log"
    if not (real / "street_log.jsonl").is_file():
        pytest.skip("no committed street log in this checkout")
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception
    assert "Chain intact" in blob(at)
