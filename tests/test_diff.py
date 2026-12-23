from datetime import UTC, datetime

from fakes import FakeClient

from equity_agents.diff import (
    diff_risk_factors,
    extract_risk_factors,
    paragraphs,
    risk_factor_status,
)
from equity_agents.diffbrief import build_diff_graph, verify_diff_claim
from equity_agents.llm import LLMUnavailable, Models

P_KEEP = "We depend on third parties to deliver our service to members and any disruption could harm our business."
P_OLD = "Our membership growth rate may slow, and we expect our growth in new markets to be lower than before."
P_NEW_VERSION = "Our membership growth rate may slow materially, and we expect our growth in new markets to be lower."
P_GONE = "We face risks from a pending lawsuit over our legacy distribution agreements with regional partners."
P_ADDED = (
    "We announced a transaction to acquire a studio business, and it may not be completed on the expected timeline."
)


def doc(*paras, toc=True, extra_ref=True):
    body = "\n".join(paras)
    head = (
        "Item 1. | Business | 4\nItem 1A. | Risk Factors | 12\nItem 1B. | Unresolved Staff Comments | 30\n"
        if toc
        else ""
    )
    ref = "For more, see Part I, Item 1A. Risk Factors, below.\n" if extra_ref else ""
    return f"{head}Item 1. Business\n{ref}Item 1A.\nRisk Factors\n{body}\nItem 1B.\nUnresolved Staff Comments\nNone."


# --- extraction ---------------------------------------------------------------------------------------------


def test_extraction_skips_the_table_of_contents_and_cross_references():
    sec = extract_risk_factors(doc(P_KEEP, P_OLD))
    assert sec.startswith(P_KEEP) and P_OLD in sec
    assert "Unresolved" not in sec and "Business" not in sec


def test_the_section_ends_at_item_1b_or_item_2():
    t = "Item 1A.\nRisk Factors\n" + P_KEEP + "\nItem 2.\nProperties\nWe lease offices."
    assert extract_risk_factors(t) == P_KEEP


def test_a_missing_section_is_none_and_status_not_found():
    assert extract_risk_factors("nothing here") is None and risk_factor_status("nothing here") == "not_found"


def test_a_10q_that_points_back_to_the_10k_is_a_no_change_status():
    q = (
        "Item 1A.\nRisk Factors\nThere have been no material changes from the risk factors previously disclosed under "
        'the heading "Risk Factors" in the Annual Report on Form 10-K.\nItem 2.\nUnregistered Sales'
    )
    assert risk_factor_status(q) == "no_material_changes"


def test_a_long_section_is_full():
    assert risk_factor_status(doc(*[P_KEEP + f" {i}" for i in range(40)])) == "full"


# --- paragraphs ---------------------------------------------------------------------------------------------


def test_paragraphs_are_rebuilt_across_a_page_break_and_noise_lines_dropped():
    sec = (
        "Our results may fluctuate because of changes in\n41\nTable of Contents\n"
        "membership, pricing and content costs over time.\nShort heading"
    )
    assert paragraphs(sec) == [
        "Our results may fluctuate because of changes in membership, pricing and content costs over time."
    ]


def test_short_lines_are_headings_not_paragraphs():
    assert paragraphs("Risk Factors Related to Our Business") == []


# --- diff ---------------------------------------------------------------------------------------------------


def test_diff_classifies_added_modified_removed_and_unchanged():
    old = "\n".join([P_KEEP, P_OLD, P_GONE])
    new = "\n".join([P_KEEP, P_NEW_VERSION, P_ADDED])
    d = diff_risk_factors(old, new)
    assert d.counts() == {
        "added": 1,
        "modified": 1,
        "removed": 1,
        "unchanged": 1,
        "paragraphs_new": 3,
        "paragraphs_old": 3,
    }
    assert d.of("added")[0].new_text == P_ADDED
    mod = d.of("modified")[0]
    assert mod.old_text == P_OLD and mod.new_text == P_NEW_VERSION and 0.6 <= mod.ratio < 0.97
    assert d.of("removed")[0].old_text == P_GONE


def test_identical_sections_have_no_changes():
    s = "\n".join([P_KEEP, P_OLD])
    assert diff_risk_factors(s, s).changes == ()


def test_a_reflowed_paragraph_is_not_reported_as_a_change():
    old = P_KEEP
    new = P_KEEP.replace(" to deliver", "\nto deliver")  # a line break inside the paragraph
    assert diff_risk_factors(old, new).changes == ()


