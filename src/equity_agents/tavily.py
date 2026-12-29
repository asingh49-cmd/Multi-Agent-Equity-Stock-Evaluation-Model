"""Tavily news search, as plain data (SPEC.md sections 4 and 5).

What this module does: one ``POST /search`` per company, topic ``news``, basic depth, and nothing else. It never asks
Tavily for its own generated ``answer`` (that is an unverifiable model summary), never asks for raw page text (SPEC:
news is stored as URL, headline, timestamp and a short snippet only), and keeps the snippet exactly as returned so a
quote can later be checked against it character for character.

The API key is read from the environment by the caller, sent as a bearer header, and never printed or stored. An error
message built from a failed request carries the exception type or the HTTP status only, because a library's own message
can include the request.

Facts about the API are from Tavily's docs, read 2026-12-29 (docs/data_sources.md): the free plan is 1,000 credits a
month, a basic search costs 1 credit, and 100 requests per minute.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

TAVILY_URL = "https://api.tavily.com/search"
MAX_RESULTS = 20  # the API maximum; a basic search is 1 credit whatever the count, and most results are filtered out
MAX_SNIPPET_CHARS = 1200  # a short snippet, not the article (SPEC section 5 rule 4)

# Where a note may come from (decided 2026-12-29): an allowlist, not a blocklist. A host matches if it is the domain or
# a subdomain of it, and if a path prefix is given the URL path must start with it. Investor-relations sites have a
# different domain for every company, so they are recognised by the host's first label instead (see IR_HOST).
ALLOWED_SOURCES: tuple[tuple[str, str | None], ...] = (
    ("finance.yahoo.com", None),
    ("reuters.com", None),
    ("finviz.com", "/news/"),  # its /quote.ashx pages are quote pages; /news/<id>/<slug> are article copies
    ("prnewswire.com", None),
    ("businesswire.com", None),
    ("morningstar.com", "/news/"),  # /news/<wire>/... are wire copies; /stocks/... and /quote pages are hubs
)
# Not on the list although the owner suggested it: Google Finance. A live probe on 2026-12-29 (searching google.com for
# two companies) returned Google News topic pages, Google Play apps, Colab, Maps and quote pages for unrelated
# companies: no articles. See docs/eval_log.md.
# Domains handed to Tavily's include_domains.
SEARCH_DOMAINS = tuple(dict.fromkeys(host for host, _ in ALLOWED_SOURCES))
# ir.example.com, investors.example.com, investor.example.com, investorrelations.example.com. A pattern, not a check
# that the site belongs to the company in the story: the headline or snippet must still name the company.
IR_HOST = re.compile(r"^(?:ir|investor|investors|investorrelations)\.")
REFUSED_STATUSES = (429, 432, 433)  # rate limit, plan limit, pay-as-you-go limit: stop, do not retry


class TavilyError(RuntimeError):
    pass


class TavilyRefused(TavilyError):
    """Tavily refused for a quota or rate reason. Stop the run; retrying only burns more of the allowance."""


@dataclass(frozen=True)
class NewsItem:
    source_id: str
    url: str
    title: str
    snippet: str
    published_at: datetime | None
    domain: str
    score: float | None = None

    @property
    def text(self) -> str:
        """The stored source text a quote is checked against: the headline, then the snippet."""
        return f"{self.title}\n{self.snippet}"


Post = Callable[[Mapping], Mapping]  # request body -> parsed JSON response


def _time_range(days: int) -> str:
    return "day" if days <= 1 else "week" if days <= 7 else "month" if days <= 31 else "year"


def parse_published(value: object) -> datetime | None:
    """Tavily gives news dates as RFC 2822 ("Mon, 28 Dec 2026 14:30:00 GMT"); ISO works too. None if unreadable."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            d = parse(text)
        except (TypeError, ValueError, IndexError):
            continue
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    return None


def to_item(raw: Mapping) -> NewsItem | None:
    url = str(raw.get("url") or "").strip()
    title = str(raw.get("title") or "").strip()
    snippet = str(raw.get("content") or "").strip()
    if not url.startswith(("http://", "https://")) or not title or not snippet:
        return None
    score = raw.get("score")
    return NewsItem(
        source_id=hashlib.sha256(url.encode("utf-8")).hexdigest()[:12],
        url=url,
        title=title,
        snippet=snippet[:MAX_SNIPPET_CHARS],
        published_at=parse_published(raw.get("published_date")),
        domain=(urlparse(url).hostname or "").removeprefix("www."),
        score=float(score) if isinstance(score, int | float) else None,
    )


def source_kind(url: str) -> str | None:
    """'allowlist' or 'investor relations' if the URL may be used as a source, else None."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    for domain, path in ALLOWED_SOURCES:
        if (host == domain or host.endswith("." + domain)) and (path is None or parts.path.startswith(path)):
            return "allowlist"
    return "investor relations" if IR_HOST.match(host) else None


def request_body(query: str, days: int, max_results: int = MAX_RESULTS, include_domains: tuple | None = None) -> dict:
    body = {
        "query": query,
        "topic": "news",
        "search_depth": "basic",
        "time_range": _time_range(days),
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "include_favicon": False,
    }
    if include_domains:
        body["include_domains"] = list(include_domains)
    return body


def real_post(api_key: str, *, timeout_s: float = 30.0, retries: int = 1, pause_s: float = 2.0) -> Post:
    """A ``Post`` that calls Tavily. One retry for a timeout or a 5xx; a quota refusal is never retried."""
    import httpx

    def post(body: Mapping) -> Mapping:
        last = "no attempt"
        for attempt in range(retries + 1):
            try:
                resp = httpx.post(
                    TAVILY_URL,
                    json=dict(body),
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=timeout_s,
                )
            except httpx.HTTPError as exc:
                last = type(exc).__name__
            else:
                if resp.status_code in REFUSED_STATUSES:
                    raise TavilyRefused(f"Tavily refused the request (HTTP {resp.status_code}): quota or rate limit")
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise TavilyError("Tavily returned a reply that is not JSON") from exc
                last = f"HTTP {resp.status_code}"
                if resp.status_code < 500:
                    raise TavilyError(f"Tavily request failed ({last})")
            if attempt < retries:
                time.sleep(pause_s)
        raise TavilyError(f"Tavily request failed after {retries + 1} attempt(s) ({last})")

    return post


def search_news(
    post: Post, query: str, *, days: int = 30, max_results: int = MAX_RESULTS, include_domains: tuple | None = None
) -> list[NewsItem]:
    """News items for ``query``, in Tavily's order. Results with no URL, headline or snippet are dropped."""
    data = post(request_body(query, days, max_results, include_domains))
    results = data.get("results") if isinstance(data, Mapping) else None
    if not isinstance(results, list):
        raise TavilyError("Tavily's reply has no results list")
    return [it for it in (to_item(r) for r in results if isinstance(r, Mapping)) if it is not None]
