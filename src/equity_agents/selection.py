"""Choosing which filings to read. Code only, no model call (SPEC.md section 4: route).

Shared by the command line and the run graph, so both pick the same filing for the same ticker.
"""

from __future__ import annotations

from equity_agents.edgar import Filing
from equity_agents.filings import FilingText


class SelectionError(Exception):
    """No suitable filing could be chosen. The message says what the user can do about it."""


def earnings_filings(filings: list[Filing]) -> list[Filing]:
    """Domestic earnings releases: an 8-K carrying Item 2.02."""
    return [f for f in filings if f.form == "8-K" and "2.02" in [i.strip() for i in f.items.split(",")]]


def pick_brief_filing(filings: list[Filing], accession: str | None) -> Filing:
    if accession:
        for f in filings:
            if f.accession == accession:
                return f
        raise SelectionError(f"accession {accession} is not among this company's recent filings")
    earnings = earnings_filings(filings)
    if not earnings:
        raise SelectionError(
            "no recent 8-K with Item 2.02 (results) found. Foreign filers (6-K) have no such marker: pass --accession"
        )
    return earnings[0]  # newest first


def pick_10k_pair(filings: list[Filing], new: str | None, old: str | None) -> tuple[Filing, Filing]:
    tenks = [f for f in filings if f.form == "10-K"]
    by_acc = {f.accession: f for f in tenks}
    if bool(new) != bool(old):
        raise SelectionError("pass both --new and --old, or neither for the two most recent 10-Ks")
    if new and old:
        missing = [a for a in (new, old) if a not in by_acc]
        if missing:
            raise SelectionError(f"not among this company's recent 10-Ks: {', '.join(missing)}")
        return by_acc[new], by_acc[old]
    if len(tenks) < 2:
        raise SelectionError("fewer than two 10-Ks found")
    return tenks[0], tenks[1]


def filing_meta(ft: FilingText) -> dict:
    """The dict form of a loaded filing that the diff graph takes."""
    return {
        "accession": ft.accession,
        "form": ft.form,
        "url": ft.url,
        "text": ft.text,
        "published_at": ft.published_at,
        "retrieved_at": ft.retrieved_at,
    }
