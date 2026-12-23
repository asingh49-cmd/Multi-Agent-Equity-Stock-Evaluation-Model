from datetime import UTC, datetime

import pytest
from fakes import FakeClient

from equity_agents.brief import build_filings_graph
from equity_agents.citations import Claim
from equity_agents.faithfulness import CHUNK, excerpt, judge_claims, needs_review
from equity_agents.llm import JudgeModels, LLMUnavailable, Models

MODELS = Models("top", "mid", "low")
JUDGE = JudgeModels("judge-simple", "judge-bulk")
TEXT = (
    "Progress announced the retirement of its Chief Executive Officer on November 30, 2026.\n"
    "Preliminary results\n"
    "Gross Margin | Above | 33.0% | 32.9%\n"
    "Revenue was approximately $288 million, below guidance.\n"
)
PUB = datetime(2026, 12, 17, 21, 6, tzinfo=UTC)
RET = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

REV = {
    "kind": "sourced",
    "claim": "Revenue was about $288 million",
    "section": "",
    "quote": "Revenue was approximately $288 million, below guidance.",
}
MARGIN = {
    "kind": "sourced",
    "claim": "Gross margin was above guidance",
    "section": "",
    "quote": "Gross Margin | Above | 33.0% | 32.9%",
}


def state():
    return {
        "ticker": "T",
        "accession": "0001-26-1",
        "form": "8-K",
        "source_url": "https://www.sec.gov/x",
        "text": TEXT,
        "published_at": PUB,
        "retrieved_at": RET,
    }


def claim(raw):
    return Claim(raw["claim"], raw["kind"], "0001-26-1", "u", raw["section"], raw["quote"], PUB, RET)


def verdicts(*triples):
    return {"verdicts": [{"index": i, "verdict": v, "reason": r} for i, v, r in triples]}


def reply(claims):
    return {"claims": claims, "guidance": {"items": []}}


# --- excerpt ------------------------------------------------------------------------------------------------


def test_excerpt_finds_the_quote_across_whitespace_and_keeps_surrounding_text():
    ctx = excerpt(TEXT, "Gross Margin   |  Above\n| 33.0% | 32.9%", radius=30)
    assert "Gross Margin | Above | 33.0% | 32.9%" in ctx and "Preliminary results" in ctx


def test_excerpt_is_empty_when_the_quote_is_not_found():
    assert excerpt(TEXT, "not in the text") == "" and excerpt(TEXT, "") == ""


# --- judging ------------------------------------------------------------------------------------------------


def test_only_sourced_claims_with_a_quote_are_sent_and_context_is_included():
    fake = FakeClient([verdicts((0, "supported", ""))])
    inference = Claim("They look cautious", "inference", "a", "u", "", "", PUB, RET)
    out = judge_claims(fake, "judge-simple", [(0, claim(REV)), (1, inference)], TEXT)
    assert out == {0: {"verdict": "supported", "reason": ""}}
    prompt = fake.calls[0]["prompt"]
    assert '"index": 0' in prompt and "cautious" not in prompt and "below guidance" in prompt
    assert fake.calls[0]["model"] == "judge-simple"


def test_a_claim_the_judge_skips_or_an_invalid_verdict_is_simply_absent():
    fake = FakeClient(
        [
            {
                "verdicts": [
                    {"index": 0, "verdict": "great", "reason": ""},
                    {"index": 9, "verdict": "supported", "reason": ""},
                ]
            }
        ]
    )
    assert judge_claims(fake, "m", [(0, claim(REV))], TEXT) == {}


def test_long_briefs_are_judged_in_chunks():
    n = CHUNK + 5
    items = [(i, claim(REV)) for i in range(n)]
    fake = FakeClient(
        [
            verdicts(*[(i, "supported", "") for i in range(CHUNK)]),
            verdicts(*[(i, "supported", "") for i in range(CHUNK, n)]),
        ]
    )
    out = judge_claims(fake, "m", items, TEXT)
    assert len(fake.calls) == 2 and len(out) == n


def test_needs_review_only_for_partial_and_unsupported():
    assert not needs_review(None)
    assert not needs_review({"verdict": "supported", "reason": ""})
    assert needs_review({"verdict": "partial", "reason": "x"}) and needs_review(
        {"verdict": "unsupported", "reason": "x"}
    )


def test_judge_model_choice_follows_volume():
    assert JUDGE.pick(5) == "judge-simple"
    assert JUDGE.pick(41) == "judge-bulk"
    assert JUDGE.pick(5, bulk=True) == "judge-bulk"


