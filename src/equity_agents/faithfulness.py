"""The faithfulness flag (SPEC.md sections 5 and 7, docs/eval_log.md open issues).

The verifier proves a claim's quote exists and its numbers are in the quote. It cannot tell whether the claim reads the
quote correctly: a blurred date, a dropped qualifier, a swapped table column. This module asks a judge model, per claim,
whether the claim follows from its quote read in context. It is a flag, not a gate: a flagged claim is kept and marked
``needs_review``, because a judge model can be wrong and the code verifier remains the only hard gate.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from equity_agents.citations import SOURCED, Claim
from equity_agents.llm import LLMClient

PROMPT_PATH = Path(__file__).parent / "prompts" / "faithfulness_judge.md"
VERDICTS = ["supported", "partial", "unsupported"]
CONTEXT_RADIUS = 700  # characters of filing text kept on each side of the quote
CHUNK = 20  # claims per judge call, so long briefs do not make one oversized prompt

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "verdict": {"type": "string", "enum": VERDICTS},
                    "reason": {"type": "string"},
                },
                "required": ["index", "verdict", "reason"],
            },
        }
    },
    "required": ["verdicts"],
}


def prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def excerpt(text: str, quote: str, radius: int = CONTEXT_RADIUS) -> str:
    """Filing text around ``quote``, found whitespace-insensitively. Empty when the quote cannot be located."""
    tokens = quote.split()
    if not tokens:
        return ""
    match = re.search(r"\s+".join(re.escape(t) for t in tokens), text)
    if match is None:
        return ""
    return text[max(0, match.start() - radius) : match.end() + radius]


def build_items(claims: list[tuple[int, Claim]], text: str) -> list[dict]:
    return [
        {"index": i, "claim": c.claim, "quote": c.quote, "section": c.section, "context": excerpt(text, c.quote)}
        for i, c in claims
    ]


def judge_claims(
    client: LLMClient, model: str, claims: list[tuple[int, Claim]], text: str
) -> dict[int, dict]:
    """Verdict per claim index. Only sourced claims are judged; a claim the judge skips is simply absent."""
    sourced = [(i, c) for i, c in claims if c.kind == SOURCED and c.quote.strip()]
    results: dict[int, dict] = {}
    system = prompt_text()
    for start in range(0, len(sourced), CHUNK):
        chunk = sourced[start : start + CHUNK]
        prompt = "ITEMS TO JUDGE:\n" + json.dumps(build_items(chunk, text), indent=1, ensure_ascii=False)
        res = client.generate_json(model=model, system=system, prompt=prompt, schema=JUDGE_SCHEMA)
        valid = {i for i, _ in chunk}
        for v in res.data.get("verdicts", []):
            idx = v.get("index")
            if idx in valid and v.get("verdict") in VERDICTS:
                results[idx] = {"verdict": v["verdict"], "reason": str(v.get("reason") or "")}
    return results


def summarize(results: dict[int, dict], n_judged_claims: int) -> dict:
    counts = {v: sum(1 for r in results.values() if r["verdict"] == v) for v in VERDICTS}
    return {
        **counts,
        "judged": len(results),
        "sourced_claims": n_judged_claims,
        "not_judged": n_judged_claims - len(results),
    }


def needs_review(verdict: dict | None) -> bool:
    return bool(verdict) and verdict["verdict"] in ("partial", "unsupported")
