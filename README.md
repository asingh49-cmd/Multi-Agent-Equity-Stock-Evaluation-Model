# Multi-Agent Equity Stock Evaluation Model

A research-prioritization tool for equities. LLM agents turn SEC filings and alternative data into structured,
timestamped features, each claim backed by a source link and a quote that is verified in code. A transparent model ranks
a small universe of stocks, and an interactive dashboard shows the ranking, the evidence behind each row, and how the
model has performed.

> **Status: early build.**
>
> **What works.**
> - Three agents: one writes a cited brief from an earnings filing (8-K, 6-K), one describes the changes between two
>   years' risk factors (10-K), and one looks up news for the names on the dashboard's spotlight page (Tavily, an
>   allowlist of sources, every claim checked in code against its quote and published only after a pull-request review).
> - A dataset of earnings events, a transparent model with a walk-forward backtest, and an append-only,
>   hash-chained forward-test log with a weekly workflow.
> - A hosted, read-only dashboard with two pages (a spotlight of names reporting soon, and the forward log, unranked):
>   https://agentic-equity-evaluation.streamlit.app
>
> **What the evaluation shows.** The backtest does not show the model beating a simple baseline (last quarter's SUE class),
> its return model is no better than predicting zero, and a pre-registered reaction-size model does not beat each
> company's own average reaction. A decision tree and a random forest do not beat their baselines either, and adding
> intraday minute-bar signals does not improve the size forest. A pre-registered replication on 100 further S&P 500
> companies (about 3,800 rows) found the same: no model beats its baseline at the level it was held to. A separate
> pre-registered test with analyst-consensus data (Yahoo, single source) found that the street surprise tracks the 5-day
> reaction about three times as closely as the GAAP SUE does (rank correlation +0.25 against +0.09), and that recent beat
> history predicts whether a company beats consensus with slightly better probabilities than its own long-run beat rate
> (a 3% log-loss gain, no accuracy gain, and the bar was probably stale). That model has not been forward-tested: the
> forward log has no graded results yet.
>
> **Not built.** The dashboard's evidence and performance pages, an alt-data node in the run graph (the news agent runs on
> its own and is not wired into `run`), and a fundamentals node.
>
> What has been measured, and its limits, is in [docs/eval_log.md](docs/eval_log.md).

**This is research prioritization, not investment advice.** It makes no buy or sell recommendations.

## Design priorities

1. **Evaluation honesty:** point-in-time data, walk-forward splits, a committed forward-test log, and sample sizes
   stated with every result.
2. **Traceability:** every sourced claim cites its filing or article and includes an exact quote that code checks
   against the stored source text.

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/). You also need a Google Gemini API key.

```bash
git clone https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model.git
cd Multi-Agent-Equity-Stock-Evaluation-Model
uv sync                                   # create the environment
uv run pytest                             # offline tests; need no .env and no network
cp .env.example .env                      # then fill it in (next section); .env is gitignored
uv run python -m equity_agents check --live      # confirms the settings and that your key can use the model ids
uv run python -m equity_agents brief --ticker PRGS --judge --cap 1
```

## Settings

Everything lives in `.env` (or the process environment, which wins). `python -m equity_agents check` lists which are set,
by name only; it never prints a value.

| Variable | Required | What it is |
|---|---|---|
| `GEMINI_API_KEY` | yes | Google Gemini API key. Development used a Tier 1 (paid) key; free-tier limits were not tried. |
| `SEC_USER_AGENT` | yes | Identifies you to the SEC, in the form `Your Name you@example.org`. Placeholders are refused. |
| `MODEL_ORCHESTRATOR` | yes | Gemini model id for the supervisor tier. |
| `MODEL_SUBAGENT` | yes | Model id for the agents that read filings. This is where most of the spend goes. |
| `MODEL_ROUTER` | yes | Model id for routing and triage. |
| `MODEL_JUDGE`, `MODEL_JUDGE_BULK` | for `--judge` | Faithfulness judge: one model for a single brief, one for high-volume runs. Set both or neither. |
| `LLM_COST_CAP_USD` | no | Hard cap on spend per run in US dollars (default 5). `--cap` overrides it for one run. |
| `TRACE_CONTENT` | no | `0` records trace metadata only, without prompts and outputs. |
| `PHOENIX_TRACES_ENDPOINT` | no | Where `--trace` sends spans (default `http://localhost:6006/v1/traces`). |
| `TAVILY_API_KEY` | no | Used only by `spotlightnews`: two news searches per spotlight name (2 credits; the free plan is 1,000 a month). |
| `DATABENTO_API_KEY` | no | Used only by `intraday pull` (Databento minute bars). Pulls are priced first and capped at $10 by default. |
| `ALPHA_VANTAGE_API_KEY` | no | Used only by `crosscheck`, a seeded spot check of saved Yahoo pulls against Alpha Vantage (free tier: 25 requests a day). See `docs/data_sources.md`. |

