from datetime import UTC, datetime

from fakes import FakeClient

from equity_agents.brief import build_filings_graph, prompt_hash
from equity_agents.llm import BudgetedClient, LLMUnavailable, Models, Usage
from equity_agents.pricing import BudgetGuard

TEXT = (
    "Item 2.02 Results of Operations.\n"
    "Preliminary fourth quarter revenue is expected to be approximately $288 million, below the guidance range "
    "of $297 million to $305 million.\n"
    "The company expects fiscal 2027 revenue of $1,080 million to $1,100 million.\n"
)
MODELS = Models("top", "mid", "low")
PUB = datetime(2026, 12, 17, 21, 6, tzinfo=UTC)
RET = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

GOOD = {
    "kind": "sourced",
    "claim": "Q4 revenue was about $288 million, below guidance",
    "section": "Item 2.02",
    "quote": "approximately $288 million, below the guidance range of $297 million to $305 million",
}
GUIDE_QUOTE = "expects fiscal 2027 revenue of $1,080 million to $1,100 million"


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


def run(responses, client_wrapper=None):
    fake = FakeClient(list(responses))
    client = client_wrapper(fake) if client_wrapper else fake
    out = build_filings_graph(client, MODELS, n_runs=1).invoke(state())
    return out["brief"], fake


def reply(claims, items=()):
    return {"claims": claims, "guidance": {"items": list(items)}}


def item(metric="FY2027 revenue", direction="introduced", quote=GUIDE_QUOTE):
    return {"metric": metric, "direction": direction, "supporting_quote": quote}


