"""The Streamlit page, run headless against a scratch log. Skipped when the dashboard group is not installed."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from test_dashboard_data import skipped, street, write_street
from test_performance import HASHES, make_reports

if os.environ.get("REQUIRE_DASHBOARD_TESTS"):
    import streamlit  # noqa: F401  (CI sets this: a missing install must fail the run, not skip these tests)
else:
    pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from equity_agents import performance as perf  # noqa: E402

APP = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")


def run(monkeypatch, directory) -> AppTest:
    monkeypatch.setenv("EQUITY_FORWARD_LOG_DIR", str(directory))
    monkeypatch.setenv("EQUITY_SPOTLIGHT_DIR", str(Path(directory) / "spotlight"))  # not the real news file
    monkeypatch.setenv("EQUITY_FUNDAMENTALS_DIR", str(Path(directory) / "fundamentals"))  # nor the real fundamentals
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    return at


def run_forward(monkeypatch, directory) -> AppTest:
    """The forward-log page: the app opens on the spotlight, so move to the other registered page."""
    monkeypatch.setenv("EQUITY_FORWARD_LOG_DIR", str(directory))
    monkeypatch.setenv("EQUITY_SPOTLIGHT_DIR", str(Path(directory) / "spotlight"))
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    at.switch_page("forward_log_page.py")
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
    at = run_forward(monkeypatch, tmp_path)
    assert not at.exception
    assert at.title[0].value == "Forward log"
    assert "Chain intact" in blob(at)
    assert "support no conclusion" in texts(at.warning)
    assert "not investment advice" in texts(at.caption)


def test_the_top_section_shows_the_counts_and_the_next_release(monkeypatch, tmp_path):
    write_street(tmp_path, [street("LATE", day="2027-03-01"), street("SOON", day="2027-01-20"), skipped("CCC")])
    at = run_forward(monkeypatch, tmp_path)
    m = metrics(at)
    assert m["Names scored"] == "2"
    assert m["Next release"] == "2027-01-20"
    assert m["Releases graded"] == "0"
    assert m["Names awaiting a grade"] == "0"
    assert len(at.get("progress")) == 2  # graded releases and quarters, toward a first reading
    assert len(at.get("echarts_chart")) == 1  # releases expected per week


def test_the_how_to_read_panel_states_the_limits(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA")])
    text = blob(run_forward(monkeypatch, tmp_path))
    assert "A beat means the reported EPS came in above the consensus estimate" in text
    assert "Why nothing is ranked" in text
    assert "single source" in text
    assert "Ordered by expected release date, not ranked" in text


def test_the_known_limits_are_current_about_the_second_source_check(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA")])
    text = blob(run_forward(monkeypatch, tmp_path))
    assert "until a clean random draw is done" not in text  # the random draw has been done
    assert "not the formal 90% test" in text and "GAAP number" in text


def test_a_broken_chain_is_an_error_not_a_footnote(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB")])
    path = tmp_path / "street_log.jsonl"
    lines = path.read_text().splitlines()
    e = json.loads(lines[0])
    e["p_beat"] = 0.01
    path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
    at = run_forward(monkeypatch, tmp_path)
    assert "Chain broken" in blob(at) and "Chain intact" not in blob(at)
    assert "hash chain is broken" in texts(at.error)


def test_an_empty_folder_says_nothing_is_logged(monkeypatch, tmp_path):
    at = run_forward(monkeypatch, tmp_path)
    assert not at.exception
    assert "Nothing has been logged yet" in texts(at.info)


def test_a_garbled_file_is_reported_not_a_traceback(monkeypatch, tmp_path):
    (tmp_path / "street_log.jsonl").write_text("{not json\n")
    at = run_forward(monkeypatch, tmp_path)
    assert not at.exception
    assert "could not be read" in texts(at.error)


def test_the_release_window_narrows_the_table(monkeypatch, tmp_path):
    write_street(tmp_path, [street("NEAR", day="2027-01-14"), street("FAR", day="2027-03-20")])
    at = run_forward(monkeypatch, tmp_path)
    assert list(at.dataframe[0].value["ticker"]) == ["NEAR", "FAR"]
    at.segmented_control[0].set_value("Next 30 days").run()
    assert not at.exception
    assert list(at.dataframe[0].value["ticker"]) == ["NEAR"]


def test_the_ticker_search_filters_the_table(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAPL"), street("MSFT"), street("AAL")])
    at = run_forward(monkeypatch, tmp_path)
    at.text_input[0].input("aa").run()
    assert not at.exception
    assert sorted(at.dataframe[0].value["ticker"]) == ["AAL", "AAPL"]


def test_choosing_a_name_shows_its_history(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("AAA", est="e2"), street("BBB")])
    at = run_forward(monkeypatch, tmp_path)
    at.selectbox[0].select("AAA").run()
    assert not at.exception
    assert "The analyst estimate for the coming release is not shown" in texts(at.caption)
    assert len(at.dataframe) >= 3  # names, this name's history, earlier log


def test_the_table_never_carries_an_estimate_or_a_rank_column(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("BBB")])
    cols = list(run_forward(monkeypatch, tmp_path).dataframe[0].value.columns)
    assert not [c for c in cols if "estimate" in c or "rank" in c or "score" in c]


def test_the_real_committed_log_renders():
    """The log in the repo today, not a fixture: the page must not break on what the workflow actually wrote."""
    real = Path(__file__).resolve().parent.parent / "data" / "forward_log"
    if not (real / "street_log.jsonl").is_file():
        pytest.skip("no committed street log in this checkout")
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception
    assert "Chain intact" in blob(at)  # the spotlight, which is the page the app opens on
    at.switch_page("forward_log_page.py")
    at.run()
    assert not at.exception
    assert "Chain intact" in blob(at)
    assert at.title[0].value == "Forward log"


def test_every_column_in_every_table_explains_itself_on_hover(monkeypatch, tmp_path):
    write_street(tmp_path, [street("AAA"), street("AAA", est="e2"), skipped("CCC")])
    (tmp_path / "log.jsonl").write_text("")  # an empty earlier log is fine; its table is just empty
    at = run_forward(monkeypatch, tmp_path)
    at.selectbox[0].select("AAA").run()
    assert not at.exception
    checked = 0
    for df in at.dataframe:
        cfg = json.loads(df.proto.columns) if df.proto.columns else {}
        shown = list(df.value.columns)
        for col in shown:
            assert cfg.get(col, {}).get("help"), f"column {col!r} has no hover explanation"
            checked += 1
    assert checked >= 15


def test_the_probability_help_says_what_it_is_and_what_it_is_not():
    from equity_agents.dashboard_data import COLUMN_HELP

    text = COLUMN_HELP["p_beat"].lower()
    assert "probability" in text and "consensus" in text
    assert "not a forecast of the stock price" in text
    for word in ("buy", "sell", "top pick", "will rise", "will fall"):
        assert word not in text


def soon(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def signals(mean, last=5.0, beat=0.75):
    return {"beat_rate_8": beat, "last_surprise_pct": last, "mean_surprise_4": mean}


class TestSpotlightPage:
    def test_the_app_opens_on_the_spotlight_and_shows_the_names_reporting_soon(self, monkeypatch, tmp_path):
        write_street(
            tmp_path,
            [
                street("BIG", day=soon(3), signals=signals(31.5)),
                street("MID", day=soon(5), signals=signals(-12.0, last=-4.0)),
                street("FAR", day=soon(40), signals=signals(45.0)),
            ],
        )
        at = run(monkeypatch, tmp_path)
        assert not at.exception
        assert at.title[0].value == "Spotlight"
        text = blob(at)
        assert "Chain intact" in text
        assert "BIG" in text and "MID" in text and "FAR" not in text
        assert "31.5% above the analyst estimate" in text
        assert "12.0% below the analyst estimate" in text
        assert "2 names expected to report in the next 7 days" in text

    def test_the_page_footer_says_a_reported_figure_can_be_gaap_against_an_adjusted_estimate_once_not_per_card(
        self, monkeypatch, tmp_path
    ):
        write_street(tmp_path, [street("AAA", day=soon(2)), street("BBB", day=soon(3))])
        text = blob(run(monkeypatch, tmp_path))
        # no apostrophe in the match: the blob escapes it
        note = "reported figure can be the GAAP number while its estimate is an adjusted one"
        assert text.count(note) == 1  # a page-level reminder, not on every card

    def test_each_card_cites_the_log_entry_it_was_read_from(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        entry = json.loads((tmp_path / "street_log.jsonl").read_text().splitlines()[0])
        assert f"forward-log entry `{entry['hash'][:12]}`" in blob(run(monkeypatch, tmp_path))

    def test_an_empty_week_says_so_and_shows_the_first_week_that_has_releases(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("LATE", day=soon(20), signals=signals(9.0))])
        at = run(monkeypatch, tmp_path)
        assert not at.exception
        text = blob(at)
        assert "Nothing is expected to report in the next 7 days" in text
        assert "first week with releases" in text
        assert "LATE" in text

    def test_with_no_release_ahead_it_says_there_is_nothing_to_spotlight(self, monkeypatch, tmp_path):
        write_street(tmp_path, [skipped("CCC")])
        at = run(monkeypatch, tmp_path)
        assert not at.exception
        assert "nothing to spotlight" in blob(at)

    def test_it_never_shows_a_model_probability_or_a_ranking_word(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2), p=0.93), street("BBB", day=soon(3), p=0.12)])
        at = run(monkeypatch, tmp_path)
        assert not [label for label in metrics(at) if "P(beat)" in label]
        assert "0.93" not in blob(at) and "93%" not in blob(at)
        assert "top pick" not in blob(at).lower()

    def test_the_not_advice_line_is_once_on_the_page_not_on_every_card(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street(t, day=soon(2 + i)) for i, t in enumerate(("AAA", "BBB", "CCC", "DDD"))])
        text = blob(run(monkeypatch, tmp_path))
        assert text.count("not investment advice") == 1

    def test_a_broken_chain_is_an_error_here_too(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2)), street("BBB", day=soon(3))])
        path = tmp_path / "street_log.jsonl"
        lines = path.read_text().splitlines()
        e = json.loads(lines[0])
        e["p_beat"] = 0.01
        path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
        at = run(monkeypatch, tmp_path)
        assert "Chain broken" in blob(at)
        assert "hash chain is broken" in texts(at.error)

    def test_an_empty_folder_and_a_garbled_file_do_not_raise(self, monkeypatch, tmp_path):
        at = run(monkeypatch, tmp_path)
        assert not at.exception and "Nothing has been logged yet" in texts(at.info)
        (tmp_path / "street_log.jsonl").write_text("{not json\n")
        at = run(monkeypatch, tmp_path)
        assert not at.exception and "could not be read" in texts(at.error)


def write_news(directory, generated=None, **entries):
    d = Path(directory) / "spotlight"
    d.mkdir(exist_ok=True)
    gen = generated or datetime.now(UTC)
    (d / "news.json").write_text(json.dumps({"generated_at": gen.isoformat(), "entries": entries}))


def note(claim="Alpha said it will open a plant in Ohio in 2028.", **kw):
    return {
        "searched": True,
        "claims": [
            {
                "claim": claim,
                "quote": "will open a plant in Ohio",
                "url": "https://news.example.com/a",
                "domain": "news.example.com",
                "title": "Alpha plans a plant",
                "published_at": "2026-12-27T10:00:00+00:00",
                "needs_review": False,
                "faithfulness": None,
                **kw,
            }
        ],
    }


class TestSpotlightNews:
    def test_a_card_shows_its_news_with_link_date_and_quote_and_no_ai_label(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2)), street("BBB", day=soon(3))])
        write_news(tmp_path, AAA=note())
        text = blob(run(monkeypatch, tmp_path))
        assert "In the news" in text
        assert "Alpha said it will open a plant in Ohio in 2028." in text
        assert "[news.example.com](https://news.example.com/a), 2026-12-27." in text
        assert "will open a plant in Ohio" in text and "Alpha plans a plant" in text
        assert "AI-generated" not in text and "AI generated" not in text and "generated by" not in text.lower()
        assert text.count("not investment advice") == 1

    def test_a_name_with_no_news_gets_no_news_block(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        write_news(tmp_path, ZZZ=note())
        assert "In the news" not in blob(run(monkeypatch, tmp_path))

    def test_old_news_is_not_shown(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        write_news(tmp_path, generated=datetime.now(UTC) - timedelta(days=20), AAA=note())
        assert "In the news" not in blob(run(monkeypatch, tmp_path))

    def test_a_claim_the_judge_flagged_stays_visible_and_marked(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        write_news(
            tmp_path,
            AAA=note(needs_review=True, faithfulness={"verdict": "partial", "reason": "States a plan as fact."}),
        )
        text = blob(run(monkeypatch, tmp_path))
        assert "Alpha said it will open a plant" in text and "Flagged" in text
        assert "States a plan as fact." in text

    def test_a_garbled_news_file_does_not_break_the_page(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        (tmp_path / "spotlight").mkdir()
        (tmp_path / "spotlight" / "news.json").write_text("{nope")
        at = run(monkeypatch, tmp_path)
        assert not at.exception and "In the news" not in blob(at)

    def test_dollar_amounts_and_injected_markdown_in_a_claim_are_shown_as_plain_text(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        write_news(
            tmp_path,
            AAA=note(claim="Revenue was $17.6 billion and EPS $1.72. [Click](http://evil.example.com) :red[now]."),
        )
        text = blob(run(monkeypatch, tmp_path))
        assert "\\\\$17.6 billion" in text and "\\\\$1.72" in text  # protobuf text shows the backslash escaped
        assert "](http://evil.example.com)" not in text
        assert "](https://news.example.com/a)" in text  # the card's own link still works


def run_performance(monkeypatch, directory, results=True) -> AppTest:
    """The performance page against a scratch log and, if ``results``, a results file built from fixture reports."""
    directory = Path(directory)
    monkeypatch.setenv("EQUITY_FORWARD_LOG_DIR", str(directory))
    monkeypatch.setenv("EQUITY_SPOTLIGHT_DIR", str(directory / "spotlight"))
    monkeypatch.setenv("EQUITY_PERFORMANCE_DIR", str(directory / "performance"))
    if results:
        perf.save(perf.build_document(make_reports(), HASHES, datetime(2026, 12, 30, tzinfo=UTC)), directory)
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    at.switch_page("performance_page.py")
    at.run()
    return at


def write_fundamentals(directory, doc):
    d = Path(directory) / "fundamentals"
    d.mkdir(exist_ok=True)
    (d / "latest.json").write_text(json.dumps(doc))


def fund_doc(**names):
    return {
        "version": 1,
        "built_at": "2026-12-30T00:00:00+00:00",
        "as_of": "2026-12-30",
        "source": "SEC",
        "names": names,
    }


def fund_entry(value, quarter="2026-09-30", public="2026-11-05"):
    return {"value": value, "quarter_end": quarter, "available_at": public, "accessions": ["0000000000-26-000001"]}


class TestSpotlightFundamentals:
    def test_a_card_shows_the_measures_with_quarter_and_filing_day_and_says_it_is_context_only(
        self, monkeypatch, tmp_path
    ):
        write_street(tmp_path, [street("AAA", day=soon(2)), street("BBB", day=soon(3))])
        write_fundamentals(
            tmp_path,
            fund_doc(
                AAA={
                    "ocf_to_net_income": fund_entry(1.234),
                    "accruals_to_assets": None,
                    "gross_margin_change": fund_entry(-0.0123),
                    "operating_margin_change": None,
                    "working_capital_change": fund_entry(0.05),
                }
            ),
        )
        text = blob(run(monkeypatch, tmp_path))
        assert "Earnings quality" in text and "Cash flow vs profit" in text and "1.23x" in text
        assert "-1.2 pts" in text and "+5.0%" in text
        assert "Quarter ended 2026-09-30, public 2026-11-05." in text
        assert "Accruals" not in text.split("Earnings quality")[1].split("Source:")[0].replace("Accruals,", "")
        assert "not part of P(beat)" in text and "nothing here has been shown to predict anything" in text

    def test_a_name_without_an_entry_gets_no_panel(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        write_fundamentals(tmp_path, fund_doc(ZZZ={"ocf_to_net_income": fund_entry(1.0)}))
        assert "Earnings quality" not in blob(run(monkeypatch, tmp_path))

    def test_a_missing_or_garbled_file_does_not_break_the_page(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        assert not run(monkeypatch, tmp_path).exception
        (tmp_path / "fundamentals").mkdir()
        (tmp_path / "fundamentals" / "latest.json").write_text("{nope")
        at = run(monkeypatch, tmp_path)
        assert not at.exception and "Earnings quality" not in blob(at)


class TestPerformancePage:
    def test_it_shows_every_comparison_with_its_sample_and_verdict(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        at = run_performance(monkeypatch, tmp_path)
        assert not at.exception
        assert at.title[0].value == "Performance"
        text = blob(at)
        assert "Beats the baseline" in text and "Not distinguishable" in text and "Worse than the baseline" in text
        assert "3,476 releases" in text and "+0.0163" in text and "(99%)" in text
        assert "Backtest on 100 large US companies" in text

    def test_the_earlier_experiments_sit_in_a_closed_section_but_are_there(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        at = run_performance(monkeypatch, tmp_path)
        text = blob(at)
        assert "Earlier experiments" in text and "First backtest, nine companies" in text
        assert "Replication on 100 further S&P 500 companies" in text
        assert len(at.dataframe) == 5  # street beat, street signal, nine, hundred, intraday

    def test_it_says_these_are_backtests_and_gives_the_forward_test_status(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA"), street("BBB")])
        at = run_performance(monkeypatch, tmp_path)
        text = blob(at)
        assert "Reconstructed from data fetched after the events" in text
        assert "Forward test" in text and "graded releases" in text and "Too early to read" in text
        assert "Chain intact" in text
        assert "not investment advice" in texts(at.caption)

    def test_no_row_is_ranked_or_called_a_pick(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        text = blob(run_performance(monkeypatch, tmp_path)).lower()
        for word in ("top pick", "buy", "sell", "outperform"):
            assert word not in text

    def test_a_missing_results_file_is_said_in_words_and_the_forward_test_still_shows(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        at = run_performance(monkeypatch, tmp_path, results=False)
        assert not at.exception
        assert "results file is missing or unreadable" in texts(at.info)
        assert "Forward test" in blob(at)

    def test_an_empty_log_is_not_a_traceback(self, monkeypatch, tmp_path):
        at = run_performance(monkeypatch, tmp_path)
        assert not at.exception
        assert "Nothing has been logged yet" in blob(at)
        assert len(at.dataframe) == 5

    def test_a_garbled_results_file_is_treated_as_missing(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        (tmp_path / "performance").mkdir()
        (tmp_path / "performance" / "results.json").write_text("{nope")
        at = run_performance(monkeypatch, tmp_path, results=False)
        assert not at.exception and "results file is missing or unreadable" in texts(at.info)


class TestGlossary:
    TERMS = "Terms used on this dashboard"

    def test_it_is_under_every_page(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA", day=soon(2))])
        pages = {
            "spotlight": run(monkeypatch, tmp_path),
            "forward log": run_forward(monkeypatch, tmp_path),
            "performance": run_performance(monkeypatch, tmp_path),
        }
        for name, at in pages.items():
            text = blob(at)
            assert self.TERMS in text, name
            assert "probability of a beat at the company" in text, name  # no apostrophe: the blob escapes it
            assert text.count(self.TERMS) == 1, name

    def test_it_comes_before_the_footer_note(self, monkeypatch, tmp_path):
        write_street(tmp_path, [street("AAA")])
        text = blob(run(monkeypatch, tmp_path))
        assert text.index(self.TERMS) < text.index("not investment advice")