Model ids are not guessed or defaulted: which Gemini ids exist depends on your account, so pick them from your key's list.
`check --live` asks the API (no model call) and stops if an id is not usable. The price table in
`src/equity_agents/pricing.py` must have a rate for every model you use: a model with no rate is refused at its first
call (it is never priced at zero) and the run reports it as a problem. Rates not confirmed against Google's pricing page
are flagged in the output.

## Commands

```bash
python -m equity_agents check [--live]
python -m equity_agents brief --ticker PRGS [--accession 0000876167-26-000145] [--judge | --judge-bulk]
                              [--runs 2] [--cap 1.50] [--out brief.json] [--trace]
python -m equity_agents diff  --ticker NFLX [--new ACC --old ACC] [--judge | --judge-bulk]
                              [--cap 1.50] [--out diff.json] [--trace]
python -m equity_agents run   --tickers PRGS,NFLX [--judge | --judge-bulk] [--runs 2] [--no-diff]
                              [--cap 2] [--out report.json] [--trace]
python -m equity_agents dataset build  [--tickers NFLX,MSFT] [--since 2017-01-01]
python -m equity_agents dataset report [--path data/datasets]
python -m equity_agents model backtest
python -m equity_agents forward log [--dry-run]     # score the universe now and append it to the log
python -m equity_agents forward grade               # grade entries whose earnings release now has an outcome
python -m equity_agents forward report              # graded results so far; checks the log's hash chain
python -m equity_agents intraday pull [--dry-run] [--cap 10]   # Databento minute bars; prices each request first
python -m equity_agents intraday backtest           # the pre-registered intraday experiment (null result)
python -m equity_agents crosscheck [--dry-run] [--pull FILE ...] [--n 20]   # spot-check saved Yahoo pulls against Alpha Vantage
python -m equity_agents spotlightnews [--dry-run] [--judge]   # news notes for the spotlight page (Tavily + one model call per name)
uv run --group dashboard streamlit run dashboard/app.py   # the dashboard: reads the committed forward log, never writes
```

- `brief` defaults to the latest 8-K with Item 2.02 (results). Foreign filers (6-K) have no such marker: pass
  `--accession`. Two runs are merged by default, and a claim seen in only one is marked as such.
- `spotlightnews` looks up news for the names the spotlight page shows and writes `data/spotlight/news.json`. Sources are an allowlist (Yahoo Finance, Reuters, Finviz news, PR Newswire, Business Wire, Morningstar news, and
  investor-relations sites); code checks every claim (quote found in the stored snippet, numbers match, no price-move or rating wording);
  the model only writes the sentences. Live-only: it is a search result of the day, never evidence for the model. The `spotlight-news` workflow runs it weekly and opens a pull request for review (never
  committing to `main`); see `docs/spotlight_news.md`. Read
  the output before committing it; `docs/eval_log.md` (2026-12-29) says what was checked and what was not.
- `diff` compares the risk factors of the two latest 10-Ks. Code finds every changed paragraph; the model describes them.
  A 10-Q is not used because it points back to the 10-K.
- `run` is the whole LangGraph pipeline (SPEC.md section 4) over several tickers at once, in parallel, under one cost cap.
  For each ticker the filings agent writes the brief for the latest results 8-K and describes the risk-factor changes
  between the two latest 10-Ks; the report adds point-in-time features built from those. **The filings agent is real.**
  The alt-data node is a stub, and the report lists it as such. The score and reconcile steps are real only when a
  street-beat forward log is present in `data/forward_log`: `score` then reads the log's latest entry for each name and
  never ranks or recomputes, and `reconcile` is code only; without a log they are stubs too. Nothing is ranked. Names outside the v1 universe, phase-2 names, and foreign filers (no automatic results-filing
  marker) are listed as not run, and a run that skips or fails anything exits 3.
- `dataset build` assembles the earnings-event table (SPEC.md section 3): one row per company-quarter with the earnings
  release's SEC acceptance time, the SUE class from first-filed GAAP EPS, and the 5-trading-day excess return against
  the sector ETF. It calls no model and costs nothing, only EDGAR and Yahoo Finance, and takes about fifteen seconds for
  nine names. `dataset report` scores the naive baselines on the saved table, walk-forward by quarter, with n and 95%
  intervals: this is the bar any feature or model has to beat. SKHY and SPOT are listed as not built (no automatic
  release marker for 6-K filers). Rows with two earnings releases in one quarter are kept but excluded from scoring.
  Excess returns before mid-2018 are empty for NFLX, META, CMCSA, FOXA and VZ, because their sector ETF (XLC) did not
  exist yet. Read `docs/eval_log.md` for what the table does and does not show before quoting any number from it.
- `model backtest` fits a transparent model per quarter on four code-only signals (last SUE, mean of the last four SUEs,
  last reaction, 20-day drift against the sector ETF) and scores it walk-forward against the naive baselines, on the same
  rows, with intervals that resample whole quarters. Nothing is tuned. **Read the result in `docs/eval_log.md` before
  quoting anything: on this data the model does not beat "same class as last quarter", and the return model is no better
  than predicting zero.** It is a reconstruction (data fetched after the events); the forward log is the real test.
