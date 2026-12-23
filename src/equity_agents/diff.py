"""Risk-factor diff between two annual reports (SPEC.md section 4, filings agent).

Code finds every added, modified and removed paragraph, so no change depends on a model noticing it. A model is used
only afterwards, to describe the changes it is shown, and every description is verified against the text of the filing
it quotes. This module is the code half: no LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from equity_agents.citations import normalize_whitespace

# Headings sit at the start of a line in the cleaned text; cross-references ("see Part I, Item 1A. Risk Factors")
# are mid-sentence and the table-of-contents row ends in a page number, so neither matches.
_ITEM_1A = re.compile(
    r"^[ \t]*item\s*1a\.?[ \t]*(?:\|[ \t]*)?\n?[ \t]*risk\s+factors[ \t]*$", re.IGNORECASE | re.MULTILINE
)
_ITEM_END = re.compile(r"^[ \t]*item\s*(?:1b|1c|2)\b", re.IGNORECASE | re.MULTILINE)

MIN_PARAGRAPH_CHARS = 60  # shorter lines are headings and labels, not risk-factor text
UNCHANGED_RATIO = 0.97
MODIFIED_RATIO = 0.60
_NO_CHANGE = re.compile(r"no\s+material\s+changes?", re.IGNORECASE)


def extract_risk_factors(text: str) -> str | None:
    """The Item 1A section: the longest span from an Item 1A heading to the next Item 1B, 1C or 2 heading."""
    best: str | None = None
    for m in _ITEM_1A.finditer(text):
        end = _ITEM_END.search(text, m.end())
        section = text[m.end() : end.start() if end else len(text)].strip()
        if best is None or len(section) > len(best):
            best = section
    return best


def risk_factor_status(text: str) -> str:
    """'full', 'no_material_changes' (a 10-Q pointing back at the 10-K), 'short' or 'not_found'."""
    section = extract_risk_factors(text)
    if section is None:
        return "not_found"
    if len(section) < 2500:
        return "no_material_changes" if _NO_CHANGE.search(section) else "short"
    return "full"


_PAGE_NOISE = re.compile(r"^(?:\d{1,3}|table of contents)$", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?:;)\"'\u201d]$")


def paragraphs(section: str) -> list[str]:
    """Paragraphs of a section, rebuilt from the cleaned lines.

    A paragraph broken by a page break arrives as several lines with a page number and "Table of Contents" between
    them. Those noise lines are dropped, and a line is joined to the previous one when the previous does not end a
    sentence or the line starts in lower case.
    """
    lines = [ln.strip() for ln in section.splitlines() if ln.strip() and not _PAGE_NOISE.match(ln.strip())]
    merged: list[str] = []
    for ln in lines:
        if merged and (not _SENTENCE_END.search(merged[-1]) or ln[0].islower()):
            merged[-1] = f"{merged[-1]} {ln}"
        else:
            merged.append(ln)
    return [p for p in merged if len(p) >= MIN_PARAGRAPH_CHARS]


def _tokens(p: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", p.lower()))


@dataclass(frozen=True)
class Change:
    kind: str  # added, modified or removed
    new_text: str = ""
    old_text: str = ""
    ratio: float = 0.0  # similarity to the best match in the other filing (0 for added and removed)


@dataclass(frozen=True)
class RiskDiff:
    changes: tuple[Change, ...]
    n_new: int
    n_old: int
    n_unchanged: int

    def of(self, kind: str) -> list[Change]:
        return [c for c in self.changes if c.kind == kind]

    def counts(self) -> dict[str, int]:
        return {
            "added": len(self.of("added")),
            "modified": len(self.of("modified")),
            "removed": len(self.of("removed")),
            "unchanged": self.n_unchanged,
            "paragraphs_new": self.n_new,
            "paragraphs_old": self.n_old,
        }


MAX_DELTA_CHARS = 600  # per side, so one rewritten paragraph cannot flood a prompt


_TOKEN = re.compile(r"[A-Za-z0-9$%\u2019']+(?:[.,][0-9]+)*|[^\sA-Za-z0-9]")


def word_delta(old: str, new: str) -> tuple[list[str], list[str]]:
    """The runs removed from ``old`` and added in ``new``, in order, each shown as the original text. Punctuation is a
    token of its own, so a comma next to a word is not reported as that word changing. Code computes this so a model
    describes a visible delta instead of comparing two long paragraphs by eye."""
    a_text, b_text = normalize_whitespace(old), normalize_whitespace(new)
    a_tok, b_tok = list(_TOKEN.finditer(a_text)), list(_TOKEN.finditer(b_text))
    a_key, b_key = [m.group() for m in a_tok], [m.group() for m in b_tok]
    removed: list[str] = []
    added: list[str] = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a_key, b_key, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            removed.append(a_text[a_tok[i1].start() : a_tok[i2 - 1].end()])
        if op in ("insert", "replace"):
            added.append(b_text[b_tok[j1].start() : b_tok[j2 - 1].end()])
    return _clip(removed), _clip(added)


def _clip(runs: list[str]) -> list[str]:
    out, used = [], 0
    for r in runs:
        if used + len(r) > MAX_DELTA_CHARS:
            out.append(r[: max(0, MAX_DELTA_CHARS - used)] + "...")
            break
        out.append(r)
        used += len(r)
    return out


def _best_match(p: str, others: list[str], toks: list[set[str]]) -> tuple[int, float]:
    """Index and similarity of the most similar paragraph in ``others``. Prefilter by shared words, then compare."""
    mine = _tokens(p)
    scored = sorted(
        ((len(mine & t) / max(1, len(mine | t)), i) for i, t in enumerate(toks)), reverse=True
    )[:3]
    best_i, best_r = -1, 0.0
    for jac, i in scored:
        if jac < 0.15:
            break
        r = SequenceMatcher(None, normalize_whitespace(p), normalize_whitespace(others[i]), autojunk=False).ratio()
        if r > best_r:
            best_i, best_r = i, r
    return best_i, best_r


def diff_risk_factors(old_section: str, new_section: str) -> RiskDiff:
    old, new = paragraphs(old_section), paragraphs(new_section)
    old_toks, new_toks = [_tokens(p) for p in old], [_tokens(p) for p in new]
    changes: list[Change] = []
    matched_old: set[int] = set()
    unchanged = 0
    for p in new:
        i, r = _best_match(p, old, old_toks)
        if i >= 0 and r >= UNCHANGED_RATIO:
            unchanged += 1
            matched_old.add(i)
        elif i >= 0 and r >= MODIFIED_RATIO:
            matched_old.add(i)
            changes.append(Change("modified", new_text=p, old_text=old[i], ratio=round(r, 3)))
        else:
            changes.append(Change("added", new_text=p))
    for j, p in enumerate(old):
        if j in matched_old:
            continue
        _, r = _best_match(p, new, new_toks)
        if r < MODIFIED_RATIO:
            changes.append(Change("removed", old_text=p))
    order = {"added": 0, "modified": 1, "removed": 2}
    changes.sort(key=lambda c: (order[c.kind], c.ratio))
    return RiskDiff(tuple(changes), len(new), len(old), unchanged)
