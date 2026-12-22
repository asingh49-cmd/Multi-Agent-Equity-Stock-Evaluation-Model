# SPEC: Multi-Agent Equity Stock Evaluation Model

Status: draft v0.1 (2026-12-21). Decisions marked **[DECIDE]** are open; everything else is the working default.
This file is the source of truth for the build. If code and spec disagree, fix one of them in the same change.

## 1. Purpose

A research-prioritization tool for equities. Agents turn filings and alternative data into structured, timestamped,
**cited** features. A transparent model ranks a small universe of stocks. A dashboard shows the ranking, the evidence
behind each row, and how the model has performed.

It is built as a portfolio project for finance and quant analyst roles, so two things matter more than model
sophistication:

1. **Evaluation honesty.** Point-in-time data, leak-free splits, a forward-test log, sample sizes stated plainly.
2. **Traceability.** Every sourced claim links to its source and carries a quote that is verified in code.

It is not investment advice and never emits buy or sell calls. The dashboard says so.

## 2. Non-goals

- No trading, order routing or position sizing. No transaction-cost or capacity modelling beyond a stated caveat.
- No claim of alpha. Results are reported as evidence about a small sample, nothing more.
- No scraping behind logins or against a site's terms. No full-text redistribution of news articles.
- No deep-learning model for its own sake. A transparent baseline first.

## 3. Target and universe

**Primary target [DECIDE: confirm]:** direction of the next earnings surprise (beat, in line, miss) versus the
consensus EPS estimate, for each company-quarter.
**Secondary target:** the 5-trading-day return after the earnings release, market-adjusted against a sector ETF.

Rationale: both are checkable, each company produces a new data point every quarter, and filings plus alternative data
are plausible inputs.

**Data caveat to resolve first [DECIDE]:** consensus EPS estimates are not free point-in-time. Options: (a) use a free
source and document its limits, (b) define "surprise" as reported EPS versus the same quarter last year or versus the
trailing average (a weaker, fully free proxy), (c) use only the 5-day return target. Pick before building the model.
Do not silently fall back.

**Universe:** about 12 liquid US TMT names with earnings in the 4 to 8 weeks after the build starts [DECIDE: list].
Keep it small so every feature can be inspected by hand.

## 4. Architecture

```
 sources ──► ingestion ──► raw store (immutable, timestamped)
                               │
              ┌────────────────┴────────────────┐
              ▼                                 ▼
      Filings agent                      Alt-data agent
  (10-Q, 10-K, 8-K, earnings         (search trends, news tone,
   releases -> brief + features)      job-posting counts)
              │                                 │
              └──────── feature store (point-in-time) ────────┐
                                                              ▼
                                              Model (transparent baseline)
                                                              │
                                   ┌──────────────────────────┴──────────┐
                                   ▼                                     ▼
                         Backtest (walk-forward)                 Forward-test log
                                   └──────────────┬──────────────────────┘
                                                  ▼
                                        Dashboard (Streamlit)
```

An "agent" here is an LLM step with a fixed input, a structured JSON output, and a verifier. It is not a free-running
loop. Each agent must earn its place by producing one structured, timestamped feature set that code can check.

## 5. Citation contract (build this first)

Every claim an agent emits is a record:

| Field | Meaning |
|---|---|
| `claim` | The statement, in the agent's words |
| `kind` | `sourced` (the source says it) or `inference` (the model's reading) |
| `source_id` | Filing accession number, or article/trend record id |
| `source_url` | Link a reader can open (EDGAR document URL, article URL) |
| `section` | Filing item or heading, e.g. `Item 1A` |
| `quote` | Exact span from the source supporting the claim |
| `published_at` | When the source became public (filing acceptance time) |
| `retrieved_at` | When we fetched it |

Rules, enforced in code:

1. A `sourced` claim must carry a `quote`, and the quote must appear **verbatim** in the stored source text after
   whitespace normalization. If it does not, the claim is dropped or shown flagged as unsupported. Never silently kept.
2. `inference` claims are labelled as the model's view and shown apart from sourced ones.
3. Numbers in a claim must appear in its quote.
4. News: store URL, headline, timestamp and a short snippet only, not full text.
5. Trends: store query, region, date range and the retrieval time.

## 6. Data sources

| Source | Use | Point-in-time? | Notes |
|---|---|---|---|
| SEC EDGAR | 10-Q, 10-K, 8-K, earnings releases | Yes (acceptance timestamp) | Free. Identifying User-Agent required, at most 10 requests per second |
| Prices | Returns, sector ETF | Yes | Free source with split and dividend adjustment; document the provider [DECIDE] |
| Google Trends | Search interest | Partly | Unofficial, rate-limited, values are re-scaled per query; store raw pulls with the date retrieved |
| News | Tone and events | Limited | GDELT has history; other sources only from the day collection starts |
| Job postings | Hiring signal | **No history** | Forward-collected only; first to cut if time is short |
| Consensus EPS | Surprise target | Not free | See section 3 caveat |

Anything with no history is evaluated only through the forward test, and the README says which signals are which.

## 7. Evaluation rules

- **Point-in-time only.** A feature is usable at time *t* only if it was published and retrieved before *t*. The
  feature store keeps both timestamps, and the split code refuses a feature whose `published_at` is after the label's
  prediction time.
- **LLM look-ahead.** Historical LLM scoring of old filings or articles can leak what the model already knows about
  the outcome. Historical LLM-derived features are therefore **not** used as backtest evidence. They are produced live,
  logged with a timestamp at the moment of scoring, and graded in the forward test. Non-LLM features (counts, ratios,
  trend values) can be backtested.
- **Walk-forward splits** by quarter. Never random splits.
- **Baselines.** Every model is compared with a naive baseline (for example, always predict the most common class, or
  last quarter's outcome). A model that does not beat the baseline is reported as not beating it.
- **Sample size.** Report n for every metric and a confidence interval. With about 12 names, results are
  descriptive, and the README says so. State the number of features tried, since many tries on a small sample finds
  noise.
- **Forward test.** Append-only log of (timestamp, stock, score, rank). Grade it only after the outcome exists. The log
  is committed, so its history is auditable.

## 8. Dashboard

Streamlit, refreshed on a schedule as new data lands.

- Ranked table: score, rank, change since last refresh, data age.
- Drill-down per stock: the filing brief with numbered citations, each linking to the source with the quote
  expandable; the "what changed" diff against the same company's previous filing; alt-data panels with their sources.
- Performance page: backtest and forward-test results with n, baseline and interval.
- Footer on every page: research prioritization, not investment advice.

## 9. Build order

Stop at any layer that is solid. Steps 1 to 3 already make a credible project.

1. **Ingestion and citation layer.** EDGAR client, immutable timestamped store, the citation schema and the
   verbatim-quote verifier, with tests. Build the verifier before any agent.
2. **Filing brief agent.** Structured brief plus features, every claim through the verifier.
3. **Model and evaluation.** Transparent baseline, walk-forward backtest on non-LLM features, forward-test log.
4. **Alt-data and news agent.** Trends and news first; job postings last.
5. **Dashboard.**

## 10. Engineering conventions

- Python 3.12, `uv` for environments, `ruff` for lint and format, `pytest` for tests.
- Secrets only in `.env` (gitignored). `.env.example` lists the names.
- `data/` is gitignored except `data/forward_log/`, which is the committed audit trail.
- Every agent has a fixed prompt file, a JSON output schema and tests that run against stored fixtures, so tests
  never need a network or an API key.
- Model: Claude via the Anthropic API [DECIDE: model id and per-run cost cap].

## 11. Honesty rules for the README and any CV or letter that cites this project

- Claim only what exists and ran. A planned feature is described as planned.
- No performance number appears until the forward test or backtest produced it, with n stated.
- Describe the evaluation design as the contribution before describing any result.

## 12. Open decisions

- [ ] Prediction target and the consensus-EPS fallback (section 3)
- [ ] Universe list
- [ ] Price data provider
- [ ] Model id and cost cap
- [ ] Public or private repo
