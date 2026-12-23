"""Merge several independent brief runs into one (SPEC.md section 7, run-to-run variance).

A single run at temperature 0 still varies: one Progress run missed both EPS figures that the other two caught. Taking
the union of independent runs lowers the chance a fact is missed, and the overlap is a stability signal: a claim that
every run produced is better attested than one that appeared once. Pure code, no model calls.
"""

from __future__ import annotations

from equity_agents.citations import normalize_whitespace

MAX_INFERENCES = 2


def _overlap(a: str, b: str) -> bool:
    """Two quotes are the same evidence if one contains the other (after whitespace normalization)."""
    na, nb = normalize_whitespace(a), normalize_whitespace(b)
    return bool(na) and bool(nb) and (na in nb or nb in na)


def merge_claims(runs: list[list[dict]]) -> list[dict]:
    """Union of sourced claims by overlapping quote, plus at most two distinct inferences.

    Each merged claim carries ``seen_in``, the number of runs that produced a sourced claim on the same evidence. When
    two quotes overlap, the claim with the longer quote is kept, because its text is consistent with its own quote.
    """
    merged: list[dict] = []
    inferences: list[dict] = []
    for run in runs:
        seen_this_run: set[int] = set()
        for raw in run:
            if raw.get("kind") != "sourced":
                text = normalize_whitespace(str(raw.get("claim", "")))
                if text and all(normalize_whitespace(i["claim"]) != text for i in inferences):
                    inferences.append({**raw, "seen_in": 1})
                continue
            quote = str(raw.get("quote", ""))
            match = next((i for i, m in enumerate(merged) if _overlap(m["quote"], quote)), None)
            if match is None:
                merged.append({**raw, "seen_in": 1})
                seen_this_run.add(len(merged) - 1)
                continue
            if match not in seen_this_run:
                merged[match]["seen_in"] += 1
                seen_this_run.add(match)
            if len(normalize_whitespace(quote)) > len(normalize_whitespace(merged[match]["quote"])):
                merged[match] = {**raw, "seen_in": merged[match]["seen_in"]}
    return merged + inferences[:MAX_INFERENCES]


def merge_guidance(runs: list[list[dict]]) -> tuple[list[dict], list[dict]]:
    """Union of guidance items by overlapping quote. Returns (items, conflicts).

    Items on the same evidence whose directions differ are conflicts: they are never silently resolved, and the
    caller reports them as unsupported with the disagreement noted.
    """
    items: list[dict] = []
    conflicts: list[dict] = []
    for run in runs:
        for raw in run:
            quote = str(raw.get("supporting_quote", ""))
            match = next((i for i, m in enumerate(items) if _overlap(m["supporting_quote"], quote)), None)
            if match is None:
                items.append({**raw, "seen_in": 1})
            elif items[match]["direction"] == raw.get("direction"):
                items[match]["seen_in"] += 1
            else:
                conflicts.append({**raw, "conflict_with": items[match]["direction"]})
    conflicted = {c["supporting_quote"] for c in conflicts}
    kept = [i for i in items if not any(_overlap(i["supporting_quote"], q) for q in conflicted)]
    return kept, conflicts
