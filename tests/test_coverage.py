from datetime import UTC, datetime

from fakes import FakeClient

from equity_agents.brief import build_filings_graph
from equity_agents.citations import Claim
from equity_agents.coverage import MAX_DOC_CHARS, MAX_ROWS, table_rows, uncovered_rows
from equity_agents.llm import Models

PUB = datetime(2026, 10, 28, 10, tzinfo=UTC)
RET = datetime(2026, 10, 29, 9, tzinfo=UTC)
REV_ROW = "Revenue | Quarterly Results YTD (3) Results | 104,615,483 236,510,516 | 79,318,746 N.A. | * | 31.9 N.A."
OP_ROW = "Operating Profit | Quarterly Results YTD (3) Results | 83,333,818 181,486,709 | 60,542,608 N.A | * | 37.6"
TEXT = f"""Preliminary Results of Operations
Classification (unit : in millions of Won or %) | Current Period | Previous Period | Changes (%)

{REV_ROW}

{OP_ROW}

Headcount | 30,000 | 29,000 | 3.4
Date of provision | October 28, 2026 | Seoul
"""


def claim(quote, kind="sourced", text="x"):
    return Claim(text, kind, "a", "u", "", quote, PUB, RET)


def test_only_headline_rows_with_two_numeric_cells_are_candidates():
    rows = table_rows(TEXT)
    assert rows == [REV_ROW, OP_ROW]  # headcount is not a headline label; the header row has no figures


def test_a_row_is_covered_by_a_quote_of_the_whole_row():
    assert uncovered_rows(TEXT, [claim(REV_ROW)]) == [OP_ROW]


def test_a_row_is_covered_when_the_quote_carries_its_leading_figures():
    c = claim("Operating Profit | 83,333,818 181,486,709 | 60,542,608")
    assert uncovered_rows(TEXT, [claim(REV_ROW), c]) == []


def test_everything_is_uncovered_with_no_claims_and_inferences_never_cover():
    assert uncovered_rows(TEXT, []) == [REV_ROW, OP_ROW]
    assert uncovered_rows(TEXT, [claim("", "inference")]) == [REV_ROW, OP_ROW]


def test_long_documents_are_skipped_and_the_request_is_capped():
    assert uncovered_rows(TEXT + "x" * MAX_DOC_CHARS, []) == []
    many = "\n".join(f"Revenue line {i} | {i}00 | {i}11" for i in range(40))
    assert len(uncovered_rows(many, [])) == MAX_ROWS


def test_duplicate_rows_are_requested_once():
    assert uncovered_rows(REV_ROW + "\n" + REV_ROW, []) == [REV_ROW]


# --- in the graph -------------------------------------------------------------------------------------------

MODELS = Models("top", "mid", "low")


def state(text=TEXT):
    return {
        "ticker": "SKHY",
        "accession": "0001193125-26-434994",
        "form": "6-K",
        "source_url": "https://www.sec.gov/x",
        "text": text,
        "published_at": PUB,
        "retrieved_at": RET,
    }


def reply(*quotes):
    claims = [{"kind": "sourced", "claim": f"claim for {q[:12]}", "section": "", "quote": q} for q in quotes]
    return {"claims": claims, "guidance": {"items": []}}


def test_an_uncovered_headline_row_triggers_one_targeted_call_and_its_claim_is_kept():
    fake = FakeClient([reply(OP_ROW), reply(REV_ROW)])
    out = build_filings_graph(fake, MODELS, n_runs=1).invoke(state())["brief"]
    assert len(fake.calls) == 2
    assert "ROW 1: " + REV_ROW in fake.calls[1]["prompt"] and "ROW 2:" not in fake.calls[1]["prompt"]
    assert {c["quote"] for c in out["claims"]} == {OP_ROW, REV_ROW}
    assert out["coverage"]["uncovered_before"] == 1 and out["coverage"]["claims_added"] == 1


def test_no_extra_call_when_every_headline_row_is_already_covered():
    fake = FakeClient([reply(REV_ROW, OP_ROW)])
    out = build_filings_graph(fake, MODELS, n_runs=1).invoke(state())["brief"]
    assert len(fake.calls) == 1 and out["coverage"] == {}  # the coverage step is never entered


def test_the_coverage_call_happens_at_most_once_even_if_the_row_stays_uncovered():
    fake = FakeClient([reply(OP_ROW), reply()])  # the targeted call returns nothing
    out = build_filings_graph(fake, MODELS, n_runs=1).invoke(state())["brief"]
    assert len(fake.calls) == 2 and out["coverage"]["claims_added"] == 0


def test_a_coverage_claim_with_a_bad_quote_is_rejected_by_the_verifier():
    fake = FakeClient([reply(OP_ROW), reply("Revenue | 999 | 888"), reply()])  # third response is the repair call
    out = build_filings_graph(fake, MODELS, n_runs=1).invoke(state())["brief"]
    assert {c["quote"] for c in out["claims"]} == {OP_ROW}
    assert out["rejected"] or out["rejected_first_pass"]


def test_the_check_can_be_switched_off():
    fake = FakeClient([reply(OP_ROW)])
    out = build_filings_graph(fake, MODELS, n_runs=1, coverage_check=False).invoke(state())["brief"]
    assert len(fake.calls) == 1 and out["coverage"] == {}


def test_a_bare_income_label_such_as_a_tax_provision_is_not_a_headline_row():
    assert table_rows("Provision for income taxes | 10 | 20") == []
    assert table_rows("Net income | 10 | 20") == ["Net income | 10 | 20"]