# --- the diff graph -----------------------------------------------------------------------------------------

MODELS = Models("top", "mid", "low")


def meta(acc, text):
    return {
        "accession": acc,
        "form": "10-K",
        "url": f"https://www.sec.gov/{acc}",
        "text": text,
        "published_at": datetime(2026, 1, 23, 21, tzinfo=UTC),
        "retrieved_at": datetime(2026, 12, 22, tzinfo=UTC),
    }


def state(old_paras=(P_KEEP, P_OLD, P_GONE), new_paras=(P_KEEP, P_NEW_VERSION, P_ADDED)):
    return {"ticker": "NFLX", "new": meta("NEW-1", doc(*new_paras)), "old": meta("OLD-1", doc(*old_paras))}


ADDED = {
    "change": "added",
    "claim": "A new risk about an acquisition that may not close on time was added.",
    "quote": "it may not be completed on the expected timeline",
    "old_quote": "",
    "significance": "high",
}
MODIFIED = {
    "change": "modified",
    "claim": "The growth warning now says membership growth may slow materially.",
    "quote": "may slow materially",
    "old_quote": "may slow, and we expect",
    "significance": "medium",
}
REMOVED = {
    "change": "removed",
    "claim": "A risk about a pending lawsuit over legacy distribution agreements was removed.",
    "quote": "a pending lawsuit over our legacy distribution agreements",
    "old_quote": "",
    "significance": "medium",
}


def run(responses, st=None):
    fake = FakeClient(list(responses))
    return build_diff_graph(fake, MODELS).invoke(st or state())["brief"], fake


def test_each_kind_of_change_is_cited_to_the_right_filing():
    brief, fake = run([{"claims": [ADDED, MODIFIED, REMOVED]}])
    by = {c["change"]: c for c in brief["claims"]}
    assert by["added"]["source_id"] == "NEW-1" and by["added"]["cites"] == "new"
    assert by["modified"]["source_id"] == "NEW-1" and by["modified"]["old_quote"] == "may slow, and we expect"
    assert by["removed"]["source_id"] == "OLD-1" and by["removed"]["cites"] == "old"
    assert brief["counts"]["added"] == 1 and brief["rejected"] == []
    assert "CHANGE 1 (added)" in fake.calls[0]["prompt"] and fake.calls[0]["model"] == "mid"


def test_a_quote_from_the_wrong_filing_is_rejected():
    wrong = {**REMOVED, "quote": P_ADDED[:40]}  # a removed claim must quote the OLD filing
    brief, _ = run([{"claims": [wrong]}])
    assert brief["claims"] == [] and any("verbatim" in p for r in brief["rejected"] for p in r["problems"])


def test_a_modified_claim_needs_a_verifiable_old_quote():
    for bad in ("", "words that were never in the old filing"):
        brief, _ = run([{"claims": [{**MODIFIED, "old_quote": bad}]}])
        assert brief["claims"] == [] and brief["rejected"]


def test_old_quote_is_not_allowed_on_an_added_change():
    brief, _ = run([{"claims": [{**ADDED, "old_quote": "may slow, and we expect"}]}])
    assert brief["claims"] == []


def test_numbers_may_come_from_either_quote_but_must_come_from_one():
    st = state()
    ok = {**MODIFIED, "claim": "It changed from 5 to 7.", "quote": "7 percent", "old_quote": "5 percent"}
    assert [p for p in verify_diff_claim(ok, st) if "numbers" in p] == []
    bad = {**ok, "claim": "It changed from 5 to 9."}
    assert any("numbers" in p for p in verify_diff_claim(bad, st))


def test_every_code_found_change_is_listed_even_if_the_model_describes_only_one():
    brief, _ = run([{"claims": [ADDED]}])
    assert len(brief["claims"]) == 1 and {c["kind"] for c in brief["all_changes"]} == {"added", "modified", "removed"}


def test_significance_is_marked_as_a_model_judgment():
    brief, _ = run([{"claims": [ADDED]}])
    assert brief["claims"][0]["significance_is_model_judgment"] is True


def test_no_model_call_when_the_filings_have_no_differences():
    brief, fake = run([], state((P_KEEP, P_OLD), (P_KEEP, P_OLD)))
    assert fake.calls == [] and brief["claims"] == [] and brief["counts"]["unchanged"] == 2


