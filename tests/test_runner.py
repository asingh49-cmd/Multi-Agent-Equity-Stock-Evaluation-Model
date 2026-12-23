from datetime import UTC, datetime
from tempfile import TemporaryDirectory

import httpx
import pytest
from fakes import FakeEdgar, RoutingFake, make_filing
from opentelemetry.sdk.trace import ReadableSpan  # noqa: F401  (documents the span type used below)

from equity_agents.features import Feature, point_in_time
from equity_agents.llm import BudgetedClient, JudgeModels, Models
from equity_agents.pricing import BudgetGuard
from equity_agents.runner import STUBS, RunDeps, build_run_graph, run_pipeline
from equity_agents.store import RawStore
from equity_agents.tracing import TracedClient

MODELS = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
TODAY = datetime(2026, 12, 23).date()
QUOTE = "Revenue was approximately $288 million, below guidance."
CLAIM = {"kind": "sourced", "claim": "Revenue was about $288 million", "section": "", "quote": QUOTE}
BRIEF = {"claims": [CLAIM], "guidance": {"items": []}}
KEEP = "We depend on a small number of large customers for most of our revenue and could lose any of them."
NEW_RISK = "A pending acquisition may not close on the expected timeline and could require us to pay a termination fee."
DIFF_CLAIM = {
    "change": "added",
    "claim": "A new risk says a pending acquisition may not close on time.",
    "quote": "may not close on the expected timeline",
    "old_quote": "",
    "significance": "high",
    "changes": [1],
}
DIFF = {"claims": [DIFF_CLAIM], "skipped": []}


def tenk(*paragraphs):
    head, tail = "<p>Item 1A. Risk Factors</p>", "<p>Item 1B. Unresolved Staff Comments</p>"
    return f"<html><body>{head}{''.join(f'<p>{p}</p>' for p in paragraphs)}{tail}</body></html>".encode()


def world(tickers=("PRGS", "NFLX"), with_10k=False):
    """A fake EDGAR with one earnings 8-K per company, and optionally two 10-Ks for each."""
    filings, docs, ciks = {}, {}, {}
    for i, t in enumerate(tickers, start=10):
        ciks[t] = i
        rows = [make_filing(f"{i:010d}-26-000001", cik=i)]
        if with_10k:
            new, old = f"{i:010d}-26-000002", f"{i:010d}-25-000002"
            rows += [make_filing(new, "10-K", "", "2026-02-01", i), make_filing(old, "10-K", "", "2025-02-01", i)]
            docs[new], docs[old] = tenk(KEEP, NEW_RISK), tenk(KEEP)
        filings[i] = rows
    return FakeEdgar(filings, ciks, docs)


def deps(edgar, fake, *, cap=5.0, judge=None, include_diff=False, traced=False, store=None, **kw):
    guard = BudgetGuard(cap, today=TODAY)
    budgeted = BudgetedClient(fake, guard)
    client = TracedClient(budgeted) if traced else budgeted
    store = store or RawStore(TemporaryDirectory().name)
    return RunDeps(edgar, store, client, budgeted, MODELS, judge=judge, n_runs=1, include_diff=include_diff, **kw)


def router(tickers=("PRGS", "NFLX")):
    return RoutingFake(briefs={t: BRIEF for t in tickers}, diffs={t: DIFF for t in tickers})


# --- the graph end to end -----------------------------------------------------------------------------------


def test_two_tickers_run_in_parallel_and_the_report_says_what_is_a_stub():
    edgar = world()
    report = run_pipeline(deps(edgar, router()), ["PRGS", "NFLX"])
    assert report["status"] == "complete" and report["plan"]["accepted"] == ["PRGS", "NFLX"]
    for t in ("PRGS", "NFLX"):
        assert report["tickers"][t]["filings"]["brief"]["claims"][0]["claim"] == CLAIM["claim"]
        assert report["tickers"][t]["altdata"]["status"] == "not_built"
    assert report["stubs"] == STUBS and report["cost"]["calls"] == 2


def test_the_ticker_map_is_downloaded_once_for_all_branches():
    edgar = world(("PRGS", "NFLX"))
    run_pipeline(deps(edgar, router()), ["PRGS", "NFLX"])
    assert edgar.ticker_map_calls == 1 and sorted(edgar.filings_calls) == [10, 11]


def test_no_score_or_ranking_is_invented():
    report = run_pipeline(deps(world(), router()), ["PRGS", "NFLX"])
    score = report["score"]
    assert score["status"] == "not_built" and score["scores"] == {} and score["ranking"] == []
    assert report["reconcile"]["status"] == "not_built"


