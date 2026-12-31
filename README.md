# Multi-Agent Equity Stock Evaluation Model

[![ci](https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model/actions/workflows/ci.yml/badge.svg)](https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model/actions/workflows/ci.yml)

**A multi-agent research tool that helps analysts decide where to dig first, built around an evaluation framework that
provides a citation for every claim made.** LLM agents read SEC filings and news and write short summaries in which every claim carries a
source link and a verbatim quote that code verifies. A transparent model estimates whether a company will beat analyst
consensus at its next earnings release, and every prediction is written to a tamper-evident log *before* the release and
graded after it.

### Live dashboard: [agentic-equity-evaluation.streamlit.app](https://agentic-equity-evaluation.streamlit.app)

Read-only, no account needed. Research prioritization, not investment advice: it makes no buy or sell recommendations
and ranks nothing.

## What it does

- **Three agents that read and describe, while code does everything else.** One writes a cited brief from an earnings
  filing (8-K, 6-K). One describes what changed between two years' risk factors (10-K). One looks up news for the names
  on the dashboard's spotlight page. A claim is published only if code finds its quote in the stored source text and its
  numbers in the quote. A second model's doubts are a flag, and in the news agent a flagged claim gets a repair attempt that
  has to pass the same code check.
- **A transparent model and a live forward test.** A logistic model on code-only signals gives P(beat) for about 390 large
  US companies. Scores go into an append-only, hash-chained log committed to this repository before each release, and a
  weekly GitHub Actions workflow grades them after it.
- **A hosted dashboard with three pages.** A spotlight of names reporting soon, chosen and written by code from the log; a
  performance page with the backtest results (sample size, baseline and interval on every row) and the forward test's
  progress; and the forward log itself, with each number shown beside the baselines it has to beat.

## What this project demonstrates

- **Multi-agent orchestration.** LangGraph subgraphs per agent, a parallel fan-out per ticker, a budget-stop edge, and a
  hard cost cap checked before every model call.
- **LLM reliability engineering.** A verbatim-quote verifier as the only hard gate, a faithfulness judge, a repair step,
  and rules that keep model output out of backtests, because it cannot be rebuilt as of a past date without look-ahead.
- **Evaluation design for a noisy problem.** Point-in-time data, walk-forward splits by quarter, pre-registered
  experiments, naive baselines on the same rows, and intervals that resample whole quarters. The framework has already
  filtered out models that did not beat their baselines.
- **Data engineering.** An immutable, timestamped store; a hash-chained forward log; and second-source checks of the
  consensus data against Alpha Vantage and the companies' own earnings releases, which found and characterised a
  vendor-side data-basis issue (adjusted versus GAAP EPS) that the dashboard now discloses.
- **Production practice.** Over 950 offline tests, CI on every push, scheduled workflows with a human review gate before
  news notes are published, secrets kept out of the repository, and a hosted app.

## Methodology

1. **Point-in-time data.** Every filing and data pull is stored once, with its source URL and its publish and retrieval
   times, and never edited. A feature is usable only if it was public before the moment it is used.
2. **Agents describe; code verifies.** Every sourced claim has a link and an exact quote. Code checks that the quote exists
   in the stored text and that its numbers match. Anything a model produces is live-only and is never used as backtest
   evidence.
3. **Transparent model, honest baselines.** Code-only signals, a logistic model, walk-forward splits, naive baselines on
   the same rows, and 95% intervals. Experiments are pre-registered and the number of things tried is stated.
4. **A forward test as the real test.** The log is append-only and hash-chained, so editing an old entry is detected and
   further writes are refused. Grades are written to a separate file once the outcome exists. The forward log is already
   seeded with predictions, and results will be published as releases are graded.
5. **Second-source checks.** The consensus data was cross-checked against a second vendor and against the companies' own
   releases.

The full specification is [SPEC.md](SPEC.md), and every experiment, dated, is in [docs/eval_log.md](docs/eval_log.md).

