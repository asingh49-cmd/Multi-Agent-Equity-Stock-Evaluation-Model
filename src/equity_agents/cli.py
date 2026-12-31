"""Command line entry point: ``python -m equity_agents <command>``.

Commands
    check   report which settings are present (names only, never values); ``--live`` also asks Gemini for its model list
    brief   build the cited brief for one earnings filing (8-K, 6-K)
    diff    compare the risk factors of two annual reports (10-K)
    run     the whole LangGraph pipeline for several tickers at once (alt-data, score and reconcile are stubs)
    dataset build   the earnings-event table (both targets) from EDGAR and Yahoo Finance; no model call, no cost
    dataset report  the naive baselines on a saved table, scored walk-forward
    model backtest  the transparent models against those baselines, walk-forward; no model call, no cost
    forward log     score the universe now and append it to the forward-test log (--dry-run to look first)
    forward grade   grade logged entries whose earnings release now has an outcome
    universe draw   fetch the index list once and fix the larger-universe build order (no model call)
    forward report  the graded results so far, and whether the log's hash chain is intact
    intraday pull   fetch Databento minute bars (priced first, hard cap, --dry-run to see the estimate only)
    intraday backtest  the pre-registered intraday-data experiment on reaction size
    crosscheck      spot-check saved Yahoo pulls against Alpha Vantage on a seeded sample (--dry-run draws only)
    performance build  copy the headline results from the saved reports into the committed file the dashboard reads
    fundamentals build  the five earnings-quality measures for every logged name, into the file the dashboard reads

Every command that calls a model runs under a hard cost cap (``--cap`` or ``LLM_COST_CAP_USD``), prints what it spent
against that cap, and exits non-zero if the run was cut short. Nothing here talks to a vendor SDK directly: it builds
the same graphs the tests run, with the same clients.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any, TextIO

from equity_agents import crosscheck as xc
from equity_agents import fundamentals as fnd
from equity_agents import fundamentals_file as fnd_file
from equity_agents import performance as perf
from equity_agents.backtest import (
    backtest_intraday,
    format_backtest,
    format_intraday,
    format_materiality,
    format_tree_family,
    intraday_table,
    materiality_table,
    run_backtest,
    run_tree_family,
)
from equity_agents.baselines import baseline_report, format_report
from equity_agents.brief import build_filings_graph
from equity_agents.config import load_env
from equity_agents.consensus import (
    CONSENSUS_DIR,
    ConsensusError,
    format_audit,
    format_validity,
    load_yahoo,
    match_rows,
    require_frozen,
    validity,
    yahoo_earnings,
)
from equity_agents.consensus import audit as consensus_audit
from equity_agents.consensus import fetch_and_save as consensus_fetch
from equity_agents.dashboard_data import load_street, name_rows, spotlight
from equity_agents.dataset import (
    DATASET_FILE,
    _gz,
    _stash,
    build_dataset,
    load_dataset,
    save_dataset,
    share_count_splits,
)
from equity_agents.diffbrief import build_diff_graph
from equity_agents.edgar import ALL_FORMS, EdgarClient, EdgarConfigError, validate_user_agent
from equity_agents.eps import quarterly_eps
from equity_agents.filings import load_filing_text
from equity_agents.forward import (
    ForwardLogError,
    append_entries,
    append_grades,
    format_forward,
    forward_report,
    grade_entries,
    graded_hashes,
    verify_chain,
)
from equity_agents.forward import load as load_forward
from equity_agents.forward import read_lines as read_forward_lines
from equity_agents.freeze import (
    AUDIT_ROWS,
    BIG_MOVE,
    audit_rows,
    canary_passed,
    format_freeze,
    freeze_report,
    sha256_file,
)
from equity_agents.intraday import DEFAULT_CAP_USD, PLAN, load_sessions, pull
from equity_agents.llm import (
    BudgetedClient,
    GeminiClient,
    JudgeModels,
    LLMClient,
    Models,
    ModelUnavailable,
)
from equity_agents.newsbrief import WINDOW_DAYS, build_news_graph, company_names, review_markdown
from equity_agents.prices import Fetcher, PricePull, load_pull, register_etfs, sector_etf
from equity_agents.pricing import BudgetGuard, cap_from_env, price_is_unverified
from equity_agents.runner import RunDeps, run_pipeline
from equity_agents.sample import (
    CONSTITUENTS_FILE,
    FROZEN_DATASET_SHA256,
    SAMPLE_DIR,
    SampleError,
    draw,
    fetch_and_save,
    http_get,
    load_constituents,
    load_order,
    load_studied,
    sample_etfs,
    save_order,
)
from equity_agents.sample import summary as sample_summary
from equity_agents.scoring import ScoringError, score_universe
from equity_agents.selection import SelectionError, filing_meta, pick_10k_pair, pick_brief_filing
from equity_agents.store import RawStore
from equity_agents.streetbeat import format_beat, run_beat
from equity_agents.streetforward import (
    MAX_EMPTY_SHARE,
    MAX_REVISED_SHARE,
    STREET_GRADES,
    STREET_LOG,
    blocked_pull,
    compare_pulls,
    fit_model,
    format_same_run,
    format_street,
    latest_entries,
    latest_fingerprints,
    live_pull,
    load_or_fit_model,
    make_bodies,
    previous_pull,
    replay_check,
    revision_check,
    street_report,
)
from equity_agents.streetforward import grade_entries as grade_street
from equity_agents.tavily import TavilyError, real_post, search_news
from equity_agents.tracing import TracedClient, run_traced_brief
from equity_agents.universe import EVALUATED, UNIVERSE

EXIT_OK = 0
EXIT_USAGE = 1  # bad arguments, missing settings, nothing found
EXIT_INCOMPLETE = 3  # the run finished but was cut short (budget, outage, missing section)

REQUIRED_ENV = {
    "GEMINI_API_KEY": "Google Gemini API key",
    "SEC_USER_AGENT": 'identifies you to the SEC, like "Your Name you@example.org"',
    "MODEL_ORCHESTRATOR": "Gemini model id for the supervisor tier",
    "MODEL_SUBAGENT": "Gemini model id for the agents that read filings",
    "MODEL_ROUTER": "Gemini model id for routing and triage",
}
OPTIONAL_ENV = {
    "MODEL_JUDGE": "faithfulness judge for one brief (set with MODEL_JUDGE_BULK to use --judge)",
    "MODEL_JUDGE_BULK": "faithfulness judge for high-volume runs (set with MODEL_JUDGE)",
    "LLM_COST_CAP_USD": "hard cap on spend per run in US dollars (default 5)",
    "TRACE_CONTENT": "set to 0 to record trace metadata only",
    "PHOENIX_TRACES_ENDPOINT": "where --trace sends spans (default http://localhost:6006/v1/traces)",
    "TAVILY_API_KEY": "Tavily news search; used only by `spotlightnews` (2 credits per company, 1,000 free a month)",
    "DATABENTO_API_KEY": "Databento minute bars; used only by `intraday pull`, which prices every request first",
    "ALPHA_VANTAGE_API_KEY": "Alpha Vantage second source; used only by `crosscheck` (25 requests a day free)",
}


class CliError(SelectionError):
    """A problem the user can fix; printed without a traceback."""


@dataclass
class Deps:
    """Everything with a side effect, so tests can swap it out."""

    edgar: Callable[[], AbstractContextManager[Any]] = EdgarClient
    llm: Callable[[Models, JudgeModels | None], LLMClient] | None = None  # None means the real Gemini client
    setup_tracing: Callable[[], Any] | None = None  # None means Phoenix export
    prices: Fetcher | None = None  # None means Yahoo Finance
    databento: Callable[[], Any] | None = None  # None means a real databento.Historical from DATABENTO_API_KEY
    now: Callable[[], datetime] | None = None  # None means the wall clock
    page: Callable[[str], bytes] | None = None  # None means a real HTTP GET (the constituent list)
    yahoo: Callable[[str], list[dict]] | None = None  # None means yfinance's earnings table (consensus)
    alphavantage: Callable[[str], Any] | None = None  # None means Alpha Vantage's EARNINGS endpoint with the key
    alphavantage_probe: Callable[[str, str], tuple[int, str, str]] | None = (
        None  # (function, symbol) -> status, type, body
    )
    sleep: Callable[[float], None] | None = None  # None means time.sleep (the pause between Yahoo pull attempts)
    tavily: Callable[[Any], Any] | None = None  # request body -> reply; None means Tavily's search, with the key


def _real_llm(models: Models, judge: JudgeModels | None) -> LLMClient:
    client = GeminiClient()
    client.validate(models, judge)  # stops with a clear error if an id is not usable with this key
    return client


# --- selecting filings --------------------------------------------------------------------------------------


def _cik(edgar: Any, ticker: str) -> int:
    cik = edgar.ticker_map().get(ticker.upper())
    if cik is None:
        raise CliError(f"{ticker.upper()} is not in the SEC's ticker list")
    return cik


# --- shared setup -------------------------------------------------------------------------------------------


def _env_has(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def _cap(arg: float | None) -> float:
    try:
        cap = arg if arg is not None else cap_from_env()
    except ValueError as exc:
        raise CliError(f"LLM_COST_CAP_USD is not a number: {exc}") from exc
    if cap <= 0:
        raise CliError("the cost cap must be positive")
    return cap


def _models(judge_wanted: bool) -> tuple[Models, JudgeModels | None]:
    try:
        models = Models.from_env()
        judge = JudgeModels.from_env()
    except ModelUnavailable as exc:
        raise CliError(str(exc)) from exc
    if judge_wanted and judge is None:
        raise CliError("--judge needs MODEL_JUDGE and MODEL_JUDGE_BULK in .env (see .env.example)")
    return models, (judge if judge_wanted else None)


# --- reporting ----------------------------------------------------------------------------------------------


def cost_report(guard: BudgetGuard, client: BudgetedClient, models_used: list[str]) -> list[str]:
    lines = [
        f"cost: ${guard.spent_usd:.4f} of the ${guard.cap_usd:.2f} cap ({guard.calls} model calls, "
        f"${guard.remaining_usd:.2f} left)"
    ]
    unverified = sorted({m for m in models_used if m and price_is_unverified(m)})
    if unverified:
        lines.append(
            f"note: no confirmed price for {', '.join(unverified)}; the cost above uses the rate on file in "
            "pricing.py and is an estimate"
        )
    routed = sorted(
        {f"{r.model} -> {r.served_model}" for r in client.log if r.served_model and r.served_model != r.model}
    )
    if routed:
        lines.append(f"note: the API answered some calls with a different model: {', '.join(routed)}")
    return lines


def brief_summary(brief: dict) -> list[str]:
    claims = brief["claims"]
    flagged = [c for c in claims if c.get("needs_review")]
    stab = brief.get("stability", {})
    stable = (
        f"{stab.get('in_every_run')} of {stab.get('sourced_claims')} sourced claims appeared in every one of "
        f"{stab.get('runs')} runs"
    )
    lines = [
        f"{brief['ticker']} {brief['form']} {brief['accession']}",
        f"claims: {len(claims)} verified, {len(brief.get('rejected', []))} rejected; "
        f"guidance: {brief.get('guidance', {}).get('direction', 'n/a')}; {stable}",
        f"faithfulness flag: {brief['faithfulness'].get('status', 'n/a')}"
        + (f", {len(flagged)} flagged for review" if brief["faithfulness"].get("status") == "ok" else ""),
    ]
    for c in claims:
        tag = "REVIEW" if c.get("needs_review") else "ok"
        if not c.get("faithfulness") and not c.get("needs_review"):
            tag = "-"
        lines.append(f"  [{tag:6}] {c['kind']:9} {c['claim']}")
        if c.get("needs_review"):
            lines.append(f"           judge: {c['faithfulness']['verdict']}: {c['faithfulness']['reason']}")
    for e in brief.get("errors", []):
        lines.append(f"  problem: {e}")
    return lines


def diff_summary(brief: dict) -> list[str]:
    acc = brief.get("accounting", {})
    counts = brief.get("counts", {})
    lines = [
        f"{brief['ticker']} risk factors, {brief['old_accession']} -> {brief['new_accession']}",
        f"code found: {counts.get('added', 0)} added, {counts.get('modified', 0)} modified, "
        f"{counts.get('removed', 0)} removed, {counts.get('unchanged', 0)} unchanged",
        f"described: {acc.get('described', 0)} of {acc.get('total', 0)}; skipped by the model: "
        f"{acc.get('skipped_by_model', 0)}; undescribed: {acc.get('undescribed', 0)}; "
        f"rejected claims: {len(brief.get('rejected', []))}",
        f"faithfulness flag: {brief['faithfulness'].get('status', 'n/a')}",
    ]
    for c in brief["claims"]:
        tag = "REVIEW" if c.get("needs_review") else "ok"
        lines.append(f"  [{tag:6}] {c['change']:8} {c['significance']:6} {c['claim']}")
        if c.get("needs_review"):
            lines.append(f"           judge: {c['faithfulness']['verdict']}: {c['faithfulness']['reason']}")
    for u in brief.get("undescribed", []):
        lines.append(f"  not described: {u['kind']}: {u['text'][:110]}")
    for e in brief.get("errors", []):
        lines.append(f"  problem: {e}")
    return lines


def run_summary(report: dict) -> list[str]:
    plan = report["plan"]
    lines = [f"run status: {report['status']}", f"tickers run: {', '.join(plan['accepted']) or 'none'}"]
    for s in plan["skipped"]:
        lines.append(f"  not run: {s['ticker']}: {s['reason']}")
    if plan["display_only"]:
        lines.append(f"  display-only (never scored or reported): {', '.join(plan['display_only'])}")
    for ticker, agents in report["tickers"].items():
        f = agents.get("filings", {})
        lines.append(f"{ticker}: filings agent {f.get('status', 'n/a')}")
        brief, diff = f.get("brief"), f.get("diff")
        if brief:
            flagged = sum(1 for c in brief["claims"] if c.get("needs_review"))
            lines.append(
                f"  results filing {brief['form']} {brief['accession']}: {len(brief['claims'])} claims verified, "
                f"{len(brief['rejected'])} rejected, {flagged} flagged for review; guidance: "
                f"{brief['guidance']['direction']}"
            )
        if diff:
            acc = diff["accounting"]
            lines.append(
                f"  risk factors {diff['old_accession']} -> {diff['new_accession']}: described "
                f"{acc['described']} of {acc['total']} changes, {len(diff['rejected'])} claims rejected"
            )
        lines.append(f"  alt-data agent: {agents.get('altdata', {}).get('status', 'n/a')}")
    lines.append(
        f"features: {len(report['features'])} kept, "
        f"{len(report['feature_rejects'])} rejected by the point-in-time guard"
    )
    sc = report["score"]
    if sc["status"] == "ok":
        counts = Counter(v["status"].split(":")[0] for v in sc["scores"].values())
        lines.append(
            "score: street-beat log, not ranked: "
            + (", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "no names")
            + f"; {sc['reading']}"
        )
    else:
        lines.append(
            f"score: {sc['status']}"
            + (" (nothing is ranked)" if sc["status"] == "not_built" else f": {sc.get('note', '')}")
        )
    rec = report["reconcile"]
    if rec["status"] == "ok":
        lines.append(f"reconcile: {len(rec['conflicts'])} flagged of {len(rec['checks'])} checks, nothing combined")
        lines += [f"  flagged: {c['ticker']}: {c['detail']}" for c in rec["conflicts"]]
    for prob in report["problems"]:
        lines.append(f"  problem: {prob}")
    return lines


def _incomplete(brief: dict) -> bool:
    return bool(brief.get("errors") or brief.get("stopped_on_budget"))


def _write_json(path: str, brief: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(brief, indent=2, default=str, ensure_ascii=False), encoding="utf-8")


# --- commands -----------------------------------------------------------------------------------------------


def cmd_check(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    problems = 0
    out.write("required settings (names only; values are never printed):\n")
    for name, what in REQUIRED_ENV.items():
        ok = _env_has(name)
        problems += not ok
        out.write(f"  {'set    ' if ok else 'MISSING'} {name}: {what}\n")
    out.write("optional settings:\n")
    for name, what in OPTIONAL_ENV.items():
        out.write(f"  {'set    ' if _env_has(name) else 'not set'} {name}: {what}\n")
    if _env_has("SEC_USER_AGENT"):
        try:
            validate_user_agent(os.environ["SEC_USER_AGENT"])
        except EdgarConfigError as exc:
            problems += 1
            out.write(f"problem: {exc}\n")
    judge_set = [n for n in ("MODEL_JUDGE", "MODEL_JUDGE_BULK") if _env_has(n)]
    if len(judge_set) == 1:
        problems += 1
        out.write("problem: set both MODEL_JUDGE and MODEL_JUDGE_BULK, or neither\n")
    if args.live and not problems:
        models, judge = _models(judge_wanted=bool(judge_set))
        (deps.llm or _real_llm)(models, judge)
        out.write("live: every configured model id is available to this key\n")
    out.write("ok\n" if not problems else f"{problems} problem(s)\n")
    return EXIT_OK if not problems else EXIT_USAGE


def _build_client(deps: Deps, models: Models, judge: JudgeModels | None, cap: float, trace: bool):
    raw = (deps.llm or _real_llm)(models, judge)
    guard = BudgetGuard(cap)
    budgeted = BudgetedClient(raw, guard)
    if trace:
        (deps.setup_tracing or _setup_tracing)()
    return (TracedClient(budgeted) if trace else budgeted), budgeted, guard


def _setup_tracing() -> Any:
    from equity_agents.tracing import setup_tracing

    try:
        return setup_tracing("equity-agents")
    except RuntimeError as exc:
        raise CliError(str(exc)) from exc


def cmd_brief(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    cap = _cap(args.cap)
    models, judge = _models(args.judge or args.judge_bulk)
    store = RawStore(Path(args.data_dir) / "raw")
    with deps.edgar() as edgar:
        filing = pick_brief_filing(edgar.filings(_cik(edgar, args.ticker), ALL_FORMS), args.accession)
        text = load_filing_text(edgar, store, filing)
    client, budgeted, guard = _build_client(deps, models, judge, cap, args.trace)
    graph = build_filings_graph(
        client, models, n_runs=args.runs, judge=judge, judge_bulk=args.judge_bulk, coverage_check=not args.no_coverage
    )
    state = {
        "ticker": args.ticker.upper(),
        "accession": text.accession,
        "form": text.form,
        "source_url": text.url,
        "text": text.text,
        "published_at": text.published_at,
        "retrieved_at": text.retrieved_at,
    }
    brief = run_traced_brief(graph, state, guard=guard)["brief"]
    out.write("\n".join(brief_summary(brief)) + "\n")
    used = [models.subagent, models.router, brief["models"].get("judge") or ""]
    out.write("\n".join(cost_report(guard, budgeted, used)) + "\n")
    if args.out:
        _write_json(args.out, brief)
        out.write(f"full brief written to {args.out}\n")
    return EXIT_INCOMPLETE if _incomplete(brief) else EXIT_OK


def cmd_diff(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    cap = _cap(args.cap)
    models, judge = _models(args.judge or args.judge_bulk)
    store = RawStore(Path(args.data_dir) / "raw")
    with deps.edgar() as edgar:
        new_f, old_f = pick_10k_pair(edgar.filings(_cik(edgar, args.ticker), ALL_FORMS), args.new, args.old)
        new, old = load_filing_text(edgar, store, new_f), load_filing_text(edgar, store, old_f)
    client, budgeted, guard = _build_client(deps, models, judge, cap, args.trace)
    graph = build_diff_graph(client, models, judge=judge, judge_bulk=args.judge_bulk)
    state = {"ticker": args.ticker.upper(), "new": filing_meta(new), "old": filing_meta(old)}
    brief = run_traced_brief(graph, state, guard=guard)["brief"]
    out.write("\n".join(diff_summary(brief)) + "\n")
    used = [models.subagent, brief["models"].get("judge") or ""]
    out.write("\n".join(cost_report(guard, budgeted, used)) + "\n")
    if args.out:
        _write_json(args.out, brief)
        out.write(f"full brief written to {args.out}\n")
    return EXIT_INCOMPLETE if _incomplete(brief) else EXIT_OK


def cmd_run(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    cap = _cap(args.cap)
    models, judge = _models(args.judge or args.judge_bulk)
    tickers = [x.strip().upper() for x in args.tickers.split(",") if x.strip()]
    if not tickers:
        raise CliError("--tickers needs at least one ticker, e.g. --tickers PRGS,NFLX")
    store = RawStore(Path(args.data_dir) / "raw")
    client, budgeted, guard = _build_client(deps, models, judge, cap, args.trace)
    with deps.edgar() as edgar:
        rd = RunDeps(
            edgar=edgar,
            store=store,
            client=client,
            budgeted=budgeted,
            models=models,
            judge=judge,
            judge_bulk=args.judge_bulk,
            n_runs=args.runs,
            include_diff=not args.no_diff,
            coverage_check=not args.no_coverage,
            forward_dir=_forward_dir_if_logged(args.data_dir),
        )
        report = run_pipeline(rd, tickers)
    out.write("\n".join(run_summary(report)) + "\n")
    out.write("\n".join(cost_report(guard, budgeted, [models.subagent, *(judge.ids() if judge else [])])) + "\n")
    if args.out:
        _write_json(args.out, report)
        out.write(f"full report written to {args.out}\n")
    if report["status"] == "nothing_to_run":
        sys.stderr.write("error: none of those tickers can run (see 'not run' above)\n")
        return EXIT_USAGE
    return EXIT_OK if report["status"] == "complete" else EXIT_INCOMPLETE


def dataset_summary(ds, paths: tuple[Path, Path] | None = None) -> list[str]:
    lines = [f"dataset: {len(ds.rows)} rows, {len(ds.diagnostics)} names built, since {ds.manifest.get('since')}"]
    cols = ("name", "rows", "sue ok", "ret ok", "multi", "intra", "Q4 drv", "pending")
    lines.append("  " + " ".join(f"{c:>7}" if i else f"{c:6}" for i, c in enumerate(cols)))
    for t, d in ds.diagnostics.items():
        vals = (d["rows"], d["sue_usable"], d["return_usable"], d["multiple_releases"], d["intraday"])
        vals += (d["eps_derived"], d["return_pending"])
        lines.append(f"  {t:6} " + " ".join(f"{v:>7}" for v in vals))
        if d["releases_unmatched_since"]:
            lines.append(f"         releases matching no quarter: {', '.join(d['releases_unmatched_since'])}")
        if d["quarters_with_eps_but_no_release_since"]:
            missing = ", ".join(d["quarters_with_eps_but_no_release_since"])
            lines.append(f"         quarters with EPS but no release: {missing}")
        if d["adjustments_ignored_as_not_splits"]:
            ign = ", ".join(f"{day} x{ratio}" for day, ratio in d["adjustments_ignored_as_not_splits"])
            lines.append(f"         ignored as not share splits: {ign}")
    for e in ds.excluded:
        lines.append(f"  not built: {e['ticker']}: {e['reason']}")
    for prob in ds.problems:
        lines.append(f"  problem: {prob}")
    if paths:
        lines.append(f"written: {paths[0]} and {paths[1]}")
    return lines


def _audit_lines(store: RawStore, rows: list) -> list[str]:
    """For each row to check by hand: the EPS the builder used and the filing it came from."""
    import gzip

    lines = []
    for r in rows:
        rec = store.get("edgar_companyfacts", r.ticker)
        pull = load_pull(store, r.ticker)
        if rec is None or pull is None:
            lines.append(f"  {r.ticker} {r.period_end}: stored facts or prices missing")
            continue
        real, _ = share_count_splits(pull.splits)
        pts = {p.period_end: p for p in quarterly_eps(json.loads(gzip.decompress(rec.read_bytes())), splits=real)}
        p = pts.get(r.period_end)
        prior = next((q for e, q in pts.items() if abs((r.period_end - e).days - 365) <= 10), None)
        lines.append(
            f"  {r.ticker} quarter ended {r.period_end}: EPS {p.eps if p else 'n/a'} (filing {r.eps_accession}, filed "
            f"{r.eps_filed}); same quarter a year earlier {prior.eps if prior else 'n/a'}; "
            f"SUE {r.sue_value:+.2f} = {r.sue_label}" + (" [Q4 derived]" if r.eps_derived else "")
        )
    return lines


def _freeze(args: argparse.Namespace, directory: Path, out: TextIO) -> int:
    ds = load_dataset(directory)
    order = load_order(Path(args.data_dir) / "universe") if args.sample else {"order": []}
    sectors = {e["ticker"]: e["sector"] for e in order["order"]}
    rep = freeze_report(ds.rows, sectors, ds.excluded)
    out.write("\n".join(format_freeze(rep)) + "\n")
    out.write(f"\nrows to check by hand against the filings ({AUDIT_ROWS}, seeded):\n")
    out.write("\n".join(_audit_lines(RawStore(Path(args.data_dir) / "raw"), audit_rows(ds.rows))) + "\n")
    out.write(f"\nreactions above {BIG_MOVE:.0%}:\n")
    for m in rep["moves_over_40_percent"]:
        out.write(f"  {m['ticker']} released {m['release']}: {m['excess_return']:+.1%}\n")
    path = directory / DATASET_FILE
    rep["dataset_sha256"] = sha256_file(path)
    (directory / "freeze_report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    out.write(f"\ndataset sha256: {rep['dataset_sha256']}\n")
    return EXIT_OK if canary_passed(rep) else EXIT_INCOMPLETE


def cmd_dataset(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    directory = Path(args.data_dir) / "datasets"
    if args.sample:
        directory = directory / SAMPLE_DIR
    if args.action == "report":
        ds = load_dataset(args.path or directory)
        out.write("\n".join(dataset_summary(ds)) + "\n")
        out.write("\n".join(format_report(baseline_report(ds.rows))) + "\n")
        return EXIT_OK
    if args.action == "freeze":
        return _freeze(args, directory, out)
    try:
        since = date.fromisoformat(args.since)
    except ValueError as exc:
        raise CliError(f"--since must be a date like 2017-01-01: {exc}") from exc
    tickers = (
        [x.strip().upper() for x in args.tickers.split(",") if x.strip()]
        if args.tickers
        else [n.ticker for n in UNIVERSE.values() if n.role == EVALUATED]
    )
    kwargs: dict[str, Any] = {"since": since}
    if args.sample:
        if args.tickers:
            raise CliError("--sample builds the committed order; it cannot be combined with --tickers")
        order = load_order(Path(args.data_dir) / "universe")
        tickers = [e["ticker"] for e in order["order"]]
        kwargs.update(
            etfs={e["ticker"]: e["etf"] for e in order["order"]},
            keep_first=order["target_names"],
            min_sue_rows=order["min_sue_rows"],
        )
    if not tickers:
        raise CliError("--tickers needs at least one ticker")
    store = RawStore(Path(args.data_dir) / "raw")
    if deps.prices is not None:
        kwargs["fetcher"] = deps.prices
    if deps.now is not None:
        kwargs["now"] = deps.now()
    with deps.edgar() as edgar:
        ds = build_dataset(edgar, store, tickers, **kwargs)
    if not ds.rows:
        out.write("\n".join(dataset_summary(ds)) + "\n")
        sys.stderr.write("error: no rows were built (see above)\n")
        return EXIT_USAGE
    paths = save_dataset(ds, directory)
    out.write("\n".join(dataset_summary(ds, paths)) + "\n")
    out.write("\n".join(format_report(baseline_report(ds.rows))) + "\n")
    return EXIT_INCOMPLETE if ds.problems else EXIT_OK


DEFAULT_SINCE = "2017-01-01"


def _stored_pulls(store: RawStore, tickers: set[str]) -> dict[str, PricePull]:
    pulls: dict[str, PricePull] = {}
    for sym in sorted(tickers | {sector_etf(t) for t in tickers}):
        pull = load_pull(store, sym)
        if pull is None:
            raise CliError(f"no stored price pull for {sym}; run `python -m equity_agents dataset build` first")
        pulls[sym] = pull
    return pulls


def _backtest_sample(args: argparse.Namespace, out: TextIO) -> int:
    """The larger-universe replication on the frozen dataset: new names only (primary), then pooled with the nine."""
    root = Path(args.data_dir)
    path = root / "datasets" / SAMPLE_DIR / DATASET_FILE
    sha = sha256_file(path)
    if sha != FROZEN_DATASET_SHA256:
        raise CliError(f"{path} is not the frozen dataset (sha256 {sha[:16]}...); refusing to run the replication")
    register_etfs(sample_etfs(root / "universe"))
    new = load_dataset(path)
    nine = load_dataset(root / "datasets")
    store = RawStore(root / "raw")
    built = max(datetime.fromisoformat(new.manifest["built_at"]), datetime.fromisoformat(nine.manifest["built_at"]))
    result: dict = {"dataset_sha256": sha}
    sets = (
        ("PRIMARY: the new names only", new.rows),
        ("secondary, pooled with the nine already seen", [*new.rows, *nine.rows]),
    )
    for label, rows in sets:
        pulls = _stored_pulls(store, {r.ticker for r in rows})
        report = run_backtest(rows, pulls, built)
        report["tree_family"] = run_tree_family(rows, pulls, built)
        report["materiality"] = materiality_table(report)
        key = "primary" if label.startswith("PRIMARY") else "pooled"
        result[key] = report
        out.write(f"\n===== {label} ({len(rows)} rows) =====\n")
        out.write("\n".join(format_backtest(report)) + "\n")
        out.write("\n".join(format_tree_family(report["tree_family"])) + "\n")
        out.write("\n".join(format_materiality(report["materiality"])) + "\n")
    target = root / "models" / "backtest_sample.json"
    _write_json(str(target), result)
    out.write(f"\nfull report written to {target}\n")
    rejects = result["primary"]["signals"]["guard_rejects"] + result["pooled"]["signals"]["guard_rejects"]
    return EXIT_INCOMPLETE if rejects else EXIT_OK


def cmd_model(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    if args.sample:
        return _backtest_sample(args, out)
    ds = load_dataset(Path(args.data_dir) / "datasets")
    store = RawStore(Path(args.data_dir) / "raw")
    pulls = _stored_pulls(store, {r.ticker for r in ds.rows})
    built = datetime.fromisoformat(ds.manifest["built_at"])
    report = run_backtest(ds.rows, pulls, built)
    report["tree_family"] = run_tree_family(ds.rows, pulls, built)
    out.write("\n".join(format_backtest(report)) + "\n")
    out.write("\n".join(format_tree_family(report["tree_family"])) + "\n")
    path = Path(args.data_dir) / "models" / "backtest.json"
    _write_json(str(path), report)
    out.write(f"full report written to {path}\n")
    return EXIT_INCOMPLETE if report["signals"]["guard_rejects"] else EXIT_OK


def _fresh_dataset(args: argparse.Namespace, deps: Deps, now: datetime):
    store = RawStore(Path(args.data_dir) / "raw")
    kwargs: dict[str, Any] = {"since": date.fromisoformat(DEFAULT_SINCE), "now": now}
    if deps.prices is not None:
        kwargs["fetcher"] = deps.prices
    tickers = [n.ticker for n in UNIVERSE.values() if n.role == EVALUATED]
    with deps.edgar() as edgar:
        ds = build_dataset(edgar, store, tickers, **kwargs)
    return ds, store


def _entry_lines(bodies: list[dict]) -> list[str]:
    scored = sorted((b for b in bodies if not b["skipped"]), key=lambda b: b["rank_sue"])
    lines = [f"  {'rank':>4} {'name':6} {'score':>7} {'class':6} {'pred 5d excess':>14}  signals"]
    for b in scored:
        sig = ", ".join(f"{k}={v:+.2f}" for k, v in b["signals"].items())
        lines.append(
            f"  {b['rank_sue']:>4} {b['ticker']:6} {b['score_sue']:>+7.3f} {b['pred_class']:6} "
            f"{b['pred_excess_return']:>+14.2%}  {sig}"
        )
    for b in bodies:
        if b["skipped"]:
            lines.append(f"  skipped {b['ticker']}: {b['skipped']}")
    return lines


def cmd_forward(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    directory = Path(args.data_dir) / "forward_log"
    entries, grades = load_forward(directory)
    problems = verify_chain(entries)
    if args.action == "report":
        out.write("\n".join(format_forward(forward_report(entries, grades), problems)) + "\n")
        return EXIT_INCOMPLETE if problems else EXIT_OK
    if problems:
        raise CliError("the forward log's hash chain is broken, so nothing was written: " + "; ".join(problems[:2]))
    clock = deps.now or (lambda: datetime.now(UTC))
    ds, store = _fresh_dataset(args, deps, clock())
    if ds.problems:
        out.write("\n".join(f"problem: {p}" for p in ds.problems) + "\n")
        out.write("a name failed to fetch, so the log was not touched (a partial fetch would look like a skip)\n")
        return EXIT_INCOMPLETE
    built = datetime.fromisoformat(ds.manifest["built_at"])
    if args.action == "grade":
        new = grade_entries(entries, ds.rows, graded_hashes(grades), clock())
        append_grades(directory, new)
        out.write(f"graded {len(new)} entr{'y' if len(new) == 1 else 'ies'} this time\n")
        out.write("\n".join(format_forward(forward_report(entries, [*grades, *new]), problems)) + "\n")
        return EXIT_OK
    pulls = _stored_pulls(store, {r.ticker for r in ds.rows})
    bodies = score_universe(ds.rows, pulls, clock(), dataset_built_at=built)
    out.write("\n".join(_entry_lines(bodies)) + "\n")
    if args.dry_run:
        out.write("dry run: nothing was written\n")
        return EXIT_OK
    written = append_entries(directory, bodies)
    out.write(f"appended {len(written)} entries to {directory / 'log.jsonl'}\n")
    return EXIT_OK


def _databento_client(deps: Deps) -> Any:
    if deps.databento is not None:
        return deps.databento()
    key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if not key:
        raise CliError("DATABENTO_API_KEY is not set; add it to .env (see README) and run `check`")
    import databento

    return databento.Historical(key)


def cmd_universe(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    directory = Path(args.data_dir) / "universe"
    if not (directory / CONSTITUENTS_FILE).exists():
        manifest = fetch_and_save(directory, deps.page or http_get, now=deps.now() if deps.now else None)
        out.write(
            f"fetched the constituent list once: {manifest['constituents']} names, "
            f"page sha256 {manifest['raw_page_sha256'][:16]}..., csv sha256 {manifest['csv_sha256'][:16]}...\n"
        )
    constituents = load_constituents(directory)
    with deps.edgar() as edgar:
        ciks = edgar.ticker_map()
    studied = [n.ticker for n in UNIVERSE.values() if n.role == EVALUATED]
    result = draw(constituents, ciks, studied)
    path = save_order(directory, result)
    out.write("\n".join(sample_summary(result)) + "\n")
    out.write(f"written: {path}\n")
    return EXIT_OK


def cmd_consensus(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """The street-surprise experiment's data step (docs/eval_log.md, 2026-12-26): fetch once, then audit."""
    root = Path(args.data_dir)
    directory = root / CONSENSUS_DIR
    sample_path = root / "datasets" / SAMPLE_DIR / DATASET_FILE
    sha = sha256_file(sample_path)
    if sha != FROZEN_DATASET_SHA256:
        raise CliError(f"{sample_path} is not the frozen dataset (sha256 {sha[:16]}...); refusing to run")
    new = load_dataset(sample_path)
    nine = load_dataset(root / "datasets")
    if args.action == "fetch":
        tickers = sorted({r.ticker for r in new.rows} | {r.ticker for r in nine.rows})
        now = deps.now() if deps.now else None
        manifest = consensus_fetch(directory, tickers, deps.yahoo or yahoo_earnings, now=now)
        out.write(
            f"fetched once: {manifest['rows']} rows for {manifest['names_with_rows']} of {manifest['names_requested']} "
            f"names; empty: {manifest['names_empty'] or 'none'}; failed: {manifest['names_failed'] or 'none'}\n"
            f"sha256 {manifest['sha256']}\n"
        )
        return EXIT_INCOMPLETE if manifest["names_failed"] else EXIT_OK
    yahoo, manifest = load_yahoo(directory)
    require_frozen(manifest)
    at = datetime.fromisoformat(manifest["retrieved_at"])
    if args.action == "beat":
        result = {"yahoo_sha256": manifest["sha256"], "dataset_sha256": sha}
        for key, label, rows in (
            ("primary", "PRIMARY: the new names only", new.rows),
            ("pooled", "secondary, pooled with the nine", [*new.rows, *nine.rows]),
        ):
            srows = match_rows(rows, yahoo)[0]
            if not validity(srows)["passed"]:
                raise CliError("the validity check does not pass, so the beat test is not run (pre-registered)")
            if not consensus_audit(rows, yahoo, at)["canary_passed"]:
                raise CliError("the leakage canary failed, so the beat test is not run (pre-registered)")
            result[key] = run_beat(srows, yahoo, at)
            out.write("\n".join(format_beat(label, result[key])) + "\n")
        _write_json(str(root / "models" / "consensus_beat.json"), result)
        guard = result["primary"]["guard_rejects"] + result["pooled"]["guard_rejects"]
        return EXIT_INCOMPLETE if guard else EXIT_OK
    if args.action == "validity":
        result = {"yahoo_sha256": manifest["sha256"], "dataset_sha256": sha}
        for key, label, rows in (
            ("primary", "PRIMARY: the new names only", new.rows),
            ("pooled", "secondary, pooled with the nine", [*new.rows, *nine.rows]),
        ):
            result[key] = validity(match_rows(rows, yahoo)[0])
            out.write("\n".join(format_validity(label, result[key])) + "\n")
        _write_json(str(root / "models" / "consensus_validity.json"), result)
        return EXIT_OK if result["primary"]["passed"] else EXIT_INCOMPLETE
    out.write(f"consensus file sha256 {manifest['sha256']} (retrieved {manifest['retrieved_at']})\n")
    result = {"yahoo_sha256": manifest["sha256"], "dataset_sha256": sha}
    for key, label, rows in (
        ("primary", "PRIMARY: the new names only", new.rows),
        ("pooled", "secondary, pooled with the nine", [*new.rows, *nine.rows]),
    ):
        a = consensus_audit(rows, yahoo, at)
        result[key] = a
        out.write("\n".join(format_audit(label, a)) + "\n")
    _write_json(str(root / "models" / "consensus_audit.json"), result)
    return EXIT_OK if result["primary"]["canary_passed"] and result["pooled"]["canary_passed"] else EXIT_INCOMPLETE


