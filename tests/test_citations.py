from datetime import UTC, datetime

from equity_agents.citations import (
    INFERENCE,
    SOURCED,
    Claim,
    normalize_whitespace,
    numbers_in,
    partition,
    verify_claim,
)

PUB = datetime(2026, 12, 17, 21, 5, tzinfo=UTC)
RET = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

SOURCE = (
    "Preliminary fourth quarter revenue is expected to be approximately\n"
    "$288 million, below the guidance range of $297 million to $305 million."
)


def sourced(**over):
    base = dict(
        claim="Revenue was about $288 million, below guidance",
        kind=SOURCED,
        source_id="0000876167-26-000145",
        source_url="https://www.sec.gov/Archives/edgar/data/876167/x.htm",
        section="Item 2.02",
        quote="approximately $288 million, below the guidance range",
        published_at=PUB,
        retrieved_at=RET,
    )
    base.update(over)
    return Claim(**base)


def test_valid_sourced_claim_passes():
    assert verify_claim(sourced(), SOURCE)


def test_quote_matches_across_line_breaks_and_nbsp():
    assert verify_claim(sourced(quote="approximately\xa0$288 million"), SOURCE)


def test_quote_not_in_source_fails():
    r = verify_claim(sourced(quote="revenue of $290 million"), SOURCE)
    assert not r
    assert any("verbatim" in p for p in r.problems)


def test_verbatim_is_case_sensitive():
    assert not verify_claim(sourced(quote="APPROXIMATELY $288 million"), SOURCE)


def test_number_in_claim_must_be_in_quote():
    r = verify_claim(sourced(claim="Revenue was $300 million, below guidance"), SOURCE)
    assert not r
    assert any("numbers" in p for p in r.problems)


def test_number_formatting_is_canonical():
    assert numbers_in("1,200 and 1200.") == {"1200"}


def test_sourced_requires_quote_and_ids():
    r = verify_claim(sourced(quote="", source_id="", source_url=""), SOURCE)
    assert not r
    assert len(r.problems) >= 3


def test_missing_source_text_fails_not_passes():
    r = verify_claim(sourced(), None)
    assert not r


def test_published_after_retrieved_fails():
    assert not verify_claim(sourced(published_at=RET, retrieved_at=PUB), SOURCE)


def test_missing_timestamps_fail():
    assert not verify_claim(sourced(published_at=None), SOURCE)


def test_inference_needs_no_quote_but_may_not_carry_one():
    ok = Claim(claim="Guidance language looks more cautious", kind=INFERENCE)
    assert verify_claim(ok, None)
    posing = Claim(claim="Guidance looks cautious", kind=INFERENCE, quote="below the guidance range")
    assert not verify_claim(posing, SOURCE)


def test_unknown_kind_fails():
    assert not verify_claim(Claim(claim="x", kind="fact"), SOURCE)


def test_empty_claim_fails():
    assert not verify_claim(Claim(claim="  ", kind=INFERENCE), None)


def test_partition_never_silently_keeps_a_bad_claim():
    good, bad = sourced(), sourced(quote="not in the source at all")
    kept, rejected = partition([good, bad], {good.source_id: SOURCE})
    assert kept == [good]
    assert [c for c, _ in rejected] == [bad]
    assert rejected[0][1].problems


def test_normalize_whitespace_only_touches_whitespace():
    assert normalize_whitespace("a\n\t b\xa0 c") == "a b c"
    assert normalize_whitespace("It’s") == "It’s"


def test_period_labels_like_q4_and_fy27_are_not_figures():
    assert numbers_in("Q4 and FY27 and H1 revenue was $288 million") == {"288"}
    assert numbers_in("Revenue was $11,510 million in Q3'25 and $12,874 million in Q3\u201926") == {"11510", "12874"}


def test_a_claim_may_say_q4_without_q4_being_in_the_quote():
    assert verify_claim(sourced(claim="Q4 revenue was about $288 million"), SOURCE)


def test_real_figures_next_to_labels_are_still_checked():
    assert numbers_in("fiscal 2027 revenue of $1,080 million") == {"2027", "1,080".replace(",", "")}


def test_a_two_digit_year_label_is_not_a_figure_but_a_full_date_still_is():
    quote = "Revenues | $12,874,176 | $12,559,938"
    label = sourced(claim="Revenue was $12,874,176 thousand in Q3'26", quote=quote)
    assert verify_claim(label, "x\n" + quote + "\ny").ok
    dated = sourced(claim="Revenue was $12,874,176 thousand for the quarter ended September 30, 2026", quote=quote)
    result = verify_claim(dated, "x\n" + quote + "\ny")
    assert not result.ok and "numbers in the claim are not in the quote" in result.problems[0]
