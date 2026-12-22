import httpx
import pytest

from equity_agents.edgar import (
    DOMESTIC_FORMS,
    FOREIGN_FORMS,
    EdgarClient,
    EdgarConfigError,
    RateLimiter,
    forms_for,
    parse_filings,
    validate_user_agent,
)

SUBMISSIONS = {
    "cik": "876167",
    "filings": {
        "recent": {
            "accessionNumber": ["0000876167-26-000145", "0000876167-26-000100", "0000876167-26-000090"],
            "form": ["8-K", "10-Q", "4"],
            "filingDate": ["2026-12-17", "2026-10-07", "2026-09-01"],
            "acceptanceDateTime": [
                "2026-12-17T21:05:12.000Z",
                "2026-10-07T20:30:00.000Z",
                "2026-09-01T12:00:00.000Z",
            ],
            "primaryDocument": ["prgs-20261217.htm", "prgs-20260831.htm", "form4.xml"],
            "items": ["2.02,9.01", "", ""],
        }
    },
}

FOREIGN = {
    "cik": 1639920,
    "filings": {
        "recent": {
            "accessionNumber": ["a-1", "a-2"],
            "form": ["20-F", "6-K"],
            "filingDate": ["2026-02-10", "2026-11-04"],
            "acceptanceDateTime": ["2026-02-10T11:00:00.000Z", "2026-11-04T11:30:00.000Z"],
            "primaryDocument": ["f.htm", "k.htm"],
        }
    },
}


def test_user_agent_accepts_name_and_contact():
    assert validate_user_agent("Test Person test.person@university.edu")


@pytest.mark.parametrize(
    "bad", [None, "", "justaname", "noemail here", "Name name@example.com", "Your Name your-email@x.org"]
)
def test_user_agent_rejects_missing_or_placeholder(bad):
    with pytest.raises(EdgarConfigError):
        validate_user_agent(bad)


def test_parse_filings_keeps_domestic_forms_and_orders_newest_first():
    filings = parse_filings(SUBMISSIONS, DOMESTIC_FORMS)
    assert [f.form for f in filings] == ["8-K", "10-Q"]
    first = filings[0]
    assert first.accepted_at.isoformat() == "2026-12-17T21:05:12+00:00"
    assert first.items == "2.02,9.01"
    assert first.url == "https://www.sec.gov/Archives/edgar/data/876167/000087616726000145/prgs-20261217.htm"


def test_parse_filings_handles_foreign_forms_without_an_items_column():
    filings = parse_filings(FOREIGN, FOREIGN_FORMS)
    assert [f.form for f in filings] == ["6-K", "20-F"]
    assert filings[0].items == ""


def test_forms_for_family():
    assert forms_for("domestic") == DOMESTIC_FORMS
    assert forms_for("foreign") == FOREIGN_FORMS
    with pytest.raises(ValueError):
        forms_for("other")


def test_rate_limiter_spaces_calls():
    now = [0.0]
    slept: list[float] = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    lim = RateLimiter(rate=10, clock=lambda: now[0], sleep=sleep)
    for _ in range(5):
        lim.wait()
    assert slept == pytest.approx([0.1] * 4)


def client(handler, **kw):
    return EdgarClient(
        "Test Person test.person@university.edu",
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(rate=1000),
        **kw,
    )


def test_every_request_carries_the_user_agent():
    seen = []

    def handler(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, json=SUBMISSIONS)

    with client(handler) as c:
        filings = c.filings(876167, DOMESTIC_FORMS)
    assert seen == ["Test Person test.person@university.edu"]
    assert len(filings) == 2


def test_cik_is_zero_padded_in_the_submissions_url():
    urls = []

    def handler(request):
        urls.append(str(request.url))
        return httpx.Response(200, json=SUBMISSIONS)

    with client(handler) as c:
        c.submissions(876167)
    assert urls == ["https://data.sec.gov/submissions/CIK0000876167.json"]


def test_ticker_map_uppercases_and_ints():
    payload = {"0": {"cik_str": 1065280, "ticker": "nflx", "title": "NETFLIX INC"}}
    with client(lambda r: httpx.Response(200, json=payload)) as c:
        assert c.ticker_map() == {"NFLX": 1065280}


def test_retries_on_429_then_succeeds(monkeypatch):
    monkeypatch.setattr("equity_agents.edgar.time.sleep", lambda s: None)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, json={"ok": 1})

    with client(handler) as c:
        assert c.get_json("https://data.sec.gov/x") == {"ok": 1}
    assert calls["n"] == 3


def test_http_error_raises():
    with client(lambda r: httpx.Response(404)) as c, pytest.raises(httpx.HTTPStatusError):
        c.get_json("https://data.sec.gov/x")


def test_client_refuses_to_start_without_a_user_agent(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(EdgarConfigError):
        EdgarClient()
