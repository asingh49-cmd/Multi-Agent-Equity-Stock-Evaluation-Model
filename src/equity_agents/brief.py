"""The filings agent as a LangGraph subgraph (SPEC.md section 4).

route (code) -> brief (LLM) -> verify (code) -> repair once (LLM) -> verify (code) -> finalize (code)

The model supplies only claim text, a section label and a quote. Source ids, urls and timestamps are attached by code
from the stored filing, so the model can never invent them, and every claim goes through ``verify_claim``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from equity_agents.citations import (
    INFERENCE,
    SOURCED,
    Claim,
    Verification,
    normalize_whitespace,
    verify_claim,
)
from equity_agents.coverage import uncovered_rows
from equity_agents.faithfulness import excerpt, judge_claims, needs_review, summarize
from equity_agents.llm import JudgeModels, LLMClient, LLMOutputError, LLMUnavailable, Models
from equity_agents.merge import merge_claims, merge_guidance
from equity_agents.pricing import BudgetExceeded, UnknownModelPrice, price_is_unverified
from equity_agents.tracing import traced_node

PROMPT_PATH = Path(__file__).parent / "prompts" / "filing_brief.md"
ITEM_DIRECTIONS = ["raised", "lowered", "maintained", "introduced", "withdrawn"]
MAX_OUTPUT_TOKENS = 16_384  # thinking tokens count toward this; 8,192 was cut off mid-reply on a Netflix release
MAX_TEXT_CHARS = 150_000  # a press release is far below this; guards against a full 10-K sent by mistake

BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": [SOURCED, INFERENCE]},
                    "claim": {"type": "string"},
                    "section": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["kind", "claim", "section", "quote"],
            },
        },
        "guidance": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "metric": {"type": "string"},
                            "direction": {"type": "string", "enum": ITEM_DIRECTIONS},
                            "supporting_quote": {"type": "string"},
                        },
                        "required": ["metric", "direction", "supporting_quote"],
                    },
                }
            },
            "required": ["items"],
        },
    },
    "required": ["claims", "guidance"],
}


class FilingState(TypedDict, total=False):
    # inputs
    ticker: str
    accession: str
    form: str
    source_url: str
    text: str
    published_at: Any  # datetime
    retrieved_at: Any  # datetime
    # working
    raw_claims: list[dict]
    guidance_raw: dict
    verified: list[dict]
    rejected: list[dict]
    first_pass_rejected: list[dict]
    runs_ok: int
    coverage_done: bool
    coverage_info: dict
    faithfulness: dict
    faithfulness_info: dict
    repair_done: bool
    # outputs
    brief: dict
    errors: list[str]
    stopped_on_budget: bool


def prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def prompt_hash() -> str:
    return hashlib.sha256(prompt_text().encode("utf-8")).hexdigest()[:12]


def _to_claim(raw: dict, state: FilingState) -> Claim:
    return Claim(
        claim=str(raw.get("claim", "")),
        kind=str(raw.get("kind", "")),
        source_id=state["accession"],
        source_url=state["source_url"],
        section=str(raw.get("section", "")),
        quote=str(raw.get("quote", "")),
        published_at=state["published_at"],
        retrieved_at=state["retrieved_at"],
    )


def _verify_all(raw_claims: list[dict], state: FilingState) -> tuple[list[dict], list[dict]]:
    ok, bad = [], []
    for i, raw in enumerate(raw_claims):
        claim = _to_claim(raw, state)
        result: Verification = verify_claim(claim, state["text"])
        entry = {"index": i, "claim": claim, "problems": list(result.problems), "seen_in": raw.get("seen_in", 1)}
        (ok if result.ok else bad).append(entry)
    return ok, bad


def build_filings_graph(
    client: LLMClient,
    models: Models,
    *,
    n_runs: int = 2,
    judge: JudgeModels | None = None,
    judge_bulk: bool = False,
    coverage_check: bool = True,
):
    system = prompt_text()

    def route(state: FilingState) -> dict:
        # Code-only routing for now: an 8-K or 6-K exhibit and a short 10-Q section are read whole. A router-tier
        # model call is added here only for documents code cannot classify (see SPEC.md section 4).
        text = state["text"]
        errors = list(state.get("errors", []))
        if len(text) > MAX_TEXT_CHARS:
            errors.append(f"text truncated from {len(text)} to {MAX_TEXT_CHARS} characters")
            text = text[:MAX_TEXT_CHARS]
        return {"text": text, "errors": errors, "repair_done": False, "coverage_done": False}

    def brief(state: FilingState) -> dict:
        prompt = f"Filing: {state['form']} {state['accession']} ({state['ticker']})\n\nFILING TEXT:\n{state['text']}"
        claim_runs: list[list[dict]] = []
        guidance_runs: list[list[dict]] = []
        errors = list(state.get("errors", []))
        stopped = False
        for _ in range(n_runs):
            try:
                res = client.generate_json(
                    model=models.subagent,
                    system=system,
                    prompt=prompt,
                    schema=BRIEF_SCHEMA,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                )
            except BudgetExceeded as exc:
                errors.append(f"budget: {exc}")
                stopped = True
                break
            except (LLMOutputError, LLMUnavailable) as exc:
                errors.append(str(exc))
                continue
            claim_runs.append(list(res.data.get("claims", [])))
            guidance_runs.append(list((res.data.get("guidance") or {}).get("items") or []))
        items, conflicts = merge_guidance(guidance_runs)
        out = {
            "raw_claims": merge_claims(claim_runs),
            "guidance_raw": {"items": items, "conflicts": conflicts},
            "runs_ok": len(claim_runs),
            "errors": errors,
        }
        if stopped:
            out["stopped_on_budget"] = True
        return out

    def verify(state: FilingState) -> dict:
        ok, bad = _verify_all(state.get("raw_claims", []), state)
        return {"verified": ok, "rejected": bad}

    def next_step(state: FilingState) -> str:
        if state.get("stopped_on_budget"):
            return "finalize"
        if state.get("rejected") and not state.get("repair_done"):
            return "repair"
        if coverage_check and not state.get("coverage_done") and _uncovered(state):
            return "coverage"
        return "faithfulness"

    def _uncovered(state: FilingState) -> list[str]:
        return uncovered_rows(state["text"], [e["claim"] for e in state.get("verified", [])])

    def coverage(state: FilingState) -> dict:
        """Ask once for claims on headline table rows that no verified claim covers (the rows are found by code)."""
        rows = _uncovered(state)
        info = {"uncovered_before": len(rows), "rows": [r.split(" | ")[0][:60] for r in rows]}
        if not rows:
            return {"coverage_done": True, "coverage_info": {**info, "requested": 0}}
        blocks = "\n\n".join(
            f"ROW {i + 1}: {row}\nSURROUNDING TEXT:\n{excerpt(state['text'], row, 300)}" for i, row in enumerate(rows)
        )
        prompt = (
            "These headline table rows from the filing are not yet covered by any claim. For each row, return one "
            "sourced claim whose quote is the whole row copied exactly (including the ' | ' separators). Read the "
            "header and units from the surrounding text, and say what each figure is (current period, prior period, "
            "year earlier, percent change) in words such as 'for the quarter' or 'for the fiscal year'. Do not write a "
            "year, a date or a quarter number in the claim unless it appears in the row you quote: the period is "
            "usually in the header, which is not part of the quote. Skip a row only if it states nothing "
            f"useful.\n\n{blocks}"
        )
        try:
            res = client.generate_json(
                model=models.subagent,
                system=system,
                prompt=prompt,
                schema=BRIEF_SCHEMA,
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
        except BudgetExceeded as exc:
            errors = [*state.get("errors", []), f"budget: {exc}"]
            return {"coverage_done": True, "stopped_on_budget": True, "errors": errors, "coverage_info": info}
        except (LLMOutputError, LLMUnavailable) as exc:
            return {"coverage_done": True, "errors": [*state.get("errors", []), str(exc)], "coverage_info": info}
        added = [{**c, "seen_in": 1} for c in res.data.get("claims", []) if c.get("kind") == SOURCED]
        return {
            "raw_claims": [*state.get("raw_claims", []), *added],
            "coverage_done": True,
            "coverage_info": {**info, "requested": len(rows), "claims_added": len(added)},
        }

    def repair(state: FilingState) -> dict:
        problems = [
            {
                "index": r["index"],
                "claim": r["claim"].claim,
                "quote": r["claim"].quote,
                "problems": r["problems"],
            }
            for r in state["rejected"]
        ]
        prompt = (
            "Some claims you returned failed verification against the filing text. For each one, return a corrected "
            "version with a quote copied exactly from the text, or omit it if the filing does not support it. "
            "Return ONLY the corrected claims, not the ones that already passed.\n\n"
            f"FAILED CLAIMS:\n{json.dumps(problems, indent=2)}\n\nFILING TEXT:\n{state['text']}"
        )
        try:
            res = client.generate_json(
                model=models.subagent,
                system=system,
                prompt=prompt,
                schema=BRIEF_SCHEMA,
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
        except BudgetExceeded as exc:
            errors = [*state.get("errors", []), f"budget: {exc}"]
            return {"repair_done": True, "stopped_on_budget": True, "errors": errors}
        except (LLMOutputError, LLMUnavailable) as exc:
            return {"repair_done": True, "errors": [*state.get("errors", []), str(exc)]}
        # Keep the claims that already passed, add the repaired ones, and verify the union once more.
        original = state.get("raw_claims", [])
        kept = [original[e["index"]] for e in state["verified"]]
        merged = kept + [{**c, "seen_in": 1} for c in res.data.get("claims", [])]
        first = [
            {"claim": r["claim"].claim, "quote": r["claim"].quote, "problems": r["problems"]} for r in state["rejected"]
        ]
        return {
            "raw_claims": merged,
            "repair_done": True,
            "guidance_raw": state.get("guidance_raw", {}),
            "first_pass_rejected": first,
        }

    def faithfulness(state: FilingState) -> dict:
        """Flag (never remove) claims whose paraphrase does not follow from their quote. Skipped without a judge."""
        if judge is None:
            return {"faithfulness_info": {"status": "skipped: no judge model configured"}}
        entries = [e for e in state.get("verified", []) if e["claim"].kind == SOURCED]
        if not entries:
            return {"faithfulness_info": {"status": "ok", "model": None, "judged": 0}}
        model = judge.pick(len(entries), bulk=judge_bulk)
        try:
            results = judge_claims(client, model, [(e["index"], e["claim"]) for e in entries], state["text"])
        except BudgetExceeded as exc:
            return {"faithfulness_info": {"status": f"stopped on budget: {exc}", "model": model}}
        except UnknownModelPrice as exc:
            return {"faithfulness_info": {"status": f"failed: no price on file for {model}: {exc}", "model": model}}
        except (LLMOutputError, LLMUnavailable) as exc:
            return {"faithfulness_info": {"status": f"failed: {exc}", "model": model}}
        return {
            "faithfulness": results,
            "faithfulness_info": {
                "status": "ok",
                "model": model,
                "price_unverified": price_is_unverified(model),
                **summarize(results, len(entries)),
            },
        }

    def finalize(state: FilingState) -> dict:
        rejected = [
            {"claim": r["claim"].claim, "quote": r["claim"].quote, "problems": r["problems"]}
            for r in state.get("rejected", [])
        ]
        items_raw = (state.get("guidance_raw") or {}).get("items") or []
        text_norm = normalize_whitespace(state["text"])
        items, unsupported = [], []
        for it in items_raw:
            quote = str(it.get("supporting_quote") or "").strip()
            direction = it.get("direction")
            entry = {"metric": str(it.get("metric", "")), "direction": direction, "supporting_quote": quote}
            # A guidance item is only a feature if its quote appears verbatim in the filing text.
            if direction in ITEM_DIRECTIONS and quote and normalize_whitespace(quote) in text_norm:
                items.append(entry)
            else:
                unsupported.append(entry)
        conflicts = (state.get("guidance_raw") or {}).get("conflicts") or []
        for c in conflicts:
            unsupported.append(
                {
                    "metric": str(c.get("metric", "")),
                    "direction": c.get("direction"),
                    "supporting_quote": str(c.get("supporting_quote", "")),
                    "reason": f"runs disagreed (other run said {c.get('conflict_with')})",
                }
            )
        direction = overall_direction(items, bool(items_raw) or bool(conflicts))
        runs = int(state.get("runs_ok", 0))
        sourced = [e for e in state.get("verified", []) if e["claim"].kind == SOURCED]
        stability = {
            "runs": runs,
            "sourced_claims": len(sourced),
            "in_every_run": sum(1 for e in sourced if runs and e["seen_in"] >= runs),
            "in_one_run_only": sum(1 for e in sourced if e["seen_in"] == 1) if runs > 1 else None,
        }
        brief_out = {
            "ticker": state["ticker"],
            "accession": state["accession"],
            "form": state["form"],
            "source_url": state["source_url"],
            "claims": [
                {
                    **_claim_record(e["claim"]),
                    "seen_in": e["seen_in"],
                    "faithfulness": (state.get("faithfulness") or {}).get(e["index"]),
                    "needs_review": needs_review((state.get("faithfulness") or {}).get(e["index"])),
                }
                for e in state.get("verified", [])
            ],
            "faithfulness": state.get("faithfulness_info", {"status": "not run"}),
            "coverage": state.get("coverage_info", {}),
            "stability": stability,
            "rejected": rejected,
            "rejected_first_pass": state.get("first_pass_rejected", []),
            "guidance": {"direction": direction, "items": items, "unsupported": unsupported},
            "prompt_hash": prompt_hash(),
            "models": {
                "subagent": models.subagent,
                "judge": (state.get("faithfulness_info") or {}).get("model"),
            },
            "vendor": "google-gemini",
            "repair_used": bool(state.get("repair_done")),
            "stopped_on_budget": bool(state.get("stopped_on_budget")),
            "errors": list(state.get("errors", [])),
        }
        return {"brief": brief_out}

    g = StateGraph(FilingState)
    g.add_node("route", traced_node("route", route, lambda st, up: {"text_chars": len(up.get("text", ""))}))
    g.add_node(
        "brief",
        traced_node(
            "brief",
            brief,
            lambda st, up: {
                "runs_ok": up.get("runs_ok", 0),
                "claims_merged": len(up.get("raw_claims", [])),
                "errors": len(up.get("errors", [])),
            },
        ),
    )
    g.add_node(
        "verify",
        traced_node(
            "verify",
            verify,
            lambda st, up: {"verified": len(up.get("verified", [])), "rejected": len(up.get("rejected", []))},
        ),
    )
    g.add_node(
        "repair",
        traced_node("repair", repair, lambda st, up: {"claims_after_repair": len(up.get("raw_claims", []))}),
    )
    g.add_node(
        "faithfulness",
        traced_node(
            "faithfulness",
            faithfulness,
            lambda st, up: {
                "status": str(up.get("faithfulness_info", {}).get("status", ""))[:80],
                "flagged": sum(1 for v in up.get("faithfulness", {}).values() if needs_review(v)),
            },
        ),
    )
    g.add_node(
        "finalize",
        traced_node("finalize", finalize, lambda st, up: {"claims": len(up.get("brief", {}).get("claims", []))}),
    )
    g.add_edge(START, "route")
    g.add_edge("route", "brief")
    g.add_edge("brief", "verify")
    g.add_node(
        "coverage",
        traced_node(
            "coverage",
            coverage,
            lambda st, up: {
                "uncovered_rows": up.get("coverage_info", {}).get("uncovered_before", 0),
                "claims_added": up.get("coverage_info", {}).get("claims_added", 0),
            },
        ),
    )
    g.add_conditional_edges(
        "verify",
        next_step,
        {"repair": "repair", "coverage": "coverage", "faithfulness": "faithfulness", "finalize": "finalize"},
    )
    g.add_edge("repair", "verify")
    g.add_edge("coverage", "verify")
    g.add_edge("faithfulness", "finalize")
    g.add_edge("finalize", END)
    return g.compile()


def overall_direction(items: list[dict], had_raw_items: bool) -> str:
    """Derived by code from the verified items: the model never gets to summarize its own guidance claims."""
    if not items:
        return "unsupported" if had_raw_items else "none"
    kinds = {i["direction"] for i in items}
    return kinds.pop() if len(kinds) == 1 else "mixed"


def _claim_to_raw(c: Claim) -> dict:
    return {"kind": c.kind, "claim": c.claim, "section": c.section, "quote": c.quote}


def _claim_record(c: Claim) -> dict:
    d = asdict(c)
    d["published_at"] = c.published_at.isoformat() if c.published_at else None
    d["retrieved_at"] = c.retrieved_at.isoformat() if c.retrieved_at else None
    return d
