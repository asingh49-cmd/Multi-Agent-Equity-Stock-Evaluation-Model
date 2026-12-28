"""The run graph: one LangGraph ``StateGraph`` for the whole pipeline (SPEC.md section 4).

    START -> plan -> (fan out per ticker) -> filings_agent | altdata_agent -> join
          -> [budget stop] or feature_store -> score -> reconcile -> emit -> END

The filings agent is real: it reads a ticker's latest results filing and its two latest 10-Ks through the brief and
diff subgraphs. The alt-data agent, the score and the reconcile step are **stubs** that say so in the report, so the
graph runs end to end today and each stub is replaced by a real node later without changing the shape. Nothing here
invents a score or a ranking: until the model exists (SPEC.md section 9, step 3) ``score`` returns no scores.
"""

from __future__ import annotations

import operator
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from opentelemetry import trace

from equity_agents.brief import build_filings_graph
from equity_agents.diffbrief import build_diff_graph
from equity_agents.edgar import ALL_FORMS
from equity_agents.features import Feature, brief_features, diff_features, point_in_time
from equity_agents.filings import FilingText, load_filing_text
from equity_agents.llm import BudgetedClient, JudgeModels, LLMClient, Models
from equity_agents.logscore import reconcile_run, score_from_log
from equity_agents.pricing import price_is_unverified
from equity_agents.selection import SelectionError, filing_meta, pick_10k_pair, pick_brief_filing
from equity_agents.store import RawStore
from equity_agents.tracing import run_span, traced_node
from equity_agents.universe import DISPLAY_ONLY, PHASE_2, lookup

# What is not built yet, listed in every report so a reader never mistakes a stub for a result.
STUBS = {
    "plan": "code only (checks the universe); no model call yet",
    "altdata_agent": "not built (SPEC.md section 9, step 4)",
    "score": "not wired into this graph: the model exists (`model backtest`, `forward log`) but ranks outside it; "
    "nothing is ranked here",
    "reconcile": "not built; it needs real alt-data and score outputs to cross-check",
}


class RunState(TypedDict, total=False):
    tickers: list[str]
    as_of: datetime | None  # None for a live run: the cutoff is taken when features are built
    feature_cutoff: datetime
    plan: dict
    results: Annotated[list[dict], operator.add]  # one per (ticker, agent); branches append in any order
    by_ticker: dict
    stopped_on_budget: bool
    features: list[dict]
    feature_rejects: list[dict]
    score: dict
    reconcile: dict
    report: dict


@dataclass
class RunDeps:
    """Everything the nodes need, built once per run and shared by all parallel branches."""

    edgar: Any  # an open EdgarClient: one client, so one rate limiter, however many tickers run at once
    store: RawStore
    client: LLMClient  # what the agent graphs call (budgeted, optionally traced)
    budgeted: BudgetedClient  # the same chain's budget wrapper, for cost reporting
    models: Models
    judge: JudgeModels | None = None
    judge_bulk: bool = False
    n_runs: int = 2
    include_diff: bool = True
    coverage_check: bool = True
    # The folder holding the street-beat forward log. When set, `score` reads it and `reconcile` runs its checks; when
    # None both stay stubs, as before.
    forward_dir: Path | None = None

    @property
    def guard(self):
        return self.budgeted.guard


class _Ciks:
    """The SEC ticker-to-CIK map, downloaded once however many branches ask."""

    def __init__(self, edgar: Any):
        self._edgar, self._map, self._lock = edgar, None, threading.Lock()

    def get(self, ticker: str) -> int | None:
        with self._lock:
            if self._map is None:
                self._map = self._edgar.ticker_map()
        return self._map.get(ticker.upper())


def _published(ft: FilingText) -> dict:
    return {
        "accession": ft.accession,
        "form": ft.form,
        "url": ft.url,
        "published_at": ft.published_at,
        "retrieved_at": ft.retrieved_at,
    }


