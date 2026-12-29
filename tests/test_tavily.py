"""The Tavily client: what it asks for, what it keeps, and that a failure never leaks the key."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from equity_agents import tavily
from equity_agents.tavily import (
    MAX_SNIPPET_CHARS,
    SEARCH_DOMAINS,
    TavilyError,
    TavilyRefused,
    parse_published,
    real_post,
    request_body,
    search_news,
    source_kind,
    to_item,
)


def raw(url="https://www.example.com/a", title="Delta opens a hub", content="Delta Air Lines opened a hub.", **kw):
    return {
        "url": url,
        "title": title,
        "content": content,
        "score": 0.9,
        "published_date": "Mon, 28 Dec 2026 14:30:00 GMT",
        **kw,
    }


def test_the_request_asks_for_news_only_with_no_answer_and_no_page_text():
    body = request_body("Delta Air Lines (DAL) company news", 30)
    assert body["topic"] == "news" and body["search_depth"] == "basic"
    assert body["include_answer"] is False and body["include_raw_content"] is False
    assert body["include_images"] is False
    assert body["time_range"] == "month"
    assert "exclude_domains" not in body and "include_domains" not in body
    assert request_body("q", 30, include_domains=("reuters.com",))["include_domains"] == ["reuters.com"]
    assert request_body("q", 5)["time_range"] == "week" and request_body("q", 1)["time_range"] == "day"


def test_a_result_becomes_an_item_with_a_stable_id_domain_and_utc_date():
    it = to_item(raw())
    assert it.domain == "example.com"
    assert it.published_at == datetime(2026, 12, 28, 14, 30, tzinfo=UTC)
    assert it.source_id == to_item(raw()).source_id != to_item(raw(url="https://example.com/b")).source_id
    assert it.text == "Delta opens a hub\nDelta Air Lines opened a hub."


def test_the_snippet_is_cut_to_a_short_length_and_never_extended():
    assert len(to_item(raw(content="x" * 5000)).snippet) == MAX_SNIPPET_CHARS


@pytest.mark.parametrize(
    "bad", [raw(url="javascript:alert(1)"), raw(url=""), raw(title=""), raw(content=" "), {"url": "https://a.com"}]
)
def test_a_result_missing_its_url_headline_or_snippet_is_dropped(bad):
    assert to_item(bad) is None


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("Mon, 28 Dec 2026 14:30:00 GMT", True),
        ("2026-12-28T14:30:00Z", True),
        ("2026-12-28", True),
        ("soon", False),
        (None, False),
        ("", False),
        (20261228, False),
    ],
)
def test_published_dates_parse_or_are_none(value, ok):
    d = parse_published(value)
    assert (d is not None) is ok
    if d:
        assert d.tzinfo is not None


def test_search_returns_items_and_skips_malformed_entries():
    items = search_news(lambda body: {"results": [raw(), "junk", {"url": "x"}, raw(url="https://b.com/x")]}, "q")
    assert [i.domain for i in items] == ["example.com", "b.com"]


def test_a_reply_without_results_is_an_error():
    with pytest.raises(TavilyError, match="no results list"):
        search_news(lambda body: {"detail": "x"}, "q")


class Resp:
    def __init__(self, status, payload=None):
        self.status_code, self._payload = status, payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def post_with(monkeypatch, *responses):
    queue = list(responses)
    calls = []

    def fake(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        nxt = queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr(httpx, "post", fake)
    return calls


def test_the_key_goes_in_a_bearer_header_and_not_in_the_body(monkeypatch):
    calls = post_with(monkeypatch, Resp(200, {"results": []}))
    real_post("tvly-SECRET")({"query": "q"})
    assert calls[0]["url"] == tavily.TAVILY_URL
    assert calls[0]["headers"] == {"Authorization": "Bearer tvly-SECRET"}
    assert "tvly-SECRET" not in str(calls[0]["json"])


@pytest.mark.parametrize("status", [429, 432, 433])
def test_a_quota_refusal_stops_and_is_not_retried(monkeypatch, status):
    calls = post_with(monkeypatch, Resp(status), Resp(200, {"results": []}))
    with pytest.raises(TavilyRefused):
        real_post("k", pause_s=0)({"query": "q"})
    assert len(calls) == 1


def test_a_server_error_is_retried_once_then_succeeds(monkeypatch):
    calls = post_with(monkeypatch, Resp(503), Resp(200, {"results": [raw()]}))
    assert real_post("k", pause_s=0)({"query": "q"})["results"]
    assert len(calls) == 2


def test_a_client_error_is_not_retried(monkeypatch):
    calls = post_with(monkeypatch, Resp(401), Resp(200, {"results": []}))
    with pytest.raises(TavilyError, match="HTTP 401"):
        real_post("k", pause_s=0)({"query": "q"})
    assert len(calls) == 1


def test_an_error_message_carries_the_exception_type_never_the_request(monkeypatch):
    post_with(
        monkeypatch,
        httpx.ConnectError("POST https://api.tavily.com/search Bearer tvly-SECRET failed"),
        httpx.ConnectError("again tvly-SECRET"),
    )
    with pytest.raises(TavilyError) as exc:
        real_post("tvly-SECRET", pause_s=0)({"query": "q"})
    assert "tvly-SECRET" not in str(exc.value) and "ConnectError" in str(exc.value)


def test_a_reply_that_is_not_json_is_an_error(monkeypatch):
    post_with(monkeypatch, Resp(200, None))
    with pytest.raises(TavilyError, match="not JSON"):
        real_post("k")({"query": "q"})


def test_the_search_is_restricted_to_whole_domains_on_the_owners_list():
    assert set(SEARCH_DOMAINS) == {
        "finance.yahoo.com",
        "reuters.com",
        "finviz.com",
        "prnewswire.com",
        "businesswire.com",
        "morningstar.com",
    }


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://www.reuters.com/business/x", "allowlist"),
        ("https://finance.yahoo.com/news/x", "allowlist"),
        ("https://www.google.com/finance/quote/DAL:NYSE", None),  # probed 2026-12-29: no articles, so not on the list
        ("https://finviz.com/news/123/delta-hub", "allowlist"),
        ("https://finviz.com/quote.ashx?t=DAL", None),
        ("https://www.morningstar.com/news/business-wire/20261209238987/x", "allowlist"),
        ("https://www.morningstar.com/stocks/xnys/dal/quote", None),
        ("https://www.morningstar.com/stocks/xnys/dal/news", None),
        ("https://global.morningstar.com/en-gb/investments/stocks/0P00008O9A/quote", None),
        ("https://ir.cbrands.com/x", "investor relations"),
        ("https://news.yahoo.com/x", None),
        ("https://www.google.com/search?q=x", None),
        ("https://reuters.com.evil.com/x", None),
        ("https://evilreuters.com/x", None),
        ("not a url", None),
    ],
)
def test_source_kind(url, kind):
    assert source_kind(url) == kind
