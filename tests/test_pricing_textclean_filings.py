from datetime import UTC, date, datetime, timedelta

import pytest

from equity_agents.edgar import Filing
from equity_agents.filings import find_exhibit, load_filing_text, pick_document
from equity_agents.pricing import (
    BudgetExceeded,
    BudgetGuard,
    UnknownModelPrice,
    cost_usd,
    price_is_unverified,
    rate_for,
)
from equity_agents.store import RawStore
from equity_agents.textclean import html_to_text

# --- pricing ------------------------------------------------------------------------------------------------


def test_cost_arithmetic():
    # 1M in at $0.30 and 1M out at $2.50 on the lite tier
    assert cost_usd("gemini-3.5-flash-lite", 1_000_000, 1_000_000) == pytest.approx(2.80)


def test_the_judge_model_is_priced_but_flagged_as_an_assumed_rate():
    # Without a price the judge is skipped; with an unconfirmed one every cost line must still say "estimate".
    assert cost_usd("gemini-3.6-flash", 1_000_000, 1_000_000) == pytest.approx(10.50)
    assert price_is_unverified("gemini-3.6-flash") and price_is_unverified("gemini-3.5-flash")
    assert not price_is_unverified("gemini-3.8-flash")


def test_announced_price_change_applies_from_its_date():
    assert rate_for("gemini-3.8-flash", date(2026, 12, 31)).input_per_m == 0.75
    assert rate_for("gemini-3.8-flash", date(2027, 1, 1)).input_per_m == 1.50
    assert rate_for("gemini-3.8-flash", date(2027, 1, 1)).output_per_m == 7.50


def test_unknown_model_is_refused_not_priced_at_zero():
    with pytest.raises(UnknownModelPrice):
        rate_for("gemini-mystery")


def test_guard_blocks_a_call_that_could_pass_the_cap():
    g = BudgetGuard(0.01, today=date(2026, 12, 22))
    with pytest.raises(BudgetExceeded):
        g.check("gemini-4-carbon", 100_000, 8192)


def test_guard_tracks_spend_and_the_remaining_budget():
    g = BudgetGuard(1.0, today=date(2026, 12, 22))
    g.check("gemini-3.5-flash-lite", 1000, 1000)
    g.record("gemini-3.5-flash-lite", 1_000_000, 0)
    assert g.spent_usd == pytest.approx(0.30) and g.remaining_usd == pytest.approx(0.70)


def test_guard_rejects_a_nonpositive_cap():
    with pytest.raises(ValueError):
        BudgetGuard(0)


# --- text cleaning ------------------------------------------------------------------------------------------

HTML = """<html><head><title>x</title><style>p{}</style></head><body>
<div style="display:none">hidden xbrl block</div>
<p>Revenue was “about” $288&nbsp;million – below guidance.</p>
<table><tr><td>Revenue</td><td>288.0</td></tr></table>
<script>alert(1)</script></body></html>"""


def test_html_to_text_drops_hidden_script_and_head():
    t = html_to_text(HTML)
    assert "hidden xbrl" not in t and "alert" not in t and "title" not in t.lower().split()


def test_typography_is_normalized_once():
    t = html_to_text(HTML)
    assert 'Revenue was "about" $288 million - below guidance.' in t


def test_table_cells_stay_readable():
    t = html_to_text(HTML)
    assert "Revenue" in t and "288.0" in t


# --- filings ------------------------------------------------------------------------------------------------

ACC = "0000876167-26-000145"
NAMES = ["prgs-20261217.htm", "exhibit991-q42026earningsp.htm", "R1.htm", "report.css", "logo.jpg"]


def filing(form="8-K"):
    return Filing(
        876167, ACC, form, "2026-12-17", datetime(2026, 12, 17, 21, 6, tzinfo=UTC), "prgs-20261217.htm", "2.02,9.01"
    )


def test_find_exhibit_picks_the_press_release():
    assert find_exhibit(NAMES) == "exhibit991-q42026earningsp.htm"
    assert find_exhibit(["a.htm", "ex-99.1.htm"]) == "ex-99.1.htm"
    assert find_exhibit(["a.htm", "R1.htm", "exhibit31.htm"]) is None