### Terms used on the dashboard

The same table appears under every dashboard page.

<!-- glossary:start -->
| Term | Plain meaning |
|---|---|
| **Beat** | Reported earnings per share (EPS) above the consensus estimate by at least one cent, using Yahoo's figures from before the release. |
| **P(beat)** | The fixed model's probability of a beat at the company's next release. It is not a forecast of the stock move and not a pick. |
| **Consensus estimate** | The analysts' consensus EPS forecast, as Yahoo shows it before the release. One source, and Yahoo does not publish its definition. |
| **Reported EPS** | Earnings per share as Yahoo records it for a release. For some companies and quarters it is the GAAP figure and for others an adjusted one. |
| **GAAP and adjusted EPS** | GAAP follows accounting rules and includes one-off items. Adjusted EPS leaves some of them out, and companies and analysts define it differently. |
| **Surprise %** | The percentage Yahoo reports for a release: roughly reported minus estimate, as a share of the estimate. Capped at 50% in the log so a tiny estimate cannot dominate. |
| **Own beat rate (last 8)** | How often that company beat in its last eight quarters. |
| **Pooled rate** | How often all companies' releases beat, taken together. |
| **Baseline** | A simple rule the model has to do better than, scored on the same releases. |
| **Log loss** | A score for probabilities. Lower is better, and a confident wrong answer costs the most. |
| **Interval (95% or 99%)** | The range the true difference plausibly lies in, found by resampling whole calendar quarters. A range that includes zero means no distinguishable difference. |
| **SUE** | Standardized unexpected earnings: the change in GAAP EPS from the same quarter a year earlier, in units of the company's own recent variability. |
| **5-day excess return** | The stock's return over the five trading days after the release, minus a sector fund's return over the same days. |
| **Rank correlation** | How closely two orderings of companies agree: +1 is identical, 0 is unrelated, -1 is reversed. |
| **Earnings-quality measures** | Five ratios computed from a company's own SEC filings: cash flow against profit, accruals, and the change in margins and in working capital. Shown beside a name for context. They are not part of P(beat). |
| **Backtest and forward test** | A backtest replays a model on past data (here fetched after the events). The forward test records each score before the release exists and grades it afterwards. |
<!-- glossary:end -->


## Rationale

Some of the data choices and later iterations, and the reason for each:

- **Started from filings, not consensus.** The first target was the surprise in first-filed GAAP EPS from SEC data, because analyst
  consensus is not free as point-in-time data. First-filed values mean a later restatement can never leak backward.
- **Then added consensus, and a replication.** Once a free source (Yahoo) was in hand, a pre-registered test asked whether
  the street surprise relates to the stock's reaction more closely than the filings-based one. A replication on 100 more
  companies followed the first small sample, so conclusions did not rest on nine names.
- **Cross-checked the consensus source.** Yahoo is unofficial and served two slightly different histories on pulls made
  minutes apart. A retry guard keeps the log on one version, and a second-source and filings check showed the two versions
  reflect different EPS bases. The dashboard now says so, and any new experiment has to pick its basis in advance.
- **Paid data tried once, with a cap.** Minute bars (Databento) were bought for a single experiment on reaction size, priced
  before each request and capped. They did not help, so the project stayed on free data.
- **Model output kept out of backtests.** A model that has read the future cannot be replayed as of a past date, so
  briefs and news notes are live-only and the forward test is the way to evaluate them.
- **Strict checks on news.** Live runs found quote-page and price-move headlines, social posts and a stale page with the
  wrong date, so the news agent uses an allowlist of sources and code filters, not a blocklist. The first claim the
  judge flagged was a real overreach (a brand name the quote did not contain), which added the repair step. Notes are
  published only after a pull-request review.
- **The dashboard does not rank.** A higher P(beat) is not a better pick, so the table is ordered by release date beside
  its baselines, and the spotlight picks names by the size of recent surprises, never by the model's score.

## Scope and design choices