def test_judge_models_from_env(monkeypatch):
    monkeypatch.delenv("MODEL_JUDGE", raising=False)
    monkeypatch.delenv("MODEL_JUDGE_BULK", raising=False)
    assert JudgeModels.from_env() is None
    monkeypatch.setenv("MODEL_JUDGE", "a")
    with pytest.raises(Exception, match="both"):
        JudgeModels.from_env()
    monkeypatch.setenv("MODEL_JUDGE_BULK", "b")
    assert JudgeModels.from_env() == JudgeModels("a", "b")


# --- in the graph -------------------------------------------------------------------------------------------


def run(responses, judge=JUDGE, **kw):
    fake = FakeClient(list(responses))
    out = build_filings_graph(fake, MODELS, n_runs=1, judge=judge, coverage_check=False, **kw).invoke(state())
    return out["brief"], fake


def test_flagged_claims_are_kept_and_marked_for_review():
    brief, fake = run([reply([REV, MARGIN]), verdicts((0, "supported", ""), (1, "partial", "column order not shown"))])
    assert len(brief["claims"]) == 2  # a flag never removes a claim
    flags = {c["claim"]: c["needs_review"] for c in brief["claims"]}
    assert flags == {REV["claim"]: False, MARGIN["claim"]: True}
    assert brief["faithfulness"]["status"] == "ok" and brief["faithfulness"]["partial"] == 1
    assert brief["models"]["judge"] == "judge-simple"
    assert fake.calls[1]["model"] == "judge-simple"


def test_without_a_judge_the_flag_is_skipped_and_says_so():
    brief, fake = run([reply([REV])], judge=None)
    assert len(fake.calls) == 1
    assert brief["faithfulness"]["status"].startswith("skipped")
    assert brief["claims"][0]["faithfulness"] is None and brief["claims"][0]["needs_review"] is False


def test_bulk_mode_uses_the_bulk_judge_model():
    brief, fake = run([reply([REV]), verdicts((0, "supported", ""))], judge_bulk=True)
    assert fake.calls[1]["model"] == "judge-bulk" and brief["models"]["judge"] == "judge-bulk"


def test_a_judge_outage_does_not_block_the_brief():
    brief, _ = run([reply([REV]), LLMUnavailable("503")])
    assert len(brief["claims"]) == 1 and brief["faithfulness"]["status"].startswith("failed")
    assert brief["claims"][0]["needs_review"] is False


def test_a_brief_with_no_sourced_claims_makes_no_judge_call():
    inf = {"kind": "inference", "claim": "Looks cautious", "section": "", "quote": ""}
    brief, fake = run([reply([inf])])
    assert len(fake.calls) == 1 and brief["faithfulness"]["judged"] == 0


def test_the_judge_runs_after_a_repair_on_the_final_verified_claims_only():
    bad = {**REV, "claim": "Invented", "quote": "not in the filing"}
    brief, fake = run([reply([REV, bad]), reply([]), verdicts((0, "supported", ""))])
    assert len(fake.calls) == 3
    assert '"index": 0' in fake.calls[2]["prompt"] and "Invented" not in fake.calls[2]["prompt"]
    assert brief["faithfulness"]["judged"] == 1


def test_an_unpriced_judge_model_skips_the_flag_without_breaking_the_brief():
    from datetime import date

    from equity_agents.llm import BudgetedClient
    from equity_agents.pricing import BudgetGuard

    models = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
    client = BudgetedClient(FakeClient([reply([REV])]), BudgetGuard(5.0, today=date(2026, 12, 22)))
    out = build_filings_graph(
        client, models, n_runs=1, judge=JudgeModels("gemini-mystery", "gemini-mystery"), coverage_check=False
    ).invoke(state())
    brief = out["brief"]
    assert len(brief["claims"]) == 1 and brief["faithfulness"]["status"].startswith("failed: no price")


def test_an_assumed_price_is_flagged_as_an_upper_bound_and_is_never_zero():
    from equity_agents.pricing import cost_usd, price_is_assumed

    assert price_is_assumed("gemini-3.5-flash") and not price_is_assumed("gemini-helium")
    assert cost_usd("gemini-3.5-flash", 1_000_000, 0) == cost_usd("gemini-4-carbon", 1_000_000, 0) > 0


def test_the_judge_status_records_when_the_cost_is_an_upper_bound():
    from datetime import date

    from equity_agents.llm import BudgetedClient
    from equity_agents.pricing import BudgetGuard

    models = Models("gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite")
    client = BudgetedClient(
        FakeClient([reply([REV]), verdicts((0, "supported", ""))]), BudgetGuard(5.0, today=date(2026, 12, 22))
    )
    judge = JudgeModels("gemini-3.5-flash", "gemini-helium")
    brief = build_filings_graph(client, models, n_runs=1, judge=judge, coverage_check=False).invoke(state())["brief"]
    assert brief["faithfulness"]["cost_is_upper_bound"] is True and brief["models"]["judge"] == "gemini-3.5-flash"
