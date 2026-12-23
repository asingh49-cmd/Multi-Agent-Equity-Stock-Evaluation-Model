"""SEC EDGAR client (SPEC.md sections 3 and 6).

Follows the SEC fair-access rules: an identifying User-Agent on every request and a request rate well under
10 per second. Handles both form families: domestic filers (10-Q, 10-K, 8-K) and foreign private issuers
(20-F, 6-K).
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

DOMESTIC_FORMS = frozenset({"10-Q", "10-K", "8-K"})
FOREIGN_FORMS = frozenset({"20-F", "6-K"})
ALL_FORMS = DOMESTIC_FORMS | FOREIGN_FORMS

# The SEC limit is 10 requests per second. Stay under it with margin.
MAX_REQUESTS_PER_SECOND = 8

_PLACEHOLDERS = ("example.com", "your-email", "yourname", "name@")


class EdgarConfigError(RuntimeError):
    pass


def validate_user_agent(value: str | None) -> str:
    """The SEC asks for a name and a contact email. Refuse anything that is clearly not one."""
    ua = (value or "").strip()
    if not ua or "@" not in ua or " " not in ua:
        raise EdgarConfigError(
            'SEC_USER_AGENT must look like "Name contact@domain" (the SEC requires an identifying User-Agent)'
        )
    if any(p in ua.lower() for p in _PLACEHOLDERS):
        raise EdgarConfigError("SEC_USER_AGENT still looks like a placeholder; set a real contact")
    return ua


class RateLimiter:
    """Blocking limiter: at most ``rate`` calls per second across threads."""

    def __init__(
        self,
        rate: float = MAX_REQUESTS_PER_SECOND,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._interval = 1.0 / rate
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self._interval


@dataclass(frozen=True)
class Filing:
    cik: int
    accession: str  # with dashes, e.g. 0001065280-26-000012
    form: str
    filing_date: str  # YYYY-MM-DD
    accepted_at: datetime  # SEC acceptance time, UTC: the point-in-time stamp
    primary_document: str
    items: str = ""

    @property
    def url(self) -> str:
        return (
            f"https://www.sec.gov/Archives/edgar/data/{self.cik}/"
            f"{self.accession.replace('-', '')}/{self.primary_document}"
        )


def _rows_to_filings(cik: int, block: dict, forms: frozenset[str]) -> list[Filing]:
    """Filing records from one columnar block: ``filings.recent`` or one of the older pages."""
    out: list[Filing] = []
    n = len(block["accessionNumber"])
    for i in range(n):
        form = block["form"][i]
        if form not in forms:
            continue
        accepted = datetime.fromisoformat(block["acceptanceDateTime"][i].replace("Z", "+00:00"))
        if accepted.tzinfo is None:
            accepted = accepted.replace(tzinfo=UTC)
        out.append(
            Filing(
                cik=cik,
                accession=block["accessionNumber"][i],
                form=form,
                filing_date=block["filingDate"][i],
                accepted_at=accepted.astimezone(UTC),
                primary_document=block["primaryDocument"][i],
                items=block.get("items", [""] * n)[i] or "",
            )
        )
    return out


def parse_filings(submissions: dict, forms: frozenset[str] = ALL_FORMS) -> list[Filing]:
    """Turn an EDGAR submissions JSON into Filing records, newest first, keeping only ``forms``.

    Reads only the ``recent`` block (roughly the last thousand filings). ``EdgarClient.all_filings`` also reads the
    older pages.
    """
    out = _rows_to_filings(int(submissions["cik"]), submissions["filings"]["recent"], forms)
    return sorted(out, key=lambda f: f.accepted_at, reverse=True)


def older_pages(submissions: dict, since: str | None = None) -> list[str]:
    """File names of the older submission pages, skipping pages that end before ``since`` (YYYY-MM-DD)."""
    names = []
    for page in submissions["filings"].get("files", []):
        if since and page.get("filingTo") and page["filingTo"] < since:
            continue
        names.append(page["name"])
    return names


def forms_for(ticker_family: str) -> frozenset[str]:
    """'domestic' or 'foreign' to the form set a company in that family files."""
    if ticker_family == "domestic":
        return DOMESTIC_FORMS
    if ticker_family == "foreign":
        return FOREIGN_FORMS
    raise ValueError(f"unknown filer family {ticker_family!r}")


class EdgarClient:
    DATA = "https://data.sec.gov"
    WWW = "https://www.sec.gov"

    def __init__(
        self,
        user_agent: str | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ):
        ua = validate_user_agent(user_agent if user_agent is not None else os.environ.get("SEC_USER_AGENT"))
        self.user_agent = ua
        self._limiter = limiter or RateLimiter()
        self._http = httpx.Client(
            headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"},
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> EdgarClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _get(self, url: str) -> httpx.Response:
        for attempt in range(4):
            self._limiter.wait()
            resp = self._http.get(url)
            if resp.status_code in (429, 503) and attempt < 3:
                time.sleep(2**attempt)
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError("unreachable")

    def get_json(self, url: str) -> dict:
        return self._get(url).json()

    def get_bytes(self, url: str) -> bytes:
        return self._get(url).content

    # --- endpoints -------------------------------------------------------------------------------

    def ticker_map(self) -> dict[str, int]:
        """Ticker (upper case) to CIK."""
        data = self.get_json(f"{self.WWW}/files/company_tickers.json")
        return {row["ticker"].upper(): int(row["cik_str"]) for row in data.values()}

    def submissions(self, cik: int) -> dict:
        return self.get_json(f"{self.DATA}/submissions/CIK{cik:010d}.json")

    def company_facts(self, cik: int) -> dict:
        return self.get_json(f"{self.DATA}/api/xbrl/companyfacts/CIK{cik:010d}.json")

    def filings(self, cik: int, forms: frozenset[str] = ALL_FORMS) -> list[Filing]:
        return parse_filings(self.submissions(cik), forms)

    def all_filings(
        self, cik: int, forms: frozenset[str] = ALL_FORMS, *, since: str | None = None
    ) -> tuple[list[Filing], list[dict]]:
        """Filings from the ``recent`` block and every older page that reaches ``since``, newest first.

        Also returns the raw JSON of each page read (the submissions document first), so a caller can store exactly
        what was fetched.
        """
        subs = self.submissions(cik)
        pages = [subs]
        out = _rows_to_filings(cik, subs["filings"]["recent"], forms)
        for name in older_pages(subs, since):
            page = self.get_json(f"{self.DATA}/submissions/{name}")
            pages.append(page)
            out.extend(_rows_to_filings(cik, page, forms))
        return sorted(out, key=lambda f: f.accepted_at, reverse=True), pages

    def document(self, filing: Filing) -> bytes:
        return self.get_bytes(filing.url)