- `forward log` scores the universe from data fetched at that moment and appends one entry per name to
  `data/forward_log/log.jsonl`: the score (P(up) minus P(down)), the rank, the signals with their timestamps, the model
  id, and the baselines' own predictions. Entries are hash-chained, so editing or removing one is detected and further
  writes are refused. `forward grade` adds outcomes to a separate file once a release has resolved, and `forward report`
  says how many releases are graded and whether that is enough to read anything (below 30, it says it is not). Run
  `forward log --dry-run` first to look. Logging is not scheduled: run it before each release, ideally weekly.
- The dashboard (`dashboard/app.py`, SPEC.md section 8) has a spotlight page (up to six names reporting within a week, by
  the size of their recent earnings surprises, chosen and written by code from the log; no model is called) and a page
  for the street-beat forward log: chain status, one row per name
  ordered by expected release date (not ranked), P(beat) beside the baselines it has to beat, and each name's history.
  It reads the committed files only, shows no analyst estimates, and says in words when too few releases are graded to
  read anything. Install with `uv sync --group dashboard`.
  Colours are set in `.streamlit/config.toml`. Hosting it on Streamlit Community Cloud: `docs/dashboard_hosting.md`.
- `--judge` adds the faithfulness flag: a second model checks each claim against its quote and marks doubtful ones
  `REVIEW`. It is a flag, never a gate. The code verifier (the quote exists, its numbers match) is the only hard gate.
- Every run prints its cost against the cap, notes any model whose price is not confirmed, and notes any call the API
  answered with a different model than the one requested (a deprecated id may be routed to a newer one). The exit code is
  0 when complete, 1 for a usage or settings error, and 3 when the run finished but was cut short (budget, outage, a
  missing section).

## Data

`data/` is gitignored (except `data/forward_log/`) and starts empty; it fills as you run:

| Path | Contents |
|---|---|
| `data/raw/` | Every filing, EDGAR submissions and company-facts pull, and price pull fetched, stored once with its source URL and publish and retrieval times. Never edited; a changed document becomes a new version. |
| `data/datasets/` | The earnings-event table (`earnings_events.json` with its manifest, `.csv` to read by eye). Rebuilt by `dataset build`. |
| `data/evals/` | Raw output of the eval drivers. |
| `data/phoenix/` | The local Phoenix trace database, if you run tracing. |
| `data/models/` | The last backtest report (`backtest.json`). |
| `data/forward_log/` | The committed audit trail for the forward test: `log.jsonl` (hash-chained, append-only) and `grades.jsonl`. |

Deleting `data/raw/` is safe for the commands above (filings are fetched again), but it discards the record of when each
document was first seen, which the point-in-time rules depend on.

## A limit of the consensus data

The street-beat work uses Yahoo Finance's earnings table (one source), which defines neither its estimate nor its reported
EPS. Checked against the companies' own releases, Yahoo's reported figure is the company's adjusted EPS for some companies
and the GAAP figure for others, and two saved Yahoo pulls differ in places because they are on different bases. A
beat or miss call is the same in both pulls in 99.2% of quarters; the size of a surprise is not, and for a quarter with a
large one-off item a surprise can be wrong-basis (an adjusted estimate against a GAAP figure). The model and its log are
frozen on the pull they were built from. The numbers, the quarters checked and what was not established are in
[docs/eval_log.md](docs/eval_log.md) (2026-12-30), and the open design decision for a next experiment is in SPEC.md section 12.

## Tests and evals

```bash
uv run pytest            # offline; no .env, no network
uv run ruff check .      # lint
```

`evals/` holds the live evaluation drivers, the labeled gold files and the pinned filing text they run on. They call
Gemini and cost a few cents to a few tens of cents each; see [evals/README.md](evals/README.md).

## Observability (optional)

Every graph node and every LLM call is recorded as an OpenTelemetry span with OpenInference attribute names, so
[Arize Phoenix](https://github.com/Arize-ai/phoenix) shows the run as a trace: which node ran, how many tokens and how
many dollars each model call cost, and agent-quality outcomes on the run span (claims verified, rejected, repaired,
stable across runs). Without an exporter configured the spans are no-ops, so tests and normal use are unaffected.

```bash
uv sync --group observability                                   # installs Phoenix (not needed for tests)
PHOENIX_WORKING_DIR=data/phoenix PHOENIX_TELEMETRY_ENABLED=false \
  uv run --group observability python -m phoenix.server.main serve    # UI at http://localhost:6006
```

In code, call `setup_tracing("equity-agents")` once, wrap the client as `TracedClient(BudgetedClient(...))`, and invoke
a graph with `run_traced_brief(graph, state, guard=guard)`. Traces stay on your machine (the Phoenix database lives
under the gitignored `data/` directory). They contain the prompt and output, which here are public filings; set
`TRACE_CONTENT=0` to record only metadata.

