"""The fundamentals file behind the dashboard panel: built from saved SEC facts, point in time, nothing filled in.

The synthetic company of test_fundamentals is used, so every expected value is worked out by hand. No network."""

from __future__ import annotations

import copy
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from test_dashboard_data import street, write_street
from test_fundamentals import AS_OF, base

from equity_agents import cli
from equity_agents import fundamentals as fd
from equity_agents import fundamentals_file as ff
from equity_agents.dashboard_data import FUNDAMENTALS_MEASURES, fundamentals_rows
from equity_agents.dataset import _gz
from equity_agents.store import RawStore

NOW = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)


def doc_for(**facts):
    return ff.build_document(facts or {"AAA": base()}, AS_OF, NOW)


def test_the_document_holds_each_measure_with_its_quarter_and_filing_day():
    doc = doc_for()
    aaa = doc["names"]["AAA"]
    assert set(aaa) == set(fd.MEASURES)
    cash = aaa["ocf_to_net_income"]
    assert cash["value"] == pytest.approx(108 / 90)
    assert cash["quarter_end"] == "2026-06-30" and cash["available_at"] == "2026-08-05"
    assert cash["accessions"] and all(isinstance(a, str) for a in cash["accessions"])
    assert doc["as_of"] == AS_OF.isoformat() and doc["built_at"] == NOW.isoformat()


def test_a_measure_that_cannot_be_computed_is_none_not_a_number():
    no_assets = base(Assets=None)
    doc = doc_for(AAA=no_assets)
    assert doc["names"]["AAA"]["accruals_to_assets"] is None
    assert doc["names"]["AAA"]["ocf_to_net_income"] is not None


def test_nothing_filed_after_as_of_is_used():
    early = ff.build_document({"AAA": base()}, date(2026, 5, 10), NOW)
    assert all(e is None or e["quarter_end"] == "2026-03-31" for e in early["names"]["AAA"].values())
    assert all(e is None or e["available_at"] <= "2026-05-10" for e in early["names"]["AAA"].values())


def test_save_then_load_round_trips_and_bad_files_load_as_none(tmp_path):
    doc = doc_for()
    path = ff.save(doc, tmp_path)
    assert path == tmp_path / "fundamentals" / "latest.json"
    assert ff.load(path) == doc
    assert ff.load(tmp_path / "nope.json") is None
    path.write_text("{nope")
    assert ff.load(path) is None
    for edit in (
        lambda d: d.update(version=99),
        lambda d: d["names"]["AAA"].update(made_up=None),
        lambda d: d["names"]["AAA"]["ocf_to_net_income"].update(value="high"),
        lambda d: d["names"]["AAA"]["ocf_to_net_income"].update(quarter_end="last quarter"),
    ):
        bad = copy.deepcopy(doc)
        edit(bad)
        path.write_text(json.dumps(bad))
        assert ff.load(path) is None


def test_rows_are_formatted_for_reading_and_changes_nothing_in_the_file():
    rows = {r["key"]: r for r in fundamentals_rows(doc_for(), "AAA")}
    assert rows["ocf_to_net_income"]["value"] == "1.20x"
    assert rows["gross_margin_change"]["value"] == "+2.0 pts" and rows["operating_margin_change"]["value"] == "+1.0 pts"
    assert rows["accruals_to_assets"]["value"] == "-0.6%"
    assert rows["working_capital_change"]["value"].startswith("+")
    assert rows["ocf_to_net_income"]["quarter"] == "2026-06-30" and rows["ocf_to_net_income"]["public"] == "2026-08-05"
    assert [r["key"] for r in fundamentals_rows(doc_for(), "AAA")] == [k for k, _, _ in FUNDAMENTALS_MEASURES]


def test_rows_leave_out_what_is_missing_and_a_name_that_is_absent():
    doc = doc_for(AAA=base(Assets=None))
    assert "accruals_to_assets" not in {r["key"] for r in fundamentals_rows(doc, "AAA")}
    assert fundamentals_rows(doc, "ZZZ") == [] and fundamentals_rows(None, "AAA") == []


# --- the command ----------------------------------------------------------------------------------------------------


def save_facts(data_dir: Path, ticker: str, facts: dict) -> None:
    RawStore(data_dir / "raw").put(
        "edgar_companyfacts", ticker, _gz(facts), url="x", published_at=NOW, retrieved_at=NOW
    )


