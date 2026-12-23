"""Fetch a filing's readable document, store it, and return the cleaned text (SPEC.md sections 5 and 9, step 1).

An earnings 8-K's primary document is a cover page, and the press release is Exhibit 99.1, so for 8-K and 6-K the
exhibit is preferred when there is one. Both the original HTML and the cleaned text are stored, the cleaned text with
the filing's SEC acceptance time as ``published_at``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from equity_agents.edgar import Filing
from equity_agents.store import RawStore
from equity_agents.textclean import html_to_text

# Names vary by filing agent: exhibit991-x.htm, ef20084028_ex99-1.htm, d135553dex991.htm, ny20063044x1_ex99-1.htm
_EXHIBIT_99 = re.compile(r"ex(?:hibit)?[-_ ]?99", re.IGNORECASE)
_EXHIBIT_99_1 = re.compile(r"99[-_. ]?1(?!\d)")
_PREFERS_EXHIBIT = {"8-K", "6-K"}


class _Http(Protocol):
    def get_json(self, url: str) -> dict: ...
    def get_bytes(self, url: str) -> bytes: ...


@dataclass(frozen=True)
class FilingText:
    accession: str
    form: str
    doc_name: str
    url: str
    text: str
    published_at: datetime
    retrieved_at: datetime


def folder_url(filing: Filing) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{filing.cik}/{filing.accession.replace('-', '')}"


def find_exhibit(names: list[str]) -> str | None:
    """The press-release exhibit (99 or 99.1) among a filing's file names, HTML only."""
    candidates = [n for n in names if n.lower().endswith((".htm", ".html")) and _EXHIBIT_99.search(n)]
    # Prefer 99.1 (the press release) over 99.2, 99.3 and so on, then fall back to name order.
    candidates.sort(key=lambda n: (0 if _EXHIBIT_99_1.search(n) else 1, n))
    return candidates[0] if candidates else None


def pick_document(filing: Filing, names: list[str]) -> str:
    if filing.form in _PREFERS_EXHIBIT:
        exhibit = find_exhibit(names)
        if exhibit:
            return exhibit
    return filing.primary_document


def load_filing_text(
    http: _Http, store: RawStore, filing: Filing, *, now: datetime | None = None
) -> FilingText:
    """Download (or reuse) the readable document for ``filing`` and return its cleaned text.

    Stored under the accession and document name, so a second call returns the stored text without a request.
    """
    key_prefix = filing.accession
    cached = _cached(store, filing)
    if cached is not None:
        return _refresh_if_cleaner_changed(store, filing, cached, now)

    index = http.get_json(f"{folder_url(filing)}/index.json")
    names = [item["name"] for item in index.get("directory", {}).get("item", [])]
    doc = pick_document(filing, names)
    url = f"{folder_url(filing)}/{doc}"
    html = http.get_bytes(url)
    retrieved = (now or datetime.now(UTC)).astimezone(UTC)
    published = filing.accepted_at
    store.put(
        "filing_html", f"{key_prefix}/{doc}", html, url=url, published_at=published, retrieved_at=retrieved
    )
    text = html_to_text(html)
    store.put(
        "filing_text",
        f"{key_prefix}/{doc}",
        text.encode("utf-8"),
        url=url,
        published_at=published,
        retrieved_at=retrieved,
    )
    return FilingText(filing.accession, filing.form, doc, url, text, published, retrieved)


def _cached(store: RawStore, filing: Filing) -> FilingText | None:
    # The document name is not known without the index, so look for any stored text under this accession.
    for doc_dir in sorted((store.root / "filing_text").glob(f"{filing.accession}*")):
        versions = store.versions("filing_text", doc_dir.name)
        if versions:
            rec = versions[-1]
            return FilingText(
                filing.accession,
                filing.form,
                rec.key.split("/", 1)[-1],
                rec.url,
                rec.read_text(),
                rec.published_at,
                rec.retrieved_at,
            )
    return None


def _refresh_if_cleaner_changed(
    store: RawStore, filing: Filing, cached: FilingText, now: datetime | None
) -> FilingText:
    """The stored HTML is the source of truth. If today's cleaner produces different text from it, save the new text
    as a new version (the old one is kept) and return that, so a cleaner fix reaches every stored filing."""
    key = f"{filing.accession}/{cached.doc_name}"
    html_rec = store.get("filing_html", key)
    if html_rec is None:
        return cached
    fresh = html_to_text(html_rec.read_bytes())
    if fresh == cached.text:
        return cached
    retrieved = (now or datetime.now(UTC)).astimezone(UTC)
    store.put(
        "filing_text",
        key,
        fresh.encode("utf-8"),
        url=cached.url,
        published_at=cached.published_at,
        retrieved_at=max(retrieved, cached.published_at),
    )
    return FilingText(
        cached.accession, cached.form, cached.doc_name, cached.url, fresh, cached.published_at, retrieved
    )
