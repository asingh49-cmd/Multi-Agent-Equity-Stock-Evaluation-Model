"""Citation contract and verifier (SPEC.md section 5).

This module is deterministic code and never calls an LLM. Every claim an agent emits passes through
``verify_claim`` before it can be stored or shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

SOURCED = "sourced"
INFERENCE = "inference"
KINDS = (SOURCED, INFERENCE)

_WS = re.compile(r"\s+")
# A number as a reader sees it: 1,234.5  3.4%  $5 (currency and % are not part of the match). Digits glued to a letter
# are labels, not figures (Q4, FY27, H1), and so is a two-digit year after an apostrophe (Q3'25, FY'26): a number must
# not start right after a letter or an apostrophe. Full dates ("September 30, 2026") are NOT labels and stay checked.
_NUMBER = re.compile(r"(?<![A-Za-z\d'\u2019])\d[\d,]*(?:\.\d+)?")


def normalize_whitespace(text: str) -> str:
    """Collapse every run of whitespace (including non-breaking spaces) to one space.

    This is the only normalization applied before the verbatim check. Case, punctuation and
    quote characters are NOT changed, so "verbatim" stays meaningful.
    """
    return _WS.sub(" ", text.replace("\xa0", " ")).strip()


def ordered_numbers(text: str) -> list[str]:
    """Numbers in ``text`` in reading order, canonical, with repeats."""
    return [m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(text)]


def numbers_in(text: str) -> set[str]:
    """Numbers in ``text`` as canonical strings, so ``1,200`` and ``1200`` compare equal."""
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(text)}


@dataclass(frozen=True)
class Claim:
    claim: str
    kind: str
    source_id: str = ""
    source_url: str = ""
    section: str = ""
    quote: str = ""
    published_at: datetime | None = None
    retrieved_at: datetime | None = None


@dataclass(frozen=True)
class Verification:
    ok: bool
    problems: tuple[str, ...] = field(default_factory=tuple)

    def __bool__(self) -> bool:
        return self.ok


def verify_claim(claim: Claim, source_text: str | None) -> Verification:
    """Check one claim against the stored text of its source.

    ``source_text`` is the stored source text, or None when the source is missing. Rules:
    - ``kind`` must be sourced or inference.
    - A sourced claim needs a source id, a url, a non-empty quote and both timestamps.
    - The quote must appear verbatim in the source after whitespace normalization.
    - Every number in the claim must appear in the quote.
    - The source must have been published before it was retrieved.
    - An inference claim is allowed no quote requirement, but may not pose as sourced.
    """
    problems: list[str] = []

    if claim.kind not in KINDS:
        return Verification(False, (f"kind must be one of {KINDS}, got {claim.kind!r}",))
    if not claim.claim.strip():
        problems.append("claim text is empty")

    if claim.kind == INFERENCE:
        if claim.quote.strip():
            problems.append("an inference claim must not carry a quote; label it sourced or drop the quote")
        return Verification(not problems, tuple(problems))

    # sourced
    if not claim.source_id:
        problems.append("sourced claim has no source_id")
    if not claim.source_url:
        problems.append("sourced claim has no source_url")
    if not claim.quote.strip():
        problems.append("sourced claim has no quote")
    if claim.published_at is None or claim.retrieved_at is None:
        problems.append("sourced claim needs both published_at and retrieved_at")
    elif claim.published_at > claim.retrieved_at:
        problems.append("published_at is after retrieved_at")

    if claim.quote.strip():
        if source_text is None:
            problems.append("source text is not available to check the quote against")
        elif normalize_whitespace(claim.quote) not in normalize_whitespace(source_text):
            problems.append("quote does not appear verbatim in the source")

        missing = numbers_in(claim.claim) - numbers_in(claim.quote)
        if missing:
            problems.append(f"numbers in the claim are not in the quote: {sorted(missing)}")

    return Verification(not problems, tuple(problems))


def partition(
    claims: list[Claim], source_texts: dict[str, str]
) -> tuple[list[Claim], list[tuple[Claim, Verification]]]:
    """Split claims into (verified, rejected-with-reasons). Rejected claims are never silently kept."""
    kept: list[Claim] = []
    rejected: list[tuple[Claim, Verification]] = []
    for c in claims:
        result = verify_claim(c, source_texts.get(c.source_id))
        if result.ok:
            kept.append(c)
        else:
            rejected.append((c, result))
    return kept, rejected
