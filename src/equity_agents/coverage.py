"""Find headline table rows that no verified claim covers (docs/eval_log.md: run-to-run variance).

Across three live checks the model skipped a different headline row each time (Progress's EPS, SK hynix's revenue, a
pre-tax profit row), so which rows get covered was luck. This module is code: it finds table rows whose label is a
headline financial metric and that no verified claim's quote overlaps, so the graph can ask for exactly those rows.
"""

from __future__ import annotations

import re

from equity_agents.citations import SOURCED, Claim, normalize_whitespace, numbers_in

MAX_ROWS = 12  # cap on rows requested in one call, so a wide table cannot make an unbounded prompt
MAX_DOC_CHARS = 80_000  # earnings releases only; a 10-Q statement table has many rows that are not headlines
MIN_QUOTE_CHARS = 20

HEADLINE = re.compile(
    r"\b(revenue|revenues|net sales|sales|gross (?:profit|margin)|operating (?:profit|income|margin|loss)|"
    r"net (?:income|profit|loss)|profit|earnings|eps|per share|cash flow|ebitda|arr|"
    r"subscribers?|mau|maus|monthly active|users|backlog|bookings|retention)\b",
    re.IGNORECASE,
)


def table_rows(text: str) -> list[str]:
    """Lines that are table rows (cells joined by " | ") with a headline label and at least two numeric cells."""
    rows = []
    for line in text.splitlines():
        if " | " not in line:
            continue
        cells = [c.strip() for c in line.split(" | ")]
        label = cells[0]
        if not label or not HEADLINE.search(label):
            continue
        if sum(1 for c in cells[1:] if re.search(r"\d", c)) < 2:
            continue
        rows.append(line.strip())
    return rows


def _covers(claim: Claim, row: str) -> bool:
    q = normalize_whitespace(claim.quote)
    r = normalize_whitespace(row)
    if len(q) >= MIN_QUOTE_CHARS and (q in r or r in q):
        return True
    # A quote that carries the row's leading figures also covers it, even if the label is trimmed.
    figures = [n for n in dict.fromkeys(_ordered_numbers(row)) if len(n) >= 3][:3]
    return bool(figures) and all(f in numbers_in(claim.quote) for f in figures)


def _ordered_numbers(row: str) -> list[str]:
    return [m.replace(",", "") for m in re.findall(r"(?<![A-Za-z\d])\d[\d,]*(?:\.\d+)?", row)]


def uncovered_rows(text: str, claims: list[Claim]) -> list[str]:
    """Headline rows of ``text`` that no sourced claim covers, in document order, capped at ``MAX_ROWS``."""
    if len(text) > MAX_DOC_CHARS:
        return []
    sourced = [c for c in claims if c.kind == SOURCED and c.quote.strip()]
    out = []
    for row in table_rows(text):
        if not any(_covers(c, row) for c in sourced):
            out.append(row)
    return list(dict.fromkeys(out))[:MAX_ROWS]