class FakeEdgar:
    """Stands in for the SEC client: serves the synthetic company, records what was asked, sends nothing."""

    def __init__(self, tickers=("BBB",), facts=None):
        self.asked, self.listed = [], list(tickers)
        self.facts = facts or base()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ticker_map(self):
        return {t: 100 + i for i, t in enumerate(self.listed)}

    def company_facts(self, cik):
        self.asked.append(cik)
        return self.facts


def run_cli(tmp_path, *argv, edgar=None):
    out = io.StringIO()
    deps = cli.Deps(now=lambda: NOW, edgar=(lambda: edgar) if edgar else cli.Deps().edgar)
    code = cli.main(["fundamentals", "build", "--data-dir", str(tmp_path), *argv], deps=deps, out=out)
    return code, out.getvalue()


def test_the_command_builds_from_saved_facts_and_lists_names_without_any(tmp_path):
    save_facts(tmp_path, "AAA", base())
    code, text = run_cli(tmp_path, "--tickers", "AAA,BBB", "--as-of", "2026-08-10")
    assert code == cli.EXIT_OK
    assert "1 of 2 names have saved SEC facts" in text and "left out, no saved facts (1): BBB" in text
    doc = ff.load(tmp_path / "fundamentals" / "latest.json")
    assert set(doc["names"]) == {"AAA"} and doc["as_of"] == "2026-08-10"


def test_a_dry_run_writes_nothing_and_fetch_is_off_unless_asked(tmp_path):
    save_facts(tmp_path, "AAA", base())
    fake = FakeEdgar()
    code, text = run_cli(tmp_path, "--tickers", "AAA,BBB", "--dry-run", edgar=fake)
    assert code == cli.EXIT_OK and "nothing written" in text and not (tmp_path / "fundamentals").exists()
    code, _ = run_cli(tmp_path, "--tickers", "AAA,BBB", edgar=fake)
    assert fake.asked == []  # no --fetch, so the SEC was not asked for anything


def test_a_fetch_dry_run_says_how_many_and_sends_nothing(tmp_path):
    fake = FakeEdgar()
    code, text = run_cli(tmp_path, "--tickers", "AAA,BBB", "--fetch", "--dry-run", edgar=fake)
    assert code == cli.EXIT_OK and "would fetch 2 names from the SEC; nothing sent" in text
    assert fake.asked == []


def test_fetch_gets_only_the_names_that_have_nothing_saved_and_reports_the_rest(tmp_path):
    save_facts(tmp_path, "AAA", base())
    fake = FakeEdgar(tickers=("BBB",))  # CCC is not in the SEC's list
    code, text = run_cli(tmp_path, "--tickers", "AAA,BBB,CCC", "--fetch", "--as-of", "2026-08-10", edgar=fake)
    assert fake.asked == [100]  # BBB only: AAA was already saved
    assert code == cli.EXIT_INCOMPLETE and "CCC: not in the SEC's ticker list" in text
    assert set(ff.load(tmp_path / "fundamentals" / "latest.json")["names"]) == {"AAA", "BBB"}


def test_the_command_takes_its_names_from_the_forward_log(tmp_path):
    save_facts(tmp_path, "AAA", base())
    log = tmp_path / "log"
    write_street(log, [street("AAA"), street("BBB")])
    out = io.StringIO()
    code = cli.main(
        ["fundamentals", "build", "--data-dir", str(tmp_path), "--log-dir", str(log), "--as-of", "2026-08-10"],
        deps=cli.Deps(now=lambda: NOW),
        out=out,
    )
    assert code == cli.EXIT_OK and "1 of 2 names have saved SEC facts" in out.getvalue()


def test_the_committed_file_if_present_is_loadable_and_never_uses_a_later_filing():
    path = Path(__file__).resolve().parent.parent / "data" / "fundamentals" / "latest.json"
    if not path.is_file():
        pytest.skip("no committed fundamentals file yet")
    doc = ff.load(path)
    assert doc is not None, "data/fundamentals/latest.json is not the expected shape"
    for name, entries in doc["names"].items():
        for key, e in entries.items():
            if e is not None:
                assert e["available_at"] <= doc["as_of"], (name, key)