def test_valid_claims_pass_with_no_repair_call():
    brief, fake = run([reply([GOOD], [item()])])
    assert len(fake.calls) == 1
    assert [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
    assert brief["rejected"] == [] and not brief["repair_used"]
    assert brief["guidance"]["direction"] == "introduced"
    assert brief["guidance"]["items"] == [item()] and brief["guidance"]["unsupported"] == []


def test_provenance_comes_from_code_not_the_model():
    brief, _ = run([reply([GOOD])])
    c = brief["claims"][0]
    assert c["source_id"] == "0000876167-26-000145"
    assert c["source_url"] == "https://www.sec.gov/x"
    assert c["published_at"] == PUB.isoformat()


def test_subagent_tier_model_is_used():
    _, fake = run([reply([GOOD])])
    assert fake.calls[0]["model"] == "mid"


def test_bad_quote_triggers_exactly_one_repair_and_the_fix_is_kept():
    bad = {**GOOD, "claim": "Revenue missed", "quote": "revenue fell well short of guidance"}
    fixed = {**GOOD, "claim": "Revenue missed guidance"}
    brief, fake = run([reply([GOOD, bad]), reply([fixed])])
    assert len(fake.calls) == 2
    assert "FAILED CLAIMS" in fake.calls[1]["prompt"]
    claims = [c["claim"] for c in brief["claims"]]
    assert GOOD["claim"] in claims and "Revenue missed guidance" in claims
    assert brief["repair_used"] and brief["rejected"] == []
    assert len(brief["rejected_first_pass"]) == 1


def test_a_claim_that_stays_bad_after_repair_is_dropped_and_logged_and_there_is_no_second_repair():
    bad = {**GOOD, "claim": "Revenue was $999 million", "quote": "revenue was nine hundred ninety nine million"}
    brief, fake = run([reply([bad]), reply([bad])])
    assert len(fake.calls) == 2  # one brief call and one repair call, never a third
    assert brief["claims"] == []
    assert len(brief["rejected"]) == 1 and brief["rejected"][0]["problems"]


def test_a_repair_that_omits_the_claim_drops_it_but_remembers_it():
    bad = {**GOOD, "claim": "Invented", "quote": "not in the filing"}
    brief, _ = run([reply([GOOD, bad]), reply([])])
    assert [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
    assert len(brief["rejected_first_pass"]) == 1 and brief["rejected"] == []


def test_a_number_not_in_the_quote_is_rejected():
    wrong = {**GOOD, "claim": "Q4 revenue was about $290 million"}
    brief, _ = run([reply([wrong]), reply([])])
    assert brief["claims"] == []
    assert any("numbers" in p for r in brief["rejected_first_pass"] for p in r["problems"])


def test_an_inference_must_not_carry_a_quote():
    posing = {"kind": "inference", "claim": "Looks cautious", "section": "", "quote": GOOD["quote"]}
    brief, _ = run([reply([posing]), reply([])])
    assert brief["claims"] == []


def test_an_inference_without_a_quote_is_kept_and_labelled():
    inf = {"kind": "inference", "claim": "The miss may pressure the stock", "section": "", "quote": ""}
    brief, _ = run([reply([inf])])
    assert brief["claims"][0]["kind"] == "inference"


def test_a_guidance_item_with_a_quote_not_in_the_filing_is_set_aside_as_unsupported():
    bad = item(direction="raised", quote="management raised guidance substantially")
    brief, _ = run([reply([GOOD], [bad])])
    assert brief["guidance"]["direction"] == "unsupported"
    assert brief["guidance"]["items"] == [] and brief["guidance"]["unsupported"] == [bad]


def test_no_guidance_items_means_none():
    brief, _ = run([reply([GOOD])])
    assert brief["guidance"] == {"direction": "none", "items": [], "unsupported": []}


def test_items_that_point_different_ways_are_reported_as_mixed_by_code():
    rev = item("FY2027 revenue", "introduced")
    fcf = item("revenue range", "lowered", "below the guidance range of $297 million to $305 million")
    brief, _ = run([reply([GOOD], [rev, fcf])])
    assert brief["guidance"]["direction"] == "mixed" and len(brief["guidance"]["items"]) == 2


def test_one_supported_and_one_unsupported_item_keeps_the_supported_one():
    ok, bad = item(), item("margin", "raised", "margin will expand next year")
    brief, _ = run([reply([GOOD], [ok, bad])])
    assert brief["guidance"]["direction"] == "introduced"
    assert brief["guidance"]["items"] == [ok] and brief["guidance"]["unsupported"] == [bad]


def test_an_invalid_direction_is_unsupported_even_with_a_real_quote():
    brief, _ = run([reply([GOOD], [item(direction="soared")])])
    assert brief["guidance"]["direction"] == "unsupported"


def test_invalid_json_is_recorded_and_yields_an_empty_brief():
    out = build_filings_graph(FakeClient(["BAD_JSON"]), MODELS, n_runs=1).invoke(state())
    assert out["brief"]["claims"] == []
    assert any("invalid JSON" in e for e in out["errors"])


def test_budget_exhaustion_stops_cleanly_without_claims():
    guard = BudgetGuard(0.0001, today=datetime(2026, 12, 22).date())
    # price table needs the mid-tier id, so give the models real names for this test
    models = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
    client = BudgetedClient(FakeClient([reply([GOOD])]), guard)
    out = build_filings_graph(client, models, n_runs=1).invoke(state())
    assert out["brief"]["stopped_on_budget"] and out["brief"]["claims"] == []
    assert guard.calls == 0


def test_budgeted_client_records_spend():
    guard = BudgetGuard(5.0, today=datetime(2026, 12, 22).date())
    models = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
    client = BudgetedClient(FakeClient([reply([GOOD])]), guard)
    build_filings_graph(client, models, n_runs=1).invoke(state())
    assert guard.calls == 1 and 0 < guard.spent_usd < 0.01
    assert client.log[0].model == "gemini-3.8-flash"


def test_oversized_text_is_truncated_and_noted():
    s = state()
    s["text"] = TEXT + "x" * 200_000
    out = build_filings_graph(FakeClient([reply([GOOD])]), MODELS, n_runs=1).invoke(s)
    assert any("truncated" in e for e in out["errors"])


def test_prompt_hash_is_stable_and_short():
    assert prompt_hash() == prompt_hash() and len(prompt_hash()) == 12


def test_a_provider_outage_is_recorded_and_the_run_finishes_with_an_empty_brief():
    out = build_filings_graph(FakeClient([LLMUnavailable("503 high demand")]), MODELS, n_runs=1).invoke(state())
    assert out["brief"]["claims"] == []
    assert any("503" in e for e in out["brief"]["errors"])


def test_an_outage_during_repair_keeps_the_claims_that_already_passed():
    bad = {**GOOD, "claim": "Invented", "quote": "not in the filing"}
    out = build_filings_graph(FakeClient([reply([GOOD, bad]), LLMUnavailable("503")]), MODELS, n_runs=1).invoke(state())
    brief = out["brief"]
    assert [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
    assert any("503" in e for e in brief["errors"])


# --- several runs merged (variance) -------------------------------------------------------------------------

EPS = {
    "kind": "sourced",
    "claim": "Q4 non-GAAP EPS beat",
    "section": "",
    "quote": "Revenue was approximately $288 million",
}


def run2(first, second):
    fake = FakeClient([first, second])
    return build_filings_graph(fake, MODELS, n_runs=2).invoke(state())["brief"], fake


def test_two_runs_are_merged_so_a_fact_one_run_missed_is_still_found():
    other = {
        "kind": "sourced",
        "claim": "FY2027 revenue guidance introduced",
        "section": "",
        "quote": GUIDE_QUOTE,
    }
    brief, fake = run2(reply([GOOD]), reply([GOOD, other]))
    assert len(fake.calls) == 2
    got = {c["claim"]: c["seen_in"] for c in brief["claims"]}
    assert got[GOOD["claim"]] == 2 and got[other["claim"]] == 1
    assert brief["stability"] == {"runs": 2, "sourced_claims": 2, "in_every_run": 1, "in_one_run_only": 1}


def test_one_failed_run_still_yields_the_other_runs_claims():
    fake = FakeClient([LLMUnavailable("503"), reply([GOOD])])
    brief = build_filings_graph(fake, MODELS, n_runs=2).invoke(state())["brief"]
    assert [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
    assert brief["stability"]["runs"] == 1 and any("503" in e for e in brief["errors"])


def test_conflicting_guidance_directions_between_runs_are_set_aside_not_guessed():
    up = item("FY2027 revenue", "raised")
    down = item("FY2027 revenue", "lowered")
    brief, _ = run2(reply([GOOD], [up]), reply([GOOD], [down]))
    g = brief["guidance"]
    assert g["items"] == [] and g["direction"] == "unsupported"
    assert any("disagreed" in u["reason"] for u in g["unsupported"])


def test_matching_guidance_in_both_runs_is_kept_once():
    brief, _ = run2(reply([GOOD], [item()]), reply([GOOD], [item()]))
    assert len(brief["guidance"]["items"]) == 1


def test_a_claim_rejected_in_one_run_does_not_poison_the_merged_good_one():
    bad = {**GOOD, "claim": "Revenue was $999 million", "quote": "revenue was nine hundred ninety nine million"}
    fake = FakeClient([reply([GOOD, bad]), reply([GOOD]), reply([])])  # third response is the repair call
    brief = build_filings_graph(fake, MODELS, n_runs=2).invoke(state())["brief"]
    assert [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
    assert len(brief["rejected_first_pass"]) == 1


def test_budget_exhausted_on_the_second_run_keeps_the_first_runs_claims():
    # A call reserves its worst case (16,384 output tokens, about $0.0627 here) and settles at its actual cost
    # ($0.0045). The cap fits one call's worst case but not a second call's on top of the first call's actual spend.
    guard = BudgetGuard(0.065, today=datetime(2026, 12, 22).date())
    models = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
    client = BudgetedClient(FakeClient([reply([GOOD]), reply([GOOD])], usage=Usage(1000, 1000)), guard)
    brief = build_filings_graph(client, models, n_runs=2).invoke(state())["brief"]
    assert brief["stopped_on_budget"] and [c["claim"] for c in brief["claims"]] == [GOOD["claim"]]