def test_a_missing_section_is_reported_not_guessed():
    st = state()
    st["old"]["text"] = "an annual report with no recognizable risk factors heading"
    brief, fake = run([], st)
    assert fake.calls == [] and any("not found" in e for e in brief["errors"])
    assert brief["risk_factor_status"]["old"] == "not_found"


def test_a_provider_outage_is_recorded_and_the_brief_still_lists_the_changes():
    brief, _ = run([LLMUnavailable("503")])
    assert brief["claims"] == [] and any("503" in e for e in brief["errors"]) and brief["all_changes"]


def test_changes_no_claim_quotes_from_are_listed_as_undescribed():
    brief, _ = run([{"claims": [ADDED]}])
    kinds = sorted(u["kind"] for u in brief["undescribed"])
    assert kinds == ["modified", "removed"]  # the added paragraph is covered by ADDED's quote


def test_a_removed_change_is_covered_by_a_quote_from_the_old_filing():
    brief, _ = run([{"claims": [ADDED, MODIFIED, REMOVED]}])
    assert brief["undescribed"] == []


# --- batching, word delta and accounting --------------------------------------------------------------------


def test_word_delta_lists_the_words_removed_and_added():
    from equity_agents.diff import word_delta

    removed, added = word_delta(
        "Growth may slow, and we expect pressure.", "Growth may slow materially, and we expect pressure."
    )
    assert removed == [] and added == ["materially"]
    removed, added = word_delta("a fee of $5.8 billion applies", "a fee of $6.1 billion applies")
    assert removed == ["$5.8"] and added == ["$6.1"]
    removed, added = word_delta("the Netflix board is classified", "the Netflix board is not classified")
    assert added == ["not"]


def test_a_modified_change_is_shown_to_the_model_with_its_word_delta():
    brief, fake = run([{"claims": [ADDED, MODIFIED, REMOVED], "skipped": []}])
    prompt = fake.calls[0]["prompt"]
    assert "WORDS ADDED:" in prompt and "WORDS REMOVED:" in prompt


def many_changes(n):
    """A state whose new filing adds n distinct paragraphs, so the code finds n added changes."""
    words = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike".split()
    paras = [
        f"Risk {words[i % 13]} {words[(i + 3) % 13]} {words[(i + 5) % 13]}: the company could face "
        f"{words[(i + 7) % 13]} {words[(i + 9) % 13]} exposure number {i} that is not described anywhere else in this "
        "filing at all."
        for i in range(n)
    ]
    return state(old_paras=(P_KEEP,), new_paras=(P_KEEP, *paras))


def test_changes_are_sent_in_batches_with_unique_numbers():
    from equity_agents.diffbrief import BATCH_SIZE

    st = many_changes(13)
    brief, fake = run([{"claims": [], "skipped": []}] * 3, st)
    assert BATCH_SIZE == 6 and len(fake.calls) == 3
    assert "CHANGE 1 " in fake.calls[0]["prompt"] and "CHANGE 7 " in fake.calls[1]["prompt"]
    assert "CHANGE 13 " in fake.calls[2]["prompt"] and "CHANGE 7 " not in fake.calls[0]["prompt"]


def test_a_batch_that_fails_is_retried_as_two_halves_and_other_batches_are_kept():
    st = many_changes(13)
    paras = state_paras(st)
    good = {**ADDED, "quote": paras[0][:60], "claim": "A new risk was added.", "changes": [1]}
    half = {**ADDED, "quote": paras[7][:60], "claim": "Another risk was added.", "changes": [8]}
    empty = {"claims": [], "skipped": []}
    # batch 1 ok; batch 2 (changes 7-12) fails, then its two halves (7-9, 10-12) succeed; batch 3 ok
    replies = [{"claims": [good], "skipped": []}, "BAD_JSON", {"claims": [half], "skipped": []}, empty, empty]
    brief, fake = run(replies, st)
    assert len(fake.calls) == 5 and len(brief["claims"]) == 2
    assert any("changes 7-12" in e for e in brief["errors"])
    assert "changes 7 to 9" in fake.calls[2]["prompt"] and "changes 10 to 12" in fake.calls[3]["prompt"]


def test_a_half_that_fails_again_is_not_split_further():
    st = many_changes(6)
    brief, fake = run(["BAD_JSON", "BAD_JSON", {"claims": [], "skipped": []}], st)
    assert len(fake.calls) == 3 and len(brief["errors"]) == 2


def test_the_summary_call_uses_the_thinking_level_and_a_generous_output_limit():
    _, fake = run([{"claims": [ADDED], "skipped": []}])
    assert fake.calls[0]["thinking"] == "low"