def _street_tickers(root: Path) -> list[str]:
    """The pre-registered universe: the 386 drawn names plus the nine in the original dataset (not the two foreign
    filers that were never built)."""
    order = load_order(root / "universe")["order"]
    return sorted({e["ticker"] for e in order} | set(load_studied(root / "universe")))


def _forward_dir_if_logged(data_dir: str) -> Path | None:
    """The forward-log folder if it holds a street-beat log, so the run graph's score reads it; else None (a stub)."""
    d = Path(data_dir) / "forward_log"
    return d if (d / STREET_LOG).is_file() else None


def _pull_time(path: Path) -> datetime:
    return datetime.strptime(path.stem.removeprefix("pull_"), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def cmd_streetforward(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """The street-beat forward log (docs/eval_log.md, 2026-12-27): log before a release, grade after it."""
    root = Path(args.data_dir)
    directory = root / "forward_log"
    entries = read_forward_lines(directory / STREET_LOG)
    grades = read_forward_lines(directory / STREET_GRADES)
    problems = verify_chain(entries)
    if args.action == "report":
        out.write("\n".join(format_street(street_report(entries, grades), problems)) + "\n")
        return EXIT_INCOMPLETE if problems else EXIT_OK
    if problems:
        raise CliError("the street-beat log's hash chain is broken, so nothing was written: " + "; ".join(problems[:2]))
    clock = deps.now or (lambda: datetime.now(UTC))
    sleep = deps.sleep or time.sleep
    tickers = _street_tickers(root)
    fetch = deps.yahoo or partial(yahoo_earnings, include_future=True)
    already = {g["entry_hash"] for g in grades}
    seen = latest_entries(entries)
    loaded: dict[str, Any] = {}

    def fit() -> dict:
        sample_path = root / "datasets" / SAMPLE_DIR / DATASET_FILE
        if sha256_file(sample_path) != FROZEN_DATASET_SHA256:
            raise CliError(f"{sample_path} is not the frozen dataset; refusing to fit the model")
        pooled = [*load_dataset(sample_path).rows, *load_dataset(root / "datasets").rows]
        frozen, manifest = load_yahoo(root / CONSENSUS_DIR)
        require_frozen(manifest)
        return fit_model(pooled, frozen, datetime.fromisoformat(manifest["retrieved_at"]), manifest["sha256"])

    def judge(live: dict, pull: dict, now: datetime) -> dict:
        """What the guard will see for this pull: how many entries (grade) or names (log) no longer match the log."""
        if args.action == "grade":
            replay = replay_check(entries, live, already)
            broken = sorted(h for h, ok in replay.items() if not ok)
            return {"replay": replay, "broken": broken, "bad": len(broken), "base": len(replay)}
        if "model" not in loaded:
            loaded["model"], loaded["info"] = load_or_fit_model(directory, fit, write=not args.dry_run)
        bodies, tally = make_bodies(
            now, live, loaded["model"], loaded["info"], pull, latest_fingerprints(entries), tickers, seen
        )
        n_rev, n_base, _ = revision_check(tally, seen, tickers)
        return {"bodies": bodies, "tally": tally, "bad": n_rev, "base": n_base}

    # Yahoo sometimes serves an alternate version of past figures. A pull whose history no longer matches the log by
    # more than the guard's share is pulled again after a pause, up to ``--pull-attempts`` times; accepting revisions
    # means the operator has already judged the pull, so there is one attempt then.
    attempts = 1 if args.accept_revisions else max(1, args.pull_attempts)
    unit = "entries" if args.action == "grade" else "names"
    tried: list[tuple[str, int, int]] = []
    for attempt in range(1, attempts + 1):
        live, pull = live_pull(root / "consensus", tickers, fetch, clock())
        now = clock()
        out.write(f"pulled {pull['names']} of {len(tickers)} names; pull sha256 {pull['pull_sha256'][:16]}...\n")
        earlier = previous_pull(root / "consensus", datetime.fromisoformat(pull["pulled_at"]), exclude=pull["path"])
        if earlier is not None:
            minutes = (datetime.fromisoformat(pull["pulled_at"]) - _pull_time(earlier)).total_seconds() / 60
            out.write(format_same_run(compare_pulls(earlier, pull["path"]), minutes) + "\n")
        empty = blocked_pull(live, tickers)
        if empty or len(pull["failed"]) > MAX_EMPTY_SHARE * len(tickers):
            raise CliError(
                f"the pull looks blocked or broken ({len(empty)} names with no rows, {len(pull['failed'])} failed of "
                f"{len(tickers)}), so nothing was written"
            )
        if pull["failed"]:
            out.write(f"failed this time (left out of this run): {', '.join(sorted(pull['failed']))}\n")
        verdict = judge(live, pull, now)
        tried.append((pull["pull_sha256"][:12], verdict["bad"], verdict["base"]))
        if verdict["bad"] <= MAX_REVISED_SHARE * verdict["base"]:
            break
        if attempt < attempts:
            out.write(
                f"attempt {attempt} of {attempts}: {verdict['bad']} of {verdict['base']} {unit} no longer match "
                f"what was logged (more than {MAX_REVISED_SHARE:.0%}), which looks like Yahoo's alternate version; "
                f"waiting {args.pull_wait:.0f}s and pulling again\n"
            )
            sleep(args.pull_wait)
    if len(tried) > 1:
        out.write(
            "pull attempts: "
            + "; ".join(
                f"#{k} {sha} {bad} of {base} {unit} not matching" for k, (sha, bad, base) in enumerate(tried, 1)
            )
            + "\n"
        )
    tried_note = (
        f" (all {len(tried)} pulls had revised history: "
        + ", ".join(f"{bad} of {base}" for _, bad, base in tried)
        + ")"
        if len(tried) > 1
        else ""
    )
    if args.action == "grade":
        replay, broken = verdict["replay"], verdict["broken"]
        out.write(
            f"replay check: {len(replay) - len(broken)} of {len(replay)} ungraded entries reproduce from this pull\n"
            if replay
            else "replay check: no ungraded scored entries to replay\n"
        )
        if broken:
            who = {e["hash"]: e["ticker"] for e in entries}
            names = ", ".join(sorted({who[h] for h in broken})[:8])
            out.write(f"history revised since logging: {len(broken)} of {len(replay)} entries ({names})\n")
        if len(broken) > MAX_REVISED_SHARE * len(replay) and not args.accept_revisions:
            raise CliError(
                f"{len(broken)} of {len(replay)} logged entries cannot be reproduced from today's pull, more than "
                f"{MAX_REVISED_SHARE:.0%}: Yahoo's past figures moved, so nothing was graded{tried_note}. Rerun with "
                "--accept-revisions only if the revision is real (the grades will say the pull did not reproduce them)"
            )
        hold = set() if args.accept_revisions else set(broken)
        if hold:
            out.write(f"held, not graded this time: {len(hold)} entries whose history no longer reproduces\n")
        new = grade_street(entries, live, already, now, hold=hold, pull_sha256=pull["pull_sha256"], replay=replay)
        if not args.dry_run:
            append_grades(directory, new, STREET_GRADES)
        out.write(f"graded or excluded {len(new)} entr{'y' if len(new) == 1 else 'ies'} this time\n")
        out.write("\n".join(format_street(street_report(entries, [*grades, *new]), problems)) + "\n")
        return EXIT_OK

    info, bodies, tally = loaded["info"], verdict["bodies"], verdict["tally"]
    out.write(f"model {info['id']} (fitted on {info['trained_on_rows']} rows, never refit)\n")
    out.write("; ".join(f"{k} {v}" for k, v in sorted(tally.items())) or "nothing to log")
    out.write("\n")
    moved = [
        b
        for b in bodies
        if not b.get("skipped") and seen.get(b["ticker"]) and seen[b["ticker"]].get("signals") != b["signals"]
    ]
    for b in moved[:6]:
        old = seen[b["ticker"]]["signals"]
        diff = ", ".join(f"{k} {old.get(k)} -> {v}" for k, v in b["signals"].items() if old.get(k) != v)
        out.write(
            f"  changed signals {b['ticker']:6} {diff}{'  [revised history]' if b.get('revised_history') else ''}\n"
        )
    n_rev, n_base = verdict["bad"], verdict["base"]
    too_many = n_rev > MAX_REVISED_SHARE * n_base
    if n_rev:
        out.write(f"revised history: {n_rev} of {n_base} names had their signals move with no new reported quarter\n")
    if too_many and not args.accept_revisions:
        raise CliError(
            f"{n_rev} of {n_base} names have revised history, more than {MAX_REVISED_SHARE:.0%}: Yahoo's past figures "
            f"moved, so nothing was written{tried_note}. Look at the raw pulls, then rerun with --accept-revisions if "
            "it is real (the entries will be labelled)"
        )
    for b in [b for b in bodies if not b.get("skipped")][:8]:
        out.write(
            f"  {b['ticker']:6} expected {b['expected_day']}  P(beat) {b['p_beat']:.2f}  "
            f"own rate last 8 {b['baselines']['own_rate_recent_8']:.2f}\n"
        )
    if args.dry_run:
        out.write("dry run: nothing was written\n")
        return EXIT_OK
    written = append_entries(directory, bodies, STREET_LOG)
    out.write(f"appended {len(written)} entries to {directory / STREET_LOG}\n")
    return EXIT_OK


def _crosscheck_probes(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """Ask Alpha Vantage's other endpoints one question each, report only what shape the answer has, keep it locally."""
    root = Path(args.data_dir)
    ledger_dir = root / "crosscheck"
    clock = deps.now or (lambda: datetime.now(UTC))
    functions = [f.strip().upper() for f in args.probe]
    bad = [f for f in functions if f not in xc.PROBE_FUNCTIONS]
    if bad:
        raise CliError(f"--probe takes one of {', '.join(xc.PROBE_FUNCTIONS)}, not {', '.join(bad)}")
    used = xc.ledger_used(ledger_dir, clock())
    if used + len(functions) > xc.DAILY_QUOTA:
        raise CliError(
            f"{len(functions)} more requests would pass the {xc.DAILY_QUOTA} a day this command has counted "
            f"({used} in the last 24 hours). Wait"
        )
    symbol = args.probe_symbol.strip().upper()
    if deps.alphavantage_probe is not None:
        get = deps.alphavantage_probe
    else:
        key = os.environ.get("ALPHA_VANTAGE_API_KEY", "").strip()
        if not key:
            raise CliError("ALPHA_VANTAGE_API_KEY is not set; add it to .env and run `check`")

        def get(function: str, sym: str) -> tuple[int, str, str]:
            return xc.http_probe(key, function, sym)

    for i, function in enumerate(functions):
        if i and deps.alphavantage_probe is None:
            time.sleep(xc.PAUSE_SECONDS)
        now = clock()
        xc.ledger_add(ledger_dir, now, 1)
        status, ctype, body = get(function, symbol)
        summary = xc.summarize_probe(function, status, ctype, body)
        path = xc.save_probe(ledger_dir, function, symbol, body, now)
        out.write(
            f"{function} for {symbol}: {json.dumps(summary, sort_keys=True)}\n  raw answer saved locally: {path}\n"
        )
        if summary.get("outcome") == "refused":
            out.write("STOPPED: Alpha Vantage refused a request; no more were sent\n")
            return EXIT_INCOMPLETE
    return EXIT_OK


def cmd_crosscheck(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    root = Path(args.data_dir)
    if args.probe:
        return _crosscheck_probes(args, deps, out)
    paths = [Path(x) for x in args.pull] or sorted((root / "consensus" / "live").glob("pull_*.json"))[-1:]
    if not paths:
        raise CliError(
            f"no saved Yahoo pull under {root / 'consensus' / 'live'}; run `streetforward log --dry-run` first"
        )
    labels = [p.stem for p in paths]
    if len(set(labels)) != len(labels):
        raise CliError("two of the pulls have the same file name; give each pull a different file")
    pulls = {lab: xc.load_pull(p) for lab, p in zip(labels, paths, strict=True)}
    clock = deps.now or (lambda: datetime.now(UTC))
    now = clock()
    try:
        since = date.fromisoformat(args.since)
    except ValueError:
        raise CliError(f"--since must be a date like 2024-01-01, not {args.since!r}") from None
    base = pulls[labels[0]]
    changed: set[str] = set()
    for lab in labels[1:]:
        changed |= xc.changed_names(base, pulls[lab], since)
    universe = sorted(set.intersection(*(set(p) for p in pulls.values())))
    if args.tickers:
        sample = xc.choose_sample(universe, args.tickers.split(","))
        out.write(
            f"chosen: {len(sample['names'])} names, not drawn, from {sample['universe']} names in every pull\n"
            f"names: {', '.join(sample['names'])}\n"
        )
    else:
        seen = xc.seen_names(root / "crosscheck") if args.exclude_seen else ()
        sample = xc.draw_sample(universe, sorted(changed), n=args.n, seed=args.seed, exclude=seen)
        seen_note = f" ({sample['excluded_seen']} seen before, excluded)" if args.exclude_seen else ""
        out.write(
            f"draw: {len(sample['names'])} names, seed {sample['seed']}, from {sample['universe']} names in every "
            f"pull{seen_note}; {sample['disagreeing_names']} disagree between the pulls since {since}, "
            f"{len(sample['from_disagreeing'])} of them drawn\n"
            f"names: {', '.join(sample['names'])}\n"
        )
    ledger_dir = root / "crosscheck"
    used = xc.ledger_used(ledger_dir, now)
    out.write(
        f"requests this command has made in the last 24 hours: {used} of {xc.DAILY_QUOTA} (the free daily quota)\n"
    )
    if args.dry_run:
        out.write("dry run: no request was made\n")
        return EXIT_OK
    if used + len(sample["names"]) > xc.DAILY_QUOTA:
        raise CliError(
            f"{len(sample['names'])} more requests would pass the {xc.DAILY_QUOTA} a day this command has counted "
            f"({used} in the last 24 hours; calls made by hand are not counted unless added to the ledger). "
            "Use a smaller --n, or wait"
        )
    if deps.alphavantage is not None:
        fetch = deps.alphavantage
    else:
        key = os.environ.get("ALPHA_VANTAGE_API_KEY", "").strip()
        if not key:
            raise CliError("ALPHA_VANTAGE_API_KEY is not set; add it to .env and run `check`")
        fetch = xc.http_fetch(key)
    raw: dict[str, Any] = {}
    calls = [0]

    def recording(symbol: str):
        payload = fetch(symbol)
        if isinstance(payload, dict) and not any(k in payload for k in xc.REFUSAL_KEYS):
            raw[symbol] = payload
        return payload

    def counted() -> None:
        calls[0] += 1
        xc.ledger_add(ledger_dir, clock(), 1)

    pause = 0.0 if deps.alphavantage is not None else xc.PAUSE_SECONDS
    rep = xc.run_crosscheck(pulls, sample, recording, since, pause=pause, on_request=counted)
    rep["pulls"] = {lab: str(p) for lab, p in zip(labels, paths, strict=True)}
    path = xc.save_report(ledger_dir, rep, raw, now)
    out.write("\n".join(xc.format_report(rep)) + "\n")
    out.write(f"report and Alpha Vantage's answers saved locally (not committed): {path}\n")
    return EXIT_OK if rep["complete"] else EXIT_INCOMPLETE


def cmd_performance(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """Write data/performance/results.json from the saved experiment reports. Copies, never recomputes."""
    now = (deps.now or (lambda: datetime.now(UTC)))()
    doc = perf.build(Path(args.data_dir) / "models", now)
    rows = sum(len(s["rows"]) for g in doc["groups"] for s in g["sections"])
    if args.dry_run:
        out.write(f"dry run: {rows} comparisons from {len(doc['sources'])} reports; nothing written\n")
        return EXIT_OK
    path = perf.save(doc, args.data_dir)
    out.write(f"{rows} comparisons from {len(doc['sources'])} reports written to {path}\n")
    for s in doc["sources"]:
        out.write(f"  {s['report']}  sha256 {s['sha256'][:12]}\n")
    return EXIT_OK


def cmd_fundamentals(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """Write data/fundamentals/latest.json: the five measures for every name in the forward log, from saved SEC facts.

    Names with no saved facts are listed and left out. ``--fetch`` downloads the missing ones from the SEC (one
    request per name, at the SEC's polite rate, identified by SEC_USER_AGENT); ``--dry-run`` says what it would do and
    sends nothing."""
    import gzip

    now = (deps.now or (lambda: datetime.now(UTC)))()
    as_of = date.fromisoformat(args.as_of) if args.as_of else now.date()
    if args.tickers:
        tickers = sorted({t.strip().upper() for t in args.tickers.split(",") if t.strip()})
    else:
        view = load_street(Path(args.log_dir))
        if not view.entries:
            raise CliError(f"nothing is logged in {args.log_dir}")
        tickers = sorted({e["ticker"] for e in view.entries})
    store = RawStore(Path(args.data_dir) / "raw")

    def saved() -> dict[str, dict]:
        found = {}
        for t in tickers:
            rec = store.get("edgar_companyfacts", t)
            if rec is not None:
                found[t] = json.loads(gzip.decompress(rec.read_bytes()))
        return found

    facts = saved()
    missing = [t for t in tickers if t not in facts]
    failed: list[str] = []
    if missing and args.fetch:
        if args.dry_run:
            out.write(f"dry run: would fetch {len(missing)} names from the SEC; nothing sent\n")
        else:
            with deps.edgar() as edgar:
                ciks = edgar.ticker_map()
                for t in missing:
                    cik = ciks.get(t)
                    if cik is None:
                        failed.append(f"{t}: not in the SEC's ticker list")
                        continue
                    try:
                        _stash(store, "edgar_companyfacts", t, _gz(edgar.company_facts(cik)), f"edgar:facts:{cik}", now)
                    except Exception as exc:  # one name's outage must not stop the rest; it is reported
                        failed.append(f"{t}: {type(exc).__name__}")
            facts = saved()
            missing = [t for t in tickers if t not in facts]
    doc = fnd_file.build_document(facts, as_of, now)
    counts = {k: sum(1 for n in doc["names"].values() if n[k] is not None) for k in fnd.MEASURES}
    out.write(f"{len(facts)} of {len(tickers)} names have saved SEC facts; as of {as_of}\n")
    for k, n in counts.items():
        out.write(f"  {k}: {n} names\n")
    if missing:
        shown = ", ".join(missing[:15]) + (f" and {len(missing) - 15} more" if len(missing) > 15 else "")
        out.write(f"left out, no saved facts ({len(missing)}): {shown}\n")
    for line in failed:
        out.write(f"  fetch failed: {line}\n")
    if args.dry_run:
        out.write("dry run: nothing written\n")
        return EXIT_OK
    path = fnd_file.save(doc, args.data_dir)
    out.write(f"written to {path}\n")
    return EXIT_INCOMPLETE if failed else EXIT_OK


def cmd_spotlightnews(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    """News notes for the names on the spotlight page. Live-only: nothing here is evidence for the model."""
    now = (deps.now or (lambda: datetime.now(UTC)))()
    view = load_street(Path(args.log_dir))
    if not view.entries:
        raise CliError(f"nothing is logged in {args.log_dir}")
    if view.problems:
        raise CliError("the forward log's hash chain is broken; not choosing names from it: " + view.problems[0])
    if args.tickers:
        tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    else:
        spot = spotlight(name_rows(view.entries, view.grades, now))
        tickers = [c["ticker"] for c in spot["cards"]] if spot else []
    if not tickers:
        out.write("no release is ahead of the log, so there is nothing to look up\n")
        return EXIT_OK
    names = company_names(Path(args.data_dir) / "universe" / "sp500_constituents.csv")
    unknown = [t for t in tickers if t not in names]
    if unknown:
        raise CliError(f"no company name on file for {', '.join(unknown)} (data/universe/sp500_constituents.csv)")
    out.write(
        f"names: {', '.join(tickers)}\nTavily requests this run: up to {2 * len(tickers)} "
        "(2 per name: the allowlisted sites, then investor-relations pages; 1 credit each, basic depth)\n"
    )
    if args.dry_run:
        out.write("dry run: no search and no model call was made\n")
        return EXIT_OK
    if deps.tavily is not None:
        post = deps.tavily
    else:
        if not _env_has("TAVILY_API_KEY"):
            raise CliError("set TAVILY_API_KEY in .env (see .env.example)")
        post = real_post(os.environ["TAVILY_API_KEY"].strip())
    cap = _cap(args.cap)
    models, judge = _models(args.judge or args.judge_bulk)
    client, budgeted, guard = _build_client(deps, models, judge, cap, args.trace)
    graph = build_news_graph(
        client,
        models,
        partial(_search, post, args.days),
        judge=judge,
        judge_bulk=args.judge_bulk,
        window_days=args.days,
    )
    entries: dict[str, dict] = {}
    requests = 0
    for t in tickers:
        rec = graph.invoke({"ticker": t, "company": names[t], "now": now})["record"]
        requests += rec["search_requests"]
        entries[t] = rec
        out.write(
            f"{t}: {rec['items_found']} found, {len(rec['items_shown_to_model'])} shown to the model, "
            f"{len(rec['claims'])} kept, {len(rec['rejected'])} rejected, "
            f"{sum(1 for c in rec['claims'] if c['needs_review'])} flagged, "
            f"{rec['repair']['repaired']} repaired"
            + (f"; errors: {'; '.join(rec['errors'])}" if rec["errors"] else "")
            + "\n"
        )
        if rec["stopped_on_budget"]:
            out.write("stopping: a quota, rate or cost limit was hit\n")
            break
    result = {
        "kind": "spotlight_news",
        "generated_at": now.isoformat(),
        "live_only": True,
        "note": (
            "What a news search returned on the day it ran, written up under the citation contract. Not point-in-time "
            "data and never evidence for the model or the backtest."
        ),
        "window_days": args.days,
        "tavily": {"requests": requests, "topic": "news", "search_depth": "basic", "include_answer": False},
        "entries": entries,
    }
    path = args.out or str(Path(args.data_dir) / "spotlight" / "news.json")
    _write_json(path, result)
    out.write(f"written to {path}\n")
    if args.review_md:
        Path(args.review_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.review_md).write_text(review_markdown(result), encoding="utf-8")
        out.write(f"review sheet written to {args.review_md}\n")
    out.write("\n".join(cost_report(guard, budgeted, [models.subagent, *(judge.ids() if judge else [])])) + "\n")
    return EXIT_INCOMPLETE if any(_incomplete(r) for r in entries.values()) else EXIT_OK


def _search(post: Callable[[Any], Any], days: int, query: str, domains: tuple | None = None):
    return search_news(post, query, days=days, include_domains=domains)


def cmd_intraday(args: argparse.Namespace, deps: Deps, out: TextIO) -> int:
    store = RawStore(Path(args.data_dir) / "raw")
    if args.action == "pull":
        tickers = [x.strip().upper() for x in args.tickers.split(",") if x.strip()] if args.tickers else None
        known = {p[0] for p in PLAN}
        bad = sorted(set(tickers or []) - known)
        if bad:
            raise CliError(f"not in the intraday plan: {', '.join(bad)} (plan: {', '.join(sorted(known))})")
        now = deps.now() if deps.now else None
        rep = pull(_databento_client(deps), store, cap_usd=args.cap, dry_run=args.dry_run, tickers=tickers, now=now)
        if args.dry_run:
            out.write(
                f"dry run: estimated ${rep.estimated_usd:.2f} to fetch what is not already stored "
                f"({rep.skipped_already_stored} piece(s) already stored); cap is ${args.cap:.2f}. "
                "Nothing was fetched.\n"
            )
        else:
            out.write(
                f"fetched {rep.requests} piece(s); Databento priced them at ${rep.spent_usd:.2f} of the "
                f"${args.cap:.2f} cap; {rep.skipped_already_stored} already stored\n"
            )
            out.write("sessions stored: " + ", ".join(f"{t} {n}" for t, n in sorted(rep.sessions.items())) + "\n")
        if rep.stopped_on_cap:
            out.write("stopped: the next piece would have passed the cap\n")
        for f in rep.failures[:5]:
            out.write(f"problem: {f}\n")
        if len(rep.failures) > 5:
            out.write(f"... and {len(rep.failures) - 5} more problems\n")
        return EXIT_INCOMPLETE if (rep.failures or rep.stopped_on_cap) else EXIT_OK

    ds = load_dataset(Path(args.data_dir) / "datasets")
    tickers = sorted({r.ticker for r in ds.rows})
    pulls = _stored_pulls(store, set(tickers))
    sessions, got = {}, {}
    for t in tickers:
        sessions[t], at = load_sessions(store, t)
        if at is not None:
            got[t] = at
    missing = [t for t in tickers if not sessions[t]]
    if missing:
        raise CliError(f"no intraday sessions stored for {', '.join(missing)}; run `intraday pull` first")
    built = datetime.fromisoformat(ds.manifest["built_at"])
    table, audit = intraday_table(ds.rows, pulls, built, sessions, got)
    report = {"signals": audit, "experiment": backtest_intraday(ds.rows, table)}
    out.write(
        f"signals complete for {audit['complete']} of {audit['rows']} rows; point-in-time guard rejects: "
        f"{audit['guard_rejects']} (must be 0)\n"
    )
    out.write("\n".join(format_intraday(report["experiment"])) + "\n")
    path = Path(args.data_dir) / "models" / "intraday.json"
    _write_json(str(path), report)
    out.write(f"full report written to {path}\n")
    return EXIT_INCOMPLETE if audit["guard_rejects"] else EXIT_OK


# --- argument parsing ---------------------------------------------------------------------------------------


def _add_run_flags(p: argparse.ArgumentParser, *, single: bool = True) -> None:
    if single:
        p.add_argument("--ticker", required=True, help="e.g. PRGS")
    p.add_argument("--judge", action="store_true", help="run the faithfulness flag with MODEL_JUDGE")
    p.add_argument(
        "--judge-bulk", action="store_true", help="run the faithfulness flag with MODEL_JUDGE_BULK (high volume)"
    )
    p.add_argument("--cap", type=float, default=None, help="cost cap in USD (default: LLM_COST_CAP_USD, else 5)")
    p.add_argument("--out", metavar="PATH", help="write the full result as JSON")
    p.add_argument("--trace", action="store_true", help="export spans to a local Phoenix (see README)")
    p.add_argument("--data-dir", default="data", help="where raw filings are stored (default: data)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m equity_agents",
        description="Cited briefs from SEC filings. Every command that calls a model runs under a cost cap.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="report which settings are present")
    p.add_argument("--live", action="store_true", help="also check the model ids against your key (no model call)")

    p = sub.add_parser("brief", help="cited brief for one earnings filing")
    _add_run_flags(p)
    p.add_argument("--accession", help="filing accession number; default: the latest 8-K with Item 2.02")
    p.add_argument("--runs", type=int, default=2, help="independent brief runs to merge (default 2)")
    p.add_argument("--no-coverage", action="store_true", help="skip the headline-table coverage step")

    p = sub.add_parser("diff", help="risk-factor changes between two 10-Ks")
    _add_run_flags(p)
    p.add_argument("--new", help="accession of the newer 10-K; default: the latest")
    p.add_argument("--old", help="accession of the older 10-K; default: the one before the latest")

    p = sub.add_parser("run", help="the whole pipeline for several tickers (alt-data, score, reconcile are stubs)")
    _add_run_flags(p, single=False)
    p.add_argument("--tickers", required=True, help="comma-separated, e.g. PRGS,NFLX")
    p.add_argument("--runs", type=int, default=2, help="independent brief runs to merge per ticker (default 2)")
    p.add_argument("--no-diff", action="store_true", help="skip the 10-K risk-factor diff")
    p.add_argument("--no-coverage", action="store_true", help="skip the headline-table coverage step")

    p = sub.add_parser("dataset", help="the earnings-event table and its baselines (no model call, no cost)")
    p.add_argument(
        "action",
        choices=["build", "report", "freeze"],
        help="build: fetch and assemble; report: score a saved table; freeze: the pre-model checks and the canary",
    )
    p.add_argument("--tickers", help="comma-separated; default: every evaluated name")
    p.add_argument("--since", default="2017-01-01", help="first release date to include (default 2017-01-01)")
    p.add_argument("--path", help=f"report only: a saved {DATASET_FILE} (default: data/datasets)")
    p.add_argument("--sample", action="store_true", help="the pre-registered larger-universe sample (data/universe)")
    p.add_argument("--data-dir", default="data", help="where raw pulls and the table are stored (default: data)")

    p = sub.add_parser("model", help="backtest the transparent models against the baselines (no model call, no cost)")
    p.add_argument("action", choices=["backtest"])
    p.add_argument("--sample", action="store_true", help="the pre-registered larger-universe replication")
    p.add_argument("--data-dir", default="data", help="where the saved dataset and price pulls are (default: data)")

    p = sub.add_parser("forward", help="the forward-test log: what the model said before the outcome existed")
    p.add_argument("action", choices=["log", "grade", "report"])
    p.add_argument("--dry-run", action="store_true", help="log only: show the scores without writing the log")
    p.add_argument("--data-dir", default="data", help="holds raw pulls and forward_log/ (default: data)")

    p = sub.add_parser("universe", help="the larger-universe sample: fetch the index list once, draw the build order")
    p.add_argument("action", choices=["draw"])
    p.add_argument("--data-dir", default="data", help="holds universe/ (default: data)")

    p = sub.add_parser("streetforward", help="the street-beat forward log: P(beat) before a release, graded after")
    p.add_argument("action", choices=["log", "grade", "report"])
    p.add_argument("--dry-run", action="store_true", help="show what would be written without writing")
    p.add_argument(
        "--accept-revisions",
        action="store_true",
        help="log and grade: go ahead even if more than 2%% of names have revised history (labelled in the record)",
    )
    p.add_argument(
        "--pull-attempts",
        type=int,
        default=3,
        help="log and grade: pull again, up to this many times, when the pull's past figures no longer match the log",
    )
    p.add_argument("--pull-wait", type=float, default=120.0, help="seconds to wait between pull attempts")
    p.add_argument("--data-dir", default="data", help="holds forward_log/, consensus/ and datasets/ (default: data)")

    p = sub.add_parser("consensus", help="analyst consensus from Yahoo for the street-surprise experiment")
    p.add_argument("action", choices=["fetch", "audit", "validity", "beat"])
    p.add_argument("--data-dir", default="data", help="holds consensus/, datasets/ and raw/ (default: data)")

    p = sub.add_parser("crosscheck", help="spot-check saved Yahoo pulls against Alpha Vantage on a seeded sample")
    p.add_argument(
        "--pull",
        action="append",
        default=[],
        help="a saved pull file; repeat to compare several (default: the latest in data/consensus/live)",
    )
    p.add_argument("--n", type=int, default=xc.DEFAULT_SAMPLE, help=f"names to check, at most {xc.DAILY_QUOTA}")
    p.add_argument("--seed", type=int, default=xc.SEED, help="seed for the draw (recorded in the report)")
    p.add_argument("--since", default=xc.DEFAULT_SINCE, help="compare quarters released on or after this date")
    p.add_argument("--tickers", help="comma-separated names to check instead of a draw (recorded as chosen, not drawn)")
    p.add_argument("--exclude-seen", action="store_true", help="never draw a name an earlier check already used")
    p.add_argument(
        "--probe",
        action="append",
        default=[],
        metavar="FUNCTION",
        help=f"ask another endpoint one question ({', '.join(xc.PROBE_FUNCTIONS)}); no draw is made",
    )
    p.add_argument("--probe-symbol", default="STZ", help="the company a probe asks about (default STZ)")
    p.add_argument("--dry-run", action="store_true", help="show the draw and make no request")
    p.add_argument("--data-dir", default="data", help="holds consensus/ and crosscheck/ (default: data)")

    p = sub.add_parser(
        "spotlightnews", help="news notes for the spotlight page: Tavily search, cited claims, one JSON file"
    )
    _add_run_flags(p, single=False)
    p.add_argument("--log-dir", default="data/forward_log", help="the forward log the spotlight picks come from")
    p.add_argument("--tickers", help="comma-separated; default: the names the spotlight page shows")
    p.add_argument("--days", type=int, default=WINDOW_DAYS, help=f"how far back news may be (default {WINDOW_DAYS})")
    p.add_argument("--dry-run", action="store_true", help="show the names and the request count; call nothing")
    p.add_argument("--review-md", metavar="PATH", help="also write a sheet for the person approving the notes")

    p = sub.add_parser("performance", help="copy the headline results into the committed file the dashboard reads")
    p.add_argument("action", choices=["build"])
    p.add_argument("--data-dir", default="data", help="holds models/ (the reports) and receives performance/")
    p.add_argument("--dry-run", action="store_true", help="read the reports and say what would be written")

    p = sub.add_parser("fundamentals", help="the five earnings-quality measures, into the file the dashboard reads")
    p.add_argument("action", choices=["build"])
    p.add_argument("--data-dir", default="data", help="holds raw/ (saved SEC facts) and receives fundamentals/")
    p.add_argument("--log-dir", default="data/forward_log", help="the names come from this forward log")
    p.add_argument("--tickers", help="comma-separated; default: every name in the forward log")
    p.add_argument("--as-of", help="YYYY-MM-DD; only filings made by this day are used (default: today)")
    p.add_argument("--fetch", action="store_true", help="download SEC facts for names that have none saved")
    p.add_argument("--dry-run", action="store_true", help="say what would happen; fetch and write nothing")

    p = sub.add_parser("intraday", help="Databento minute bars and the pre-registered intraday experiment")
    p.add_argument("action", choices=["pull", "backtest"])
    p.add_argument("--cap", type=float, default=DEFAULT_CAP_USD, help="pull only: hard cap in USD (default 10)")
    p.add_argument("--dry-run", action="store_true", help="pull only: price the requests, fetch nothing")
    p.add_argument("--tickers", help="pull only: comma-separated subset of the plan")
    p.add_argument("--data-dir", default="data", help="where the store, dataset and price pulls are (default: data)")
    return ap


def main(argv: list[str] | None = None, *, deps: Deps | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    if deps is None:  # injected dependencies mean a test or a caller that manages its own environment
        load_env()
    args = build_parser().parse_args(argv)
    if getattr(args, "runs", 1) < 1:
        sys.stderr.write("error: --runs must be at least 1\n")
        return EXIT_USAGE
    handlers = {
        "check": cmd_check,
        "brief": cmd_brief,
        "diff": cmd_diff,
        "run": cmd_run,
        "dataset": cmd_dataset,
        "model": cmd_model,
        "forward": cmd_forward,
        "intraday": cmd_intraday,
        "universe": cmd_universe,
        "consensus": cmd_consensus,
        "streetforward": cmd_streetforward,
        "crosscheck": cmd_crosscheck,
        "performance": cmd_performance,
        "fundamentals": cmd_fundamentals,
        "spotlightnews": cmd_spotlightnews,
    }
    try:
        return handlers[args.command](args, deps or Deps(), out)
    except (
        SelectionError,
        EdgarConfigError,
        ModelUnavailable,
        FileNotFoundError,
        ForwardLogError,
        ScoringError,
        SampleError,
        ConsensusError,
        xc.CrosscheckError,
        perf.PerformanceError,
        TavilyError,
    ) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return EXIT_USAGE