def build_run_graph(deps: RunDeps):
    ciks = _Ciks(deps.edgar)
    brief_graph = build_filings_graph(
        deps.client,
        deps.models,
        n_runs=deps.n_runs,
        judge=deps.judge,
        judge_bulk=deps.judge_bulk,
        coverage_check=deps.coverage_check,
    )
    diff_graph = build_diff_graph(deps.client, deps.models, judge=deps.judge, judge_bulk=deps.judge_bulk)

    # --- plan (stub: code only) -------------------------------------------------------------------------------

    def plan(state: RunState) -> dict:
        accepted: list[str] = []
        skipped: list[dict] = []
        for raw in state["tickers"]:
            t = raw.strip().upper()
            if not t or t in accepted or any(s["ticker"] == t for s in skipped):
                continue
            try:
                name = lookup(t)
            except KeyError as exc:
                skipped.append({"ticker": t, "reason": str(exc.args[0])})
                continue
            if name.role == PHASE_2:
                skipped.append({"ticker": t, "reason": "phase 2 cohort, not built in v1"})
            else:
                accepted.append(t)
        display_only = [t for t in accepted if lookup(t).role == DISPLAY_ONLY]
        return {"plan": {"accepted": accepted, "skipped": skipped, "display_only": display_only, "stub": STUBS["plan"]}}

    def dispatch(state: RunState):
        accepted = state["plan"]["accepted"]
        if not accepted:
            return "emit"
        return [Send(node, {"ticker": t}) for t in accepted for node in ("filings_agent", "altdata_agent")]

    # --- filings agent (real) ----------------------------------------------------------------------------------

    def filings_agent(task: dict) -> dict:
        ticker = task["ticker"]
        name = lookup(ticker)
        res: dict = {"ticker": ticker, "agent": "filings", "status": "ok", "errors": []}
        if name.family == "foreign":
            res["status"] = (
                "skipped: foreign filers (20-F, 6-K) have no automatic results-filing marker; use "
                "`brief --ticker ... --accession ...`"
            )
            return {"results": [res]}
        try:
            cik = ciks.get(ticker)
            if cik is None:
                raise SelectionError(f"{ticker} is not in the SEC's ticker list")
            filings = deps.edgar.filings(cik, ALL_FORMS)
            try:
                filing = pick_brief_filing(filings, None)
                text = load_filing_text(deps.edgar, deps.store, filing)
                brief = brief_graph.invoke(
                    {
                        "ticker": ticker,
                        "accession": text.accession,
                        "form": text.form,
                        "source_url": text.url,
                        "text": text.text,
                        "published_at": text.published_at,
                        "retrieved_at": text.retrieved_at,
                    }
                )["brief"]
                res["brief"], res["filing"] = brief, _published(text)
            except SelectionError as exc:
                res["errors"].append(f"brief skipped: {exc}")
            if deps.include_diff:
                try:
                    new_f, old_f = pick_10k_pair(filings, None, None)
                    new, old = (
                        load_filing_text(deps.edgar, deps.store, new_f),
                        load_filing_text(deps.edgar, deps.store, old_f),
                    )
                    res["diff"] = diff_graph.invoke(
                        {"ticker": ticker, "new": filing_meta(new), "old": filing_meta(old)}
                    )["brief"]
                    res["diff_filing"] = _published(new)
                except SelectionError as exc:
                    res["errors"].append(f"diff skipped: {exc}")
        except Exception as exc:  # a branch boundary: one ticker's failure must not discard the others' paid work
            trace.get_current_span().record_exception(exc)
            res["status"] = f"failed: {type(exc).__name__}: {exc}"
        for part in ("brief", "diff"):
            if (res.get(part) or {}).get("stopped_on_budget"):
                res["stopped_on_budget"] = True
        return {"results": [res]}

    # --- alt-data agent (stub) ---------------------------------------------------------------------------------

    def altdata_agent(task: dict) -> dict:
        return {"results": [{"ticker": task["ticker"], "agent": "altdata", "status": "not_built", "errors": []}]}

    # --- join, budget stop, feature store ---------------------------------------------------------------------

    def join(state: RunState) -> dict:
        by: dict[str, dict] = {}
        for r in state.get("results", []):
            by.setdefault(r["ticker"], {})[r["agent"]] = r
        return {"by_ticker": by, "stopped_on_budget": any(r.get("stopped_on_budget") for r in state["results"])}

    def after_join(state: RunState) -> str:
        return "emit" if state.get("stopped_on_budget") else "feature_store"

    def feature_store(state: RunState) -> dict:
        feats: list[Feature] = []
        for ticker, agents in state["by_ticker"].items():
            r = agents.get("filings") or {}
            if r.get("brief") and r.get("filing"):
                feats += brief_features(ticker, r["filing"], r["brief"])
            if r.get("diff") and r.get("diff_filing"):
                feats += diff_features(ticker, r["diff_filing"], r["diff"])
        # A live run has no fixed past cutoff: what it fetched a moment ago is, by definition, known now. An explicit
        # as_of (a backtest) is strict: anything fetched after it is rejected.
        cutoff = state.get("as_of") or datetime.now(UTC)
        kept, rejected = point_in_time(feats, cutoff)
        return {"features": [f.to_dict() for f in kept], "feature_rejects": rejected, "feature_cutoff": cutoff}

    # --- score and reconcile (stubs) ---------------------------------------------------------------------------

    def score(state: RunState) -> dict:
        if deps.forward_dir is None:
            return {"score": {"status": "not_built", "note": STUBS["score"], "scores": {}, "ranking": []}}
        plan_ = state["plan"]
        names = [t for t in plan_["accepted"] if t not in plan_["display_only"]]  # display-only names are never scored
        return {"score": score_from_log(deps.forward_dir, names, state.get("feature_cutoff") or datetime.now(UTC))}

    def reconcile(state: RunState) -> dict:
        if deps.forward_dir is None:
            return {"reconcile": {"status": "not_built", "note": STUBS["reconcile"], "conflicts": []}}
        now = state.get("feature_cutoff") or datetime.now(UTC)
        by_ticker, score_, feats = state.get("by_ticker", {}), state.get("score", {}), state.get("features", [])
        return {"reconcile": reconcile_run(by_ticker, score_, feats, now)}

    # --- emit --------------------------------------------------------------------------------------------------

    def emit(state: RunState) -> dict:
        results = state.get("results", [])
        problems = []
        for r in results:
            if r["status"] not in ("ok", "not_built"):
                problems.append(f"{r['ticker']} {r['agent']}: {r['status']}")
            inner = [*r.get("errors", [])]
            for part in ("brief", "diff"):
                inner += (r.get(part) or {}).get("errors", [])
            problems += [f"{r['ticker']} {r['agent']}: {e}" for e in inner]
        if state.get("stopped_on_budget"):
            status = "stopped_on_budget"
        elif not state["plan"]["accepted"]:
            status = "nothing_to_run"
        elif problems:
            status = "partial"
        else:
            status = "complete"
        log = deps.budgeted.log
        used = {deps.models.subagent, *(deps.judge.ids() if deps.judge else [])}
        report = {
            "as_of_requested": state["as_of"].isoformat() if state.get("as_of") else None,
            "feature_cutoff": state["feature_cutoff"].isoformat() if state.get("feature_cutoff") else None,
            "status": status,
            "plan": state["plan"],
            "tickers": state.get("by_ticker", {}),
            "features": state.get("features", []),
            "feature_rejects": state.get("feature_rejects", []),
            "score": state.get("score", {"status": "not_run"}),
            "reconcile": state.get("reconcile", {"status": "not_run"}),
            "stubs": {k: v for k, v in STUBS.items() if deps.forward_dir is None or k not in ("score", "reconcile")},
            "problems": problems,
            "cost": {
                "spent_usd": deps.guard.spent_usd,
                "cap_usd": deps.guard.cap_usd,
                "calls": deps.guard.calls,
                "unverified_price_models": sorted(m for m in used if price_is_unverified(m)),
                "routed": sorted(
                    {f"{r.model} -> {r.served_model}" for r in log if r.served_model and r.served_model != r.model}
                ),
            },
        }
        return {"report": report}

    g = StateGraph(RunState)
    g.add_node("plan", traced_node("plan", plan, lambda s, u: {"accepted": len(u["plan"]["accepted"])}))
    g.add_node("filings_agent", traced_node("filings_agent", filings_agent, lambda s, u: {"ticker": s["ticker"]}))
    g.add_node("altdata_agent", traced_node("altdata_agent", altdata_agent, lambda s, u: {"ticker": s["ticker"]}))
    g.add_node("join", traced_node("join", join, lambda s, u: {"stopped_on_budget": u["stopped_on_budget"]}))
    g.add_node(
        "feature_store",
        traced_node(
            "feature_store",
            feature_store,
            lambda s, u: {"kept": len(u["features"]), "rejected": len(u["feature_rejects"])},
        ),
    )
    g.add_node("score", traced_node("score", score))
    g.add_node("reconcile", traced_node("reconcile", reconcile))
    g.add_node("emit", traced_node("emit", emit, lambda s, u: {"status": u["report"]["status"]}))

    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", dispatch, ["filings_agent", "altdata_agent", "emit"])
    g.add_edge("filings_agent", "join")
    g.add_edge("altdata_agent", "join")
    g.add_conditional_edges("join", after_join, {"emit": "emit", "feature_store": "feature_store"})
    g.add_edge("feature_store", "score")
    g.add_edge("score", "reconcile")
    g.add_edge("reconcile", "emit")
    g.add_edge("emit", END)
    return g.compile()


def run_pipeline(deps: RunDeps, tickers: list[str], *, as_of: datetime | None = None) -> dict:
    """Run the whole graph for ``tickers`` and return the report.

    ``as_of=None`` is a live run. An explicit ``as_of`` makes the point-in-time guard strict (see ``feature_store``).
    """
    graph = build_run_graph(deps)
    with run_span("equity.run", tickers=",".join(tickers)) as span:
        before = deps.guard.spent_usd
        out = graph.invoke({"tickers": list(tickers), "as_of": as_of, "results": []})
        report = out["report"]
        span.set_attribute("run.status", report["status"])
        span.set_attribute("run.cost_usd", deps.guard.spent_usd - before)
        span.set_attribute("run.llm_calls", deps.guard.calls)
        span.set_attribute("run.tickers_accepted", len(report["plan"]["accepted"]))
    return report