def state_paras(st):
    from equity_agents.diff import diff_risk_factors, extract_risk_factors

    d = diff_risk_factors(extract_risk_factors(st["old"]["text"]), extract_risk_factors(st["new"]["text"]))
    return [c.new_text for c in d.changes]


def test_skips_carry_their_reason_and_everything_else_is_undescribed():
    st = many_changes(3)
    one = {**ADDED, "quote": state_paras(st)[0][:60], "claim": "A new risk was added.", "changes": [1]}
    skips = [{"change": 2, "reason": "wording_only"}]
    brief, _ = run([{"claims": [one], "skipped": skips}], st)
    acc = brief["accounting"]
    assert acc == {"total": 3, "described": 1, "skipped_by_model": 1, "undescribed": 1}
    assert brief["skipped_by_model"][0]["reason"] == "wording_only" and len(brief["undescribed"]) == 1


def test_a_skip_for_a_change_that_a_claim_covers_is_ignored():
    st = many_changes(2)
    one = {**ADDED, "quote": state_paras(st)[0][:60], "claim": "A new risk was added.", "changes": [1]}
    brief, _ = run([{"claims": [one], "skipped": [{"change": 1, "reason": "wording_only"}]}], st)
    assert brief["accounting"]["described"] == 1 and brief["skipped_by_model"] == []


def test_change_numbers_outside_the_batch_are_dropped():
    st = many_changes(2)
    one = {**ADDED, "quote": state_paras(st)[0][:60], "claim": "A new risk was added.", "changes": [1, 99]}
    brief, _ = run([{"claims": [one], "skipped": [{"change": 77, "reason": "wording_only"}]}], st)
    assert brief["claims"][0]["covers_changes"] == [1] and brief["skipped_by_model"] == []


# --- the faithfulness flag on diff claims -------------------------------------------------------------------


def run_judged(responses, st=None):
    from equity_agents.llm import JudgeModels

    fake = FakeClient(list(responses))
    judge = JudgeModels("gemini-3.5-flash", "gemini-helium")
    return build_diff_graph(fake, MODELS, judge=judge).invoke(st or state())["brief"], fake


def verdicts(*rows):
    return {"verdicts": [{"index": i, "verdict": v, "reason": r} for i, v, r in rows]}


def test_a_flagged_diff_claim_is_kept_and_marked_for_review():
    brief, fake = run_judged(
        [
            {"claims": [ADDED, MODIFIED], "skipped": []},
            verdicts((0, "supported", ""), (1, "partial", "says more than the quotes")),
        ]
    )
    flags = [c["needs_review"] for c in brief["claims"]]
    assert flags == [False, True] and len(brief["claims"]) == 2
    assert brief["faithfulness"]["status"] == "ok" and brief["faithfulness"]["partial"] == 1
    assert brief["models"]["judge"] == "gemini-3.5-flash"


def test_the_judge_sees_both_quotes_for_a_modified_claim():
    _, fake = run_judged([{"claims": [MODIFIED], "skipped": []}, verdicts((0, "supported", ""))])
    judge_prompt = fake.calls[1]["prompt"]
    assert '"old_quote": "may slow, and we expect"' in judge_prompt and "old_context" in judge_prompt


def test_no_judge_means_no_flag_and_no_extra_call():
    brief, fake = run([{"claims": [ADDED], "skipped": []}])
    assert len(fake.calls) == 1 and brief["faithfulness"]["status"].startswith("skipped")
    assert brief["claims"][0]["needs_review"] is False and brief["claims"][0]["faithfulness"] is None


def test_a_judge_outage_keeps_every_claim():
    brief, _ = run_judged([{"claims": [ADDED], "skipped": []}, LLMUnavailable("503")])
    assert len(brief["claims"]) == 1 and brief["faithfulness"]["status"].startswith("failed")


def test_up_to_sixty_changes_are_sent_in_batches_and_the_rest_are_listed_as_undescribed():
    from equity_agents.diffbrief import MAX_CHANGES_SENT

    brief, fake = run([{"claims": [], "skipped": []}] * 10, many_changes(MAX_CHANGES_SENT + 3))
    assert MAX_CHANGES_SENT == 60 and len(fake.calls) == 10 and brief["changes_sent_to_model"] == 60
    assert brief["accounting"]["total"] == 63 and brief["accounting"]["undescribed"] == 63