The project is built on free and open data by design, so anyone can rerun it. That sets the scope.

| Choice | What it means | Where it could go |
|---|---|---|
| **Free and open data.** SEC EDGAR, Yahoo Finance, and the free tiers of Tavily and Alpha Vantage. | Analyst consensus comes from a single source, with history reconstructed rather than point-in-time. | A licensed point-in-time consensus feed (IBES, FactSet or similar) for a cleaner street-surprise backtest. |
| **Capped usage.** Hard per-run cost caps; free-tier request limits. | The second-source check samples about 45 names, and news covers up to six names a week. | Paid tiers, or a wider sample. |
| **Model output is live-only.** | Briefs and news notes are shown, not scored. | Evaluated through the forward test. |
| **Start of a forward window.** The log was seeded in December 2026. | The first graded reading needs 500 releases across two quarters. | Results published as the 2027 earnings seasons complete. |

## Replicate it

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

**Without any keys** (see the dashboard and run the checks on your own machine):

```bash
git clone https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model.git
cd Multi-Agent-Equity-Stock-Evaluation-Model
uv sync --group dashboard
uv run pytest                                   # offline tests; need no .env and no network
uv run streamlit run dashboard/app.py           # the dashboard, reading the committed forward log
```

**With keys** (run the agents and rebuild the data): you need a Google Gemini API key and an identifying SEC user agent.

```bash
cp .env.example .env                            # then fill it in (see Settings below); .env is gitignored
uv run python -m equity_agents check --live     # confirms the settings and that your key can use the model ids
uv run python -m equity_agents brief --ticker PRGS --judge --cap 1
uv run python -m equity_agents dataset build    # earnings events from EDGAR and Yahoo: no model, no cost
uv run python -m equity_agents model backtest   # the walk-forward backtest and its baselines
```

Each experiment can be traced to its run in [docs/eval_log.md](docs/eval_log.md). The weekly workflows run on GitHub
Actions; see `docs/spotlight_news.md` and `docs/dashboard_hosting.md`.

## Future improvements in the works

- **More dashboard pages.** A "just reported" section for names that have released, and a filing drill-down with the
  cited brief (SPEC.md section 8).
- **Fundamentals on each name.** The code-only earnings-quality measures from SEC XBRL are built, checked against filings,
  and shown as context on each Spotlight card (SPEC.md section 13.2). Testing whether they add anything is a separate,
  pre-registered experiment.
- **Data versioning.** DVC with a private bucket, so every log entry traces to the exact bytes behind it (SPEC.md section
  13.1).
- **A second-generation street experiment** that pre-registers the basis of the street figures and holds on both bases
  (SPEC.md section 12).
- **Longer term: licensed consensus data**, to replace the single free source.
- **More agents.** An agent is a LangGraph subgraph with its own state and tests; it returns claims under the citation
  contract (SPEC.md section 5) and is checked by the same verifier. The news agent (`newsbrief.py`) is the shortest worked
  example.

---

# Reference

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
python -m equity_agents performance build [--dry-run]   # copy the headline results into the file the performance page reads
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
- `performance build` reads the saved experiment reports in `data/models/` and writes `data/performance/results.json`
  (committed), the only file the performance page reads besides the log. It copies each estimate, interval, n and verdict
  as the reports hold them; nothing is recomputed. Run the experiments, then this, then commit the file.
- The dashboard (`dashboard/app.py`, SPEC.md section 8) has a spotlight page (up to six names reporting within a week, by
  the size of their recent earnings surprises, chosen and written by code from the log; no model is called), a
  performance page (the backtest results and the forward test's progress), and a page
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

## Tests and evals

```bash
uv run pytest            # offline; no .env, no network
uv run ruff check .      # lint
```

`evals/` holds the live evaluation drivers, the labeled gold files and the pinned filing text they run on. They call
Gemini and cost a few cents to a few tens of cents each; see [evals/README.md](evals/README.md).

## Observability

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

