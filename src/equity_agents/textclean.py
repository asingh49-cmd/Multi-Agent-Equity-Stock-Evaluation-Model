"""HTML to plain text for SEC documents (SPEC.md section 5).

The cleaned text is what gets stored, what the agent reads, and what the verifier checks quotes against, so all three
agree by construction. Typography is normalized here, once and on purpose (curly quotes and dashes to ASCII), because a
model copying "it's" from the page will type a straight apostrophe, and rejecting that would reject honest quotes.
The original HTML is stored separately and untouched.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, NavigableString

_TYPOGRAPHY = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "−": "-",
        " ": " ",
        " ": " ",
        " ": " ",
        " ": " ",
        "​": "",
        "﻿": "",
    }
)
_BLANKS = re.compile(r"\n\s*\n+")
_SPACES = re.compile(r"[ \t\r\f\v]+")


def normalize_typography(text: str) -> str:
    return text.translate(_TYPOGRAPHY)


# Cells that only carry a symbol belong to the number next to them (SEC tables often split "13" and "%").
_TRAILING = {"%", ")", "%)", ")%"}
_LEADING = {"$", "(", "$(", "($"}


def _row_text(cells: list[str]) -> str:
    out: list[str] = []
    pending = ""
    for raw in cells:
        cell = normalize_typography(raw).strip()
        if not cell:
            continue
        if cell in _TRAILING and out:
            out[-1] += cell
        elif cell in _LEADING:
            pending += cell
        else:
            out.append(pending + cell)
            pending = ""
    if pending:
        out.append(pending)
    return " | ".join(out)


def _flatten_tables(soup: BeautifulSoup) -> None:
    """Replace each table row with one line, cells joined by " | ", so a figure stays next to its label."""
    for tr in soup.find_all("tr"):
        # Raw line breaks inside a cell would split the row across lines, so collapse all whitespace in each cell.
        cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["td", "th"])]
        line = _row_text(cells)
        tr.replace_with(NavigableString(f"\n{line}\n" if line else "\n"))


def html_to_text(html: str | bytes) -> str:
    """Visible text of an HTML document, one block per line, typography normalized."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "head", "noscript"]):
        tag.decompose()
    # Inline XBRL hides machine-readable blocks that are not meant to be read.
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        tag.decompose()
    _flatten_tables(soup)
    text = soup.get_text(separator="\n")
    text = normalize_typography(text)
    lines = [_SPACES.sub(" ", ln).strip() for ln in text.splitlines()]
    return _BLANKS.sub("\n\n", "\n".join(ln for ln in lines)).strip()
