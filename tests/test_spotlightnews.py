"""`spotlightnews`: names come from the spotlight rule, news from a faked Tavily, one JSON file for the page."""

from __future__ import annotations

import io
import json
from datetime import timedelta

import pytest
from fakes import FakeClient
from test_dashboard_data import NOW, skipped, street, write_street

from equity_agents import cli

ENV = {
    "GEMINI_API_KEY": "not-a-real-key",
    "SEC_USER_AGENT": "Test Person test.person@university.edu",
    "MODEL_ORCHESTRATOR": "gemini-4-carbon",
    "MODEL_SUBAGENT": "gemini-3.8-flash",
    "MODEL_ROUTER": "gemini-3.5-flash-lite",
}
QUOTE = "Alpha Industries said it will open a plant in Ohio"
SNIPPET = f"{QUOTE} in 2028, creating 300 jobs."


def result(ticker_name="Alpha Industries", days=2, url="https://www.reuters.com/a"):
    when = (NOW - timedelta(days=days)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    return {
        "url": url,
        "title": f"{ticker_name} plans a plant",
        "content": SNIPPET,
        "score": 0.8,
        "published_date": when,
    }


@pytest.fixture
def setup(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    for n in ("LLM_COST_CAP_USD", "TAVILY_API_KEY", "MODEL_JUDGE", "MODEL_JUDGE_BULK"):
        monkeypatch.delenv(n, raising=False)
    log = tmp_path / "log"
    write_street(log, [street("AAA", day="2027-01-12"), street("BBB", day="2027-01-13"), skipped("CCC")])
    uni = tmp_path / "data" / "universe"
    uni.mkdir(parents=True)
    (uni / "sp500_constituents.csv").write_text(
        "ticker,company,sector,sub_industry\nAAA,Alpha Industries Inc.,X,Y\nBBB,Beta Foods,X,Y\nCCC,Gamma,X,Y\n"
    )
    return tmp_path


def run(setup, *args, tavily=None, responses=(), expect=cli.EXIT_OK):
    posts = []

    def post(body):
        posts.append(body)
        return (tavily or (lambda b: {"results": [result()]}))(body)

    llm = FakeClient(list(responses))
    deps = cli.Deps(tavily=post, llm=lambda m, j: llm, now=lambda: NOW)
    out = io.StringIO()
    code = cli.main(
        ["spotlightnews", "--log-dir", str(setup / "log"), "--data-dir", str(setup / "data"), *args], deps=deps, out=out
    )
    assert code == expect, out.getvalue()
    return out.getvalue(), posts, llm


GOOD = {"item": 1, "claim": "Alpha Industries said it will open a plant in Ohio in 2028.", "quote": QUOTE + " in 2028"}


def test_a_dry_run_names_the_spotlight_picks_and_calls_nothing(setup):
    out, posts, llm = run(setup, "--dry-run")
    assert "names: AAA, BBB" in out and "Tavily requests this run: up to 4" in out and "no search" in out
    assert posts == [] and llm.calls == []
    assert not (setup / "data" / "spotlight").exists()


def test_a_run_writes_cited_claims_for_each_name_and_marks_them_live_only(setup):
    out, posts, _ = run(setup, responses=[{"claims": [GOOD]}, {"claims": []}])
    path = setup / "data" / "spotlight" / "news.json"
    doc = json.loads(path.read_text())
    assert doc["live_only"] is True and doc["generated_at"] == NOW.isoformat()
    assert doc["tavily"] == {"requests": 4, "topic": "news", "search_depth": "basic", "include_answer": False}
    (c,) = doc["entries"]["AAA"]["claims"]
    assert c["quote"] == GOOD["quote"] and c["url"] == "https://www.reuters.com/a"
    assert doc["entries"]["BBB"]["claims"] == []
    assert "AAA: 2 found" in out and "1 kept" in out
    assert [p["query"] for p in posts] == [
        "Alpha Industries (AAA) company news",
        "Alpha Industries (AAA) investor relations press release",
        "Beta Foods (BBB) company news",
        "Beta Foods (BBB) investor relations press release",
    ]
    assert "reuters.com" in posts[0]["include_domains"] and "include_domains" not in posts[1]
    assert all(p["include_answer"] is False and p["include_raw_content"] is False for p in posts)


def test_the_file_carries_nothing_from_the_model_probability(setup):
    run(setup, responses=[{"claims": [GOOD]}, {"claims": []}])
    text = (setup / "data" / "spotlight" / "news.json").read_text()
    assert "p_beat" not in text and "P(beat)" not in text


def test_a_tickers_override_replaces_the_spotlight_picks(setup):
    out, posts, _ = run(setup, "--tickers", "bbb", responses=[{"claims": []}])
    assert "names: BBB" in out and len(posts) == 2


def test_a_quota_refusal_stops_the_run_but_still_writes_what_it_has(setup):
    from equity_agents.tavily import TavilyRefused

    def refuse(body):
        raise TavilyRefused("quota")

    out, posts, _ = run(setup, tavily=refuse, expect=cli.EXIT_INCOMPLETE)
    assert "stopping" in out and len(posts) == 1
    doc = json.loads((setup / "data" / "spotlight" / "news.json").read_text())
    assert list(doc["entries"]) == ["AAA"] and doc["entries"]["AAA"]["errors"]


def test_without_a_tavily_key_it_stops_and_names_the_setting(setup, capsys):
    deps = cli.Deps(llm=lambda m, j: FakeClient([]), now=lambda: NOW)
    code = cli.main(
        ["spotlightnews", "--log-dir", str(setup / "log"), "--data-dir", str(setup / "data")],
        deps=deps,
        out=io.StringIO(),
    )
    assert code == cli.EXIT_USAGE and "TAVILY_API_KEY" in capsys.readouterr().err


def test_a_ticker_with_no_company_name_on_file_is_an_error(setup, capsys):
    cli.main(
        [
            "spotlightnews",
            "--tickers",
            "ZZZ",
            "--dry-run",
            "--log-dir",
            str(setup / "log"),
            "--data-dir",
            str(setup / "data"),
        ],
        deps=cli.Deps(now=lambda: NOW),
        out=io.StringIO(),
    )
    assert "ZZZ" in capsys.readouterr().err


def test_a_broken_chain_is_refused(setup, capsys):
    path = setup / "log" / "street_log.jsonl"
    lines = path.read_text().splitlines()
    e = json.loads(lines[0])
    e["p_beat"] = 0.01
    path.write_text(json.dumps(e) + "\n" + "\n".join(lines[1:]) + "\n")
    code = cli.main(
        ["spotlightnews", "--dry-run", "--log-dir", str(setup / "log"), "--data-dir", str(setup / "data")],
        deps=cli.Deps(now=lambda: NOW),
        out=io.StringIO(),
    )
    assert code == cli.EXIT_USAGE and "hash chain is broken" in capsys.readouterr().err


def test_nothing_ahead_means_nothing_to_look_up(setup, tmp_path):
    write_street(tmp_path / "empty", [street("AAA", day="2027-01-05")])
    out = io.StringIO()
    code = cli.main(
        ["spotlightnews", "--log-dir", str(tmp_path / "empty"), "--data-dir", str(setup / "data")],
        deps=cli.Deps(now=lambda: NOW),
        out=out,
    )
    assert code == cli.EXIT_OK and "nothing to look up" in out.getvalue()


def test_a_review_sheet_is_written_when_asked(setup):
    sheet = setup / "out" / "review.md"
    out, _, _ = run(setup, "--review-md", str(sheet), responses=[{"claims": [GOOD]}, {"claims": []}])
    text = sheet.read_text()
    assert f"review sheet written to {sheet}" in out
    assert "Merging this pull request publishes" in text and "### AAA" in text and "### BBB" in text


def test_no_review_sheet_is_written_unless_asked(setup):
    run(setup, responses=[{"claims": [GOOD]}, {"claims": []}])
    assert not list(setup.rglob("review.md"))