def test_8k_prefers_the_exhibit_but_10q_uses_the_primary_document():
    assert pick_document(filing("8-K"), NAMES) == "exhibit991-q42026earningsp.htm"
    assert pick_document(filing("10-Q"), NAMES) == "prgs-20261217.htm"
    assert pick_document(filing("8-K"), ["prgs-20261217.htm"]) == "prgs-20261217.htm"


class StubHttp:
    def __init__(self):
        self.requests = []

    def get_json(self, url):
        self.requests.append(url)
        return {"directory": {"item": [{"name": n} for n in NAMES]}}

    def get_bytes(self, url):
        self.requests.append(url)
        return b"<html><body><p>Revenue was $288 million.</p></body></html>"


def test_load_stores_html_and_text_and_stamps_the_acceptance_time(tmp_path):
    store, http = RawStore(tmp_path), StubHttp()
    now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    ft = load_filing_text(http, store, filing(), now=now)
    assert ft.text == "Revenue was $288 million."
    assert ft.doc_name == "exhibit991-q42026earningsp.htm"
    assert ft.published_at == filing().accepted_at and ft.retrieved_at == now
    assert http.requests[-1].endswith("/000087616726000145/exhibit991-q42026earningsp.htm")
    assert list((tmp_path / "filing_html").rglob("*.bin")) and list((tmp_path / "filing_text").rglob("*.bin"))


def test_second_load_comes_from_the_store_with_no_request(tmp_path):
    store, http = RawStore(tmp_path), StubHttp()
    first = load_filing_text(http, store, filing(), now=datetime(2026, 12, 18, 9, tzinfo=UTC))
    n = len(http.requests)
    again = load_filing_text(http, store, filing(), now=datetime(2026, 12, 18, 9, tzinfo=UTC) + timedelta(days=1))
    assert len(http.requests) == n
    assert again.text == first.text and again.doc_name == first.doc_name


TABLE = """<table>
<tr><td>Diluted (loss) earnings per share</td><td>~ $(0.74)</td><td>~ $1.37</td></tr>
<tr><td>Operating margin</td><td>~ 12</td><td>%</td><td>13</td><td>%</td></tr>
<tr><td>Net</td><td>$</td><td>(5</td><td>)</td></tr>
<tr><td></td><td></td></tr>
</table>"""


def test_table_rows_become_one_line_with_cells_joined():
    t = html_to_text(TABLE)
    assert "Diluted (loss) earnings per share | ~ $(0.74) | ~ $1.37" in t


def test_symbol_only_cells_attach_to_the_neighbouring_number():
    t = html_to_text(TABLE)
    assert "Operating margin | ~ 12% | 13%" in t
    assert "Net | $(5)" in t


def test_empty_rows_leave_no_stray_separators():
    assert " |  | " not in html_to_text(TABLE) and "| |" not in html_to_text(TABLE)


def test_a_stale_stored_text_is_recleaned_from_the_stored_html_as_a_new_version(tmp_path):
    store, http = RawStore(tmp_path), StubHttp()
    now = datetime(2026, 12, 18, 9, tzinfo=UTC)
    load_filing_text(http, store, filing(), now=now)
    # Simulate an older cleaner having produced different text for the same stored HTML.
    stale = "OLD CLEANER OUTPUT"
    store.put(
        "filing_text",
        f"{ACC}/exhibit991-q42026earningsp.htm",
        stale.encode(),
        url="u",
        published_at=filing().accepted_at,
        retrieved_at=now + timedelta(hours=1),
    )
    n = len(http.requests)
    ft = load_filing_text(http, store, filing(), now=now + timedelta(days=1))
    assert ft.text == "Revenue was $288 million." and len(http.requests) == n
    versions = store.versions("filing_text", f"{ACC}/exhibit991-q42026earningsp.htm")
    assert [v.read_text() for v in versions][-2:] == [stale, "Revenue was $288 million."]


