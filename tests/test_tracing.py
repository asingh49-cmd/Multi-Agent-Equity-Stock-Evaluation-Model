from datetime import UTC, datetime

import pytest
from fakes import FakeClient
from opentelemetry.trace import StatusCode

from equity_agents.brief import build_filings_graph
from equity_agents.llm import BudgetedClient, LLMUnavailable, Models
from equity_agents.pricing import BudgetExceeded, BudgetGuard
from equity_agents.tracing import TracedClient, brief_outcome_attributes, run_traced_brief, traced_node

MODELS = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
TEXT = "Revenue was approximately $288 million, below the guidance range."
GOOD = {
    "kind": "sourced",
    "claim": "Revenue was about $288 million",
    "section": "",
    "quote": "Revenue was approximately $288 million, below the guidance range",
}
PUB = datetime(2026, 12, 17, 21, 6, tzinfo=UTC)
RET = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def state():
    return {
        "ticker": "PRGS",
        "accession": "0000876167-26-000145",
        "form": "8-K",
        "source_url": "https://www.sec.gov/x",
        "text": TEXT,
        "published_at": PUB,
        "retrieved_at": RET,
    }


def reply(claims):
    return {"claims": claims, "guidance": {"items": []}}


def by_name(spans):
    out = {}
    for s in spans.get_finished_spans():
        out.setdefault(s.name, []).append(s)
    return out


def test_llm_call_records_model_tokens_and_cost(spans):
    guard = BudgetGuard(5.0, today=datetime(2026, 12, 22).date())
    client = TracedClient(BudgetedClient(FakeClient([reply([GOOD])]), guard))
    client.generate_json(model="gemini-3.8-flash", system="s", prompt="p", schema={})
    [span] = by_name(spans)["llm.generate_json"]
    a = span.attributes
    assert a["openinference.span.kind"] == "LLM"
    assert a["llm.model_name"] == "gemini-3.8-flash"
    assert a["llm.token_count.prompt"] == 1000 and a["llm.token_count.completion"] == 200
    assert a["llm.token_count.total"] == 1200
    assert a["llm.cost_usd"] == pytest.approx(1000 * 0.75e-6 + 200 * 3.75e-6)
    assert a["input.value"] == "p"


def test_content_can_be_switched_off(spans, monkeypatch):
    monkeypatch.setenv("TRACE_CONTENT", "0")
    TracedClient(FakeClient([reply([])])).generate_json(model="m", system="s", prompt="SECRET", schema={})
    [span] = by_name(spans)["llm.generate_json"]
    assert "input.value" not in span.attributes and "output.value" not in span.attributes
    assert span.attributes["llm.model_name"] == "m"


def test_long_prompts_are_clipped(spans):
    TracedClient(FakeClient([reply([])])).generate_json(model="m", system="s", prompt="x" * 10_000, schema={})
    [span] = by_name(spans)["llm.generate_json"]
    assert len(span.attributes["input.value"]) < 4100 and "more characters" in span.attributes["input.value"]


def test_failed_call_is_an_error_span_and_the_error_still_propagates(spans):
    with pytest.raises(LLMUnavailable):
        TracedClient(FakeClient([LLMUnavailable("503")])).generate_json(model="m", system="s", prompt="p", schema={})
    [span] = by_name(spans)["llm.generate_json"]
    assert span.status.status_code == StatusCode.ERROR and "503" in span.status.description


def test_a_refused_over_budget_call_is_recorded_as_an_error_span(spans):
    guard = BudgetGuard(0.0001, today=datetime(2026, 12, 22).date())
    client = TracedClient(BudgetedClient(FakeClient([reply([])]), guard))
    with pytest.raises(BudgetExceeded):
        client.generate_json(model="gemini-4-carbon", system="s", prompt="p", schema={})
    [span] = by_name(spans)["llm.generate_json"]
    assert span.status.status_code == StatusCode.ERROR


def test_nodes_nest_under_the_run_span_and_llm_calls_nest_under_nodes(spans):
    graph = build_filings_graph(TracedClient(FakeClient([reply([GOOD])])), MODELS, n_runs=1)
    run_traced_brief(graph, state())
    named = by_name(spans)
    root = named["filings.brief"][0]
    for node in ("route", "brief", "verify", "finalize"):
        [n] = named[f"node.{node}"]
        assert n.parent.span_id == root.context.span_id
        assert n.context.trace_id == root.context.trace_id
    [llm] = named["llm.generate_json"]
    assert llm.parent.span_id == named["node.brief"][0].context.span_id


def test_run_span_carries_the_agent_quality_outcomes_and_cost(spans):
    guard = BudgetGuard(5.0, today=datetime(2026, 12, 22).date())
    client = TracedClient(BudgetedClient(FakeClient([reply([GOOD]), reply([GOOD])]), guard))
    run_traced_brief(build_filings_graph(client, MODELS, n_runs=2), state(), guard=guard)
    a = by_name(spans)["filings.brief"][0].attributes
    assert a["openinference.span.kind"] == "AGENT" and a["ticker"] == "PRGS"
    assert a["brief.claims_verified"] == 1 and a["brief.runs"] == 2 and a["brief.in_every_run"] == 1
    assert a["brief.rejected_final"] == 0 and a["brief.repair_used"] is False
    assert a["brief.guidance_direction"] == "none"
    assert a["run.llm_calls"] == 2 and a["run.cost_usd"] > 0


def test_repair_round_shows_up_as_its_own_node_span(spans):
    bad = {**GOOD, "claim": "Invented", "quote": "not in the filing"}
    graph = build_filings_graph(TracedClient(FakeClient([reply([GOOD, bad]), reply([])])), MODELS, n_runs=1)
    run_traced_brief(graph, state())
    named = by_name(spans)
    assert len(named["node.repair"]) == 1 and len(named["node.verify"]) == 2
    assert named["filings.brief"][0].attributes["brief.rejected_first_pass"] == 1


def test_node_span_summary_attributes_are_attached(spans):
    traced_node("demo", lambda s: {"n": 3}, lambda s, u: {"count": u["n"]})({})
    [span] = by_name(spans)["node.demo"]
    assert span.attributes["count"] == 3 and span.attributes["graph.node"] == "demo"


def test_a_node_that_raises_marks_its_span_as_an_error(spans):
    def boom(_):
        raise ValueError("bad")

    with pytest.raises(ValueError):
        traced_node("boom", boom)({})
    assert by_name(spans)["node.boom"][0].status.status_code == StatusCode.ERROR


def test_outcome_attributes_survive_an_empty_brief():
    attrs = brief_outcome_attributes({})
    assert attrs["brief.claims_verified"] == 0 and attrs["brief.runs"] == 0


def test_a_call_routed_to_another_model_is_recorded_on_the_span(spans):
    from dataclasses import replace

    class Routed:
        def generate_json(self, **kw):
            r = FakeClient([{"x": 1}]).generate_json(**kw)
            return replace(r, served_model="gemini-3.7-flash")

    TracedClient(Routed()).generate_json(model="gemini-3.5-flash", system="s", prompt="p", schema={})
    span = by_name(spans)["llm.generate_json"][-1]
    assert span.attributes["llm.served_model"] == "gemini-3.7-flash"
    assert span.attributes["llm.served_model_differs"] is True