def test_features_carry_provenance_and_say_whether_a_model_helped():
    edgar = world(("PRGS",), with_10k=True)
    report = run_pipeline(deps(edgar, router(("PRGS",)), include_diff=True), ["PRGS"])
    feats = {f["name"]: f for f in report["features"]}
    assert feats["claims_verified"]["value"] == 1 and feats["claims_verified"]["llm_derived"] is True
    assert feats["claims_verified"]["backtest_eligible"] is False
    assert feats["risk_paragraphs_added"]["value"] == 1 and feats["risk_paragraphs_added"]["backtest_eligible"] is True
    assert feats["guidance_direction"]["source_id"].startswith("0000000010-26-000001")
    assert feats["risk_factor_status"]["source_id"].startswith("0000000010-26-000002")


def test_the_diff_runs_inside_the_filings_agent_when_two_10ks_exist():
    report = run_pipeline(deps(world(("PRGS",), with_10k=True), router(("PRGS",)), include_diff=True), ["PRGS"])
    diff = report["tickers"]["PRGS"]["filings"]["diff"]
    assert diff["accounting"]["described"] == 1 and diff["claims"][0]["cites"] == "new"


def test_a_missing_second_10k_is_a_problem_not_a_crash():
    edgar = world(("PRGS",))
    report = run_pipeline(deps(edgar, router(("PRGS",)), include_diff=True), ["PRGS"])
    assert report["status"] == "partial" and any("fewer than two 10-Ks" in p for p in report["problems"])
    assert report["tickers"]["PRGS"]["filings"]["brief"]["claims"]


# --- planning -----------------------------------------------------------------------------------------------


def test_the_plan_rejects_unknown_and_phase_2_names_and_marks_display_only():
    edgar = world(("PRGS",))
    report = run_pipeline(deps(edgar, router(("PRGS",))), ["prgs", "PRGS", "XYZ", "COST"])
    plan = report["plan"]
    assert plan["accepted"] == ["PRGS"]
    reasons = {s["ticker"]: s["reason"] for s in plan["skipped"]}
    assert "not in the v1 universe" in reasons["XYZ"] and "phase 2" in reasons["COST"]


def test_a_display_only_name_runs_but_is_labeled():
    edgar = FakeEdgar({12: [make_filing("0000000012-26-000001", cik=12)]}, {"ANT": 12})
    report = run_pipeline(deps(edgar, RoutingFake(briefs={"ANT": BRIEF})), ["ANT"])
    assert report["plan"]["display_only"] == ["ANT"] and "ANT" in report["tickers"]


def test_nothing_to_run_still_emits_a_report():
    report = run_pipeline(deps(world(), router()), ["COST", "XYZ"])
    assert report["status"] == "nothing_to_run" and report["tickers"] == {} and report["cost"]["calls"] == 0


def test_a_foreign_filer_is_skipped_with_a_reason_and_makes_the_run_partial():
    edgar = FakeEdgar({13: [make_filing("0000000013-26-000001", "6-K", "", cik=13)]}, {"SPOT": 13})
    report = run_pipeline(deps(edgar, RoutingFake()), ["SPOT"])
    assert report["status"] == "partial" and "foreign filers" in report["tickers"]["SPOT"]["filings"]["status"]
    assert edgar.filings_calls == []  # no EDGAR call is wasted on a name that cannot be selected automatically


# --- failure and budget -------------------------------------------------------------------------------------


def test_one_tickers_network_failure_does_not_discard_the_others():
    edgar = world()
    edgar._filings[10] = httpx.ConnectError("boom")
    report = run_pipeline(deps(edgar, router()), ["PRGS", "NFLX"])
    assert report["status"] == "partial"
    assert report["tickers"]["PRGS"]["filings"]["status"].startswith("failed: ConnectError")
    assert report["tickers"]["NFLX"]["filings"]["brief"]["claims"]


def test_the_cap_stops_the_run_before_features_and_score():
    report = run_pipeline(deps(world(), router(), cap=0.000001), ["PRGS", "NFLX"])
    assert report["status"] == "stopped_on_budget" and report["features"] == []
    assert report["score"] == {"status": "not_run"} and report["cost"]["calls"] == 0