def test_find_exhibit_handles_filing_agent_naming_styles():
    assert find_exhibit(["ef20084028_6k.htm", "ef20084028_ex99-1.htm"]) == "ef20084028_ex99-1.htm"
    assert find_exhibit(["d135553d6k.htm", "d135553dex991.htm"]) == "d135553dex991.htm"
    assert find_exhibit(["x_6k.htm", "x_ex99-3.htm", "x_ex99-2.htm", "x_ex99-1.htm"]) == "x_ex99-1.htm"


def test_a_6k_without_an_exhibit_falls_back_to_the_primary_document():
    f = Filing(1, "0001-26-1", "6-K", "2026-10-28", datetime(2026, 10, 28, 10, tzinfo=UTC), "d183583d6k.htm", "")
    assert pick_document(f, ["d183583d6k.htm", "R1.htm"]) == "d183583d6k.htm"


def test_line_breaks_inside_a_cell_do_not_split_the_row():
    html = "<table><tr><td>Revenue</td><td>Quarterly\n   Results\nYTD</td><td>104,615,483</td></tr></table>"
    assert "Revenue | Quarterly Results YTD | 104,615,483" in html_to_text(html)


def test_a_reply_that_fails_to_parse_is_still_billed_to_the_budget():
    from datetime import date

    from equity_agents.llm import BudgetedClient, LLMOutputError, Usage
    from equity_agents.pricing import BudgetGuard

    class Truncated:
        def generate_json(self, **kw):
            raise LLMOutputError("cut off", Usage(10_000, 8_000))

    guard = BudgetGuard(5.0, today=date(2026, 12, 23))
    client = BudgetedClient(Truncated(), guard)
    try:
        client.generate_json(model="gemini-3.8-flash", system="s", prompt="p", schema={})
    except LLMOutputError:
        pass
    assert guard.spent_usd > 0 and guard.calls == 1 and client.log[0].output_tokens == 8_000


def test_a_reservation_stops_a_second_parallel_call_that_would_pass_the_cap():
    from equity_agents.pricing import BudgetExceeded, BudgetGuard

    g = BudgetGuard(0.01, today=date(2026, 12, 23))
    worst = g.check("gemini-3.8-flash", 1000, 1500, reserve=True)  # about $0.0064 held
    with pytest.raises(BudgetExceeded, match="in flight"):
        g.check("gemini-3.8-flash", 1000, 1500, reserve=True)
    g.release(worst)
    g.check("gemini-3.8-flash", 1000, 1500, reserve=True)  # fits again once the first call settled


def test_a_failed_call_releases_its_reservation():
    from equity_agents.llm import BudgetedClient, LLMUnavailable
    from equity_agents.pricing import BudgetGuard

    class Down:
        def generate_json(self, **kw):
            raise LLMUnavailable("503")

    g = BudgetGuard(1.0, today=date(2026, 12, 23))
    client = BudgetedClient(Down(), g)
    with pytest.raises(LLMUnavailable):
        client.generate_json(model="gemini-3.8-flash", system="s", prompt="p", schema={})
    assert g._reserved == 0.0 and g.calls == 0 and g.spent_usd == 0.0


def test_parallel_calls_never_overspend_the_cap():
    import threading

    from equity_agents.llm import BudgetedClient, LLMResult, Usage
    from equity_agents.pricing import BudgetExceeded, BudgetGuard

    class Slow:
        def generate_json(self, **kw):
            import time

            time.sleep(0.01)
            return LLMResult(data={}, text="{}", usage=Usage(1000, 1000), model=kw["model"])

    g = BudgetGuard(0.03, today=date(2026, 12, 23))
    client = BudgetedClient(Slow(), g)
    done, refused = [], []

    def work():
        try:
            client.generate_json(model="gemini-3.8-flash", system="s", prompt="p", schema={}, max_output_tokens=2000)
            done.append(1)
        except BudgetExceeded:
            refused.append(1)

    threads = [threading.Thread(target=work) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert refused and g.spent_usd <= g.cap_usd and g._reserved == 0.0 and len(done) + len(refused) == 12