def test_parallel_branches_never_spend_past_the_cap():
    # Room for about three of the four calls: the run must stop at or under the cap, not past it.
    d = deps(world(("PRGS", "NFLX")), router(), cap=0.07, include_diff=False)
    report = run_pipeline(d, ["PRGS", "NFLX"])
    assert d.guard.spent_usd <= 0.07 and report["cost"]["spent_usd"] <= 0.07


# --- point in time ------------------------------------------------------------------------------------------


def test_a_live_run_keeps_features_it_fetched_during_the_run():
    report = run_pipeline(deps(world(("PRGS",)), router(("PRGS",))), ["PRGS"])
    assert len(report["features"]) == 3 and report["feature_rejects"] == [] and report["as_of_requested"] is None
    assert report["feature_cutoff"]


def test_an_explicit_as_of_before_the_fetch_is_strict_and_rejects_everything_fetched_since():
    mid = datetime(2026, 12, 20, tzinfo=UTC)  # after the filing was public, before this test fetched it
    report = run_pipeline(deps(world(("PRGS",)), router(("PRGS",))), ["PRGS"], as_of=mid)
    assert report["features"] == [] and all("fetched" in r["reason"] for r in report["feature_rejects"])


def test_features_not_yet_public_at_as_of_are_rejected_with_a_reason():
    early = datetime(2020, 1, 1, tzinfo=UTC)
    report = run_pipeline(deps(world(("PRGS",)), router(("PRGS",))), ["PRGS"], as_of=early)
    assert report["features"] == [] and len(report["feature_rejects"]) == 3
    assert "after as_of" in report["feature_rejects"][0]["reason"]


def test_point_in_time_keeps_a_feature_published_exactly_at_the_cutoff():
    t = datetime(2026, 12, 17, 21, 6, tzinfo=UTC)
    f = Feature("T", "x", 1, "acc", t, t, False)
    kept, rejected = point_in_time([f], t)
    assert kept == [f] and rejected == []
    kept, rejected = point_in_time([f], datetime(2026, 12, 17, 21, 5, tzinfo=UTC))
    assert kept == [] and len(rejected) == 1


def test_a_feature_fetched_after_as_of_is_rejected_even_if_it_was_public():
    pub, got = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
    kept, rejected = point_in_time([Feature("T", "x", 1, "a", pub, got, False)], datetime(2026, 3, 1, tzinfo=UTC))
    assert kept == [] and "fetched" in rejected[0]["reason"]


def test_a_timezone_naive_timestamp_is_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        Feature("T", "x", 1, "a", datetime(2026, 1, 1), datetime(2026, 1, 1, tzinfo=UTC), False)


# --- judge and tracing --------------------------------------------------------------------------------------


def test_the_judge_flags_flow_into_the_features():
    fake = router(("PRGS",))
    fake.verdict_reply = {"verdicts": [{"index": 0, "verdict": "partial", "reason": "drops approximately"}]}
    d = deps(world(("PRGS",)), fake, judge=JudgeModels("gemini-3.5-flash", "gemini-helium"))
    report = run_pipeline(d, ["PRGS"])
    feats = {f["name"]: f["value"] for f in report["features"]}
    assert feats["claims_flagged_for_review"] == 1
    assert report["cost"]["unverified_price_models"] == ["gemini-3.5-flash"]


def test_spans_nest_under_one_run_span_even_for_parallel_branches(spans):
    run_pipeline(deps(world(), router(), traced=True), ["PRGS", "NFLX"])
    finished = spans.get_finished_spans()
    by_id = {s.context.span_id: s for s in finished}
    roots = [s for s in finished if s.name == "equity.run"]
    assert len(roots) == 1

    def ancestors(s):
        while s.parent is not None and s.parent.span_id in by_id:
            s = by_id[s.parent.span_id]
            yield s

    for s in finished:
        if s.name.startswith(("node.", "llm.")):
            assert roots[0] in list(ancestors(s)), f"{s.name} is not under the run span"
    names = {s.name for s in finished}
    assert {"node.plan", "node.filings_agent", "node.altdata_agent", "node.join", "node.feature_store"} <= names
    assert {"node.score", "node.reconcile", "node.emit", "node.brief", "llm.generate_json"} <= names
    assert roots[0].attributes["run.status"] == "complete"


def test_the_graph_has_the_nodes_the_spec_names():
    graph = build_run_graph(deps(world(), router()))
    nodes = set(graph.get_graph().nodes)
    assert {"plan", "filings_agent", "altdata_agent", "join", "feature_store", "score", "reconcile", "emit"} <= nodes
