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

**Primary target (decided 2026-12-22): an EPS-based surprise proxy, not consensus.** Consensus EPS estimates are not
free point-in-time, so the target is the standardized unexpected earnings (SUE) of each company-quarter:

    SUE = (EPS_q - EPS_{q-4}) / std(EPS_k - EPS_{k-4}) over the prior 8 quarters

that is, how far this quarter's EPS moved from the same quarter a year earlier, in units of that company's own recent
variability. The label is the sign class: `up` (SUE > +0.5), `flat` (within 0.5) or `down` (SUE < -0.5). The thresholds
are fixed here before any data is looked at and are not tuned.

- **Name it honestly.** This is a seasonal-random-walk surprise, a standard academic measure. It is **not** a beat or
  miss against analyst consensus, and no document, dashboard or CV line may call it that.
- **Source.** GAAP diluted EPS from EDGAR XBRL company facts, using the value as first filed (the `filed` date is the
  point-in-time stamp) and never a later restated value. GAAP is used because adjusted EPS is not standardized across
  companies; the cost is noise from one-off items, which the README must note.
- **Stock splits.** A first-filed EPS sits on the share basis at its filing date, so a split makes quarters before and
  after it incomparable. A live check on Netflix's 10-for-1 split (2025-11-17) showed it: Q2 2025 read 7.19 against
  0.80 a year later, and a derived Q4 came out at -17.14. The code therefore requires an explicit split table
  (`splits=`, no default) and puts every value on the share basis of the target's filing date, using only splits
  effective by then. The derived Q4 first puts Q1 to Q3 on the annual filing's basis. The split table comes from the same
  corporate-actions source as the price data (section 6). `splits=[]` means "asserted none", never "unknown".
- **GAAP noise is real.** For example, Meta's Q3 2025 diluted EPS of 1.05 against 3.83 a year later reflects a
  one-off tax item, so SUE on GAAP EPS can swing on items unrelated to the business. Keep the README's caveat.
- **History needed.** At least 12 quarters of EPS per company (4 for the lag plus 8 for the variability window).
- **Foreign private issuers.** SKHY has SEC filings only since 2026 and reports in KRW under K-IFRS; SPOT reports in
  EUR under IFRS with quarterly figures in 6-K press releases. Unless a quarterly EPS history is sourced and its first
  publication dates are recorded, SKHY and SPOT are evaluated on the secondary target only in v1.
- **PRGS** is on the secondary target only this quarter (see the pre-announcement note below).

**Secondary target:** the 5-trading-day return after the earnings release, market-adjusted against a sector ETF. It
needs only prices and the release timestamp, so it applies to every name.

- **Release time** is the SEC acceptance time of the earnings 8-K (or 6-K), converted to New York time: `amc` at or
  after 16:00, `bmo` before 09:30, otherwise `intraday`. Intraday releases are kept but flagged, because part of the
  move happened before the baseline.
- **Home-market releases.** Some foreign issuers publish in their home market before the SEC acceptance time. SK hynix's
  Q3 2026 results 6-K, accepted 2026-10-28 10:01 UTC, states they were provided at 9:00 a.m. Seoul time (00:00 UTC). The
  true public time is the earlier of the two. Store both, use the earlier as `published_at` for the point-in-time check, and
  pass it to the window code as the release time. Until a parser exists, the dataset step must read the stated time from
  the 6-K or fall back to the SEC acceptance time and flag the row.
- **Window.** Baseline is the last close before the release was public (the release day's close for `amc`, the previous
  trading day's for `bmo` and `intraday`). The end is the close five trading days after the baseline. The trading
  calendar comes from the price bars themselves, so holidays need no separate table.
- **Return** is `Adj Close` end over baseline minus one. Excess return subtracts the sector ETF over the same two dates.
- **Sector ETF defaults (open to review):** XLC for NFLX, META, CMCSA, FOXA, VZ and SPOT; XLK for MSFT and PRGS; SMH for
  NVDA, AMD and SKHY.
- **Cross-check.** The two targets can disagree. On the first live check, Netflix's Q3 2026 release had a SUE of +1.74
  (`up`) and a 5-day excess return of about -3%. That is one observation, not evidence, but it is why both are reported.

Rationale: both are checkable, each company produces a new data point every quarter, and filings plus alternative data
are plausible inputs. Reporting both guards against a conclusion that depends on one definition of "surprise".

**Baselines for these targets.** For the SUE class: always predict the most common class in the training window, and
"same class as last quarter". For the return: predict zero excess return, and the sign of last quarter's reaction.

**Universe (v1, decided 2026-12-22):** 11 evaluated names in technology, media and telecom. Small enough that every
feature can be inspected by hand.

| Ticker | Company | Filing forms | Earnings date |
|---|---|---|---|
| NFLX | Netflix | 10-Q, 10-K, 8-K | 2027-01-21 (announced) |
| PRGS | Progress Software | 10-Q, 10-K, 8-K | 2027-01-19 (announced; see the pre-announcement note below) |
| CMCSA | Comcast | 10-Q, 10-K, 8-K | 2027-01-28 (announced 2026-12-17) |
| MSFT | Microsoft | 10-Q, 10-K, 8-K | about 2027-01-27 or 28 (estimate; last year 01-28) |
| META | Meta Platforms | 10-Q, 10-K, 8-K | about 2027-01-27 or 28 (estimate; announces about two weeks ahead) |
| SKHY | SK hynix (Nasdaq ADR, listed 2026-07-10) | 20-F, 6-K (foreign private issuer; KRW, K-IFRS) | about 2027-01-28 (estimate) |
| VZ | Verizon | 10-Q, 10-K, 8-K | about 2027-01-29 (estimate; one calendar says 01-26) |
| AMD | AMD | 10-Q, 10-K, 8-K | about 2027-02-02 or 03 (estimate) |
| FOXA | Fox Corporation (Class A) | 10-Q, 10-K, 8-K | about 2027-02-03 (estimate; one calendar says 02-10) |
| SPOT | Spotify | 20-F, 6-K (foreign private issuer, Luxembourg; EUR, IFRS; 20-F confirmed for FY2018 to FY2025) | about 2027-02-09 (estimate) |
| NVDA | NVIDIA | 10-Q, 10-K, 8-K | about 2027-02-24 (estimate; just past the 8-week window) |

Dates last checked 2026-12-22 against third-party calendars and company releases. "Announced" means the company
published it. "Estimate" means a calendar projection from past patterns, not a company statement. Re-check each estimate
against the company's investor-relations page once the company announces, and before a name enters a run.

**PRGS pre-announcement.** On 2026-12-17 Progress released preliminary Q4 and FY2026 results (revenue about $288M versus
guidance of $297M to $305M, a miss). The full report on 2027-01-19 will mostly confirm numbers already public, so the
earnings-surprise target for this quarter is largely resolved before the event and is not a clean test. For PRGS this
quarter, use only the 5-day-return target, or exclude it from the surprise metrics and say so. The pre-announcement is
itself a filing (8-K) and a useful fixture for the brief agent.

**Display-only, outside every evaluation: ANT (Anthropic).** Listed on Nasdaq on 2026-11-19, so it has no earnings
history, no consensus history and no backtest. It appears on the dashboard and in the forward log only, and is labelled
as such. Do not use ANT in any reported result. (Superseded 2026-12-22: the brief agent was first going to run on
Claude, which Anthropic makes, so ANT briefs would have been written by the issuer's own model family. The project now
uses Gemini, which removes that particular conflict. Every brief still records its model vendor and id, so the
provenance is visible whichever model wrote it.)

**Phase 2 cohort (not built in v1): COST, CVX, JEF.** Added only after v1 is working, evaluated separately, with the
question "does the approach generalize beyond TMT?" stated here in advance so a good result is not a cherry-picked
addition. These names need sector-specific features, which is why they wait.

**Dropped: BRK-A.** Not TMT, and GAAP earnings are dominated by investment gains, which fits an earnings-surprise
target poorly.

**Known limits of the universe.** NVDA, AMD, SKHY, MSFT and META share the AI trade, so the effective sample is smaller
than 11 and results must say so. SKHY has SEC filings only since 2026 and files different forms from the rest. PRGS is a
small cap with thin coverage, so alt-data signal is expected to be weak.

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

**Framework (decided 2026-12-22): LangGraph.** Every agent in this project is a node or a subgraph of one LangGraph
`StateGraph` over a typed state. Nodes are plain Python functions, and conditional edges carry the control flow. The
LLM is reached only through a small `LLMClient` interface, so graph nodes and tests never touch a vendor SDK directly,
and a fake client drives every test offline.

**Graph structure.** The shape is fixed now, even though the nodes are built in the order of section 9. Unbuilt nodes
exist as stubs that pass state through, so the graph always runs end to end.

```
START
  └─► supervisor.plan            (top tier)  choose names and sources for this run, set the budget
        └─► fan out per ticker (LangGraph Send, parallel)
              ├─► FILINGS AGENT (subgraph)
              │     route (router tier + regex) ─► brief (mid tier) ─► verify (code)
              │       ─► repair once if claims were rejected (mid tier) ─► verify (code)
              │       ─► diff vs previous filing (code) ─► summarize diff (mid tier) ─► verify (code)
              └─► ALT-DATA AGENT (subgraph)
                    collect trends, news, jobs (code, timestamped) ─► triage (router tier)
                      ─► brief (mid tier) ─► verify (code)
        └─► join ─► feature store (code, point-in-time guard) ─► score (code, the transparent model)
              └─► supervisor.reconcile (top tier)  cross-check features against each other and the score,
                  flag conflicts, request at most one targeted re-run
                    └─► emit (code)  forward log, dashboard data, run report ─► END
```

- **Agents are subgraphs.** The filings agent and the alt-data agent each own their nodes, state and tests, and the
  supervisor treats each as one unit.
- **Code nodes versus model nodes.** Verify, diff, collect, the feature store, the score and emit never call an LLM.
  Only route, brief, repair, summarize, triage and the two supervisor nodes do.
- **Budget guard.** Every model node goes through one budget check. A conditional edge sends the run to a report-and-stop
  exit when the cost cap would be exceeded, so no node can overspend or degrade silently.
- **Why the supervisor is not first.** It needs real sub-agent outputs to reconcile, so it is built last. Its place in
  the graph is reserved from the start.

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
6. **Faithfulness flag (a flag, never a gate).** The verifier proves a quote exists and its numbers are in it, not that
   the claim reads it correctly. A judge model sees each sourced claim, its quote and about 700 characters of
   surrounding filing text (so it can read table headers) and returns `supported`, `partial` or `unsupported` with a
   one-sentence reason. `partial` and `unsupported` mark the claim `needs_review` and keep it, because a judge can be
   wrong. Typical catches: a dropped "approximately" or "expected", an announced date stated as the effective date, a
   heading generalized beyond what it labels, swapped actual and guidance columns, a negation flipped, an invented
   cause. The judge uses `MODEL_JUDGE` for one brief and `MODEL_JUDGE_BULK` for high-volume runs. It is skipped, with the
   status recorded, if no judge is configured, the model has no price, the budget is exhausted or the provider fails.
   Judge and writer are both Gemini models, so they can share blind spots; the labeled check in `docs/eval_log.md` is the
   evidence for how well it works.

## 6. Data sources

| Source | Use | Point-in-time? | Notes |
|---|---|---|---|
| SEC EDGAR | 10-Q, 10-K, 8-K, earnings releases; 20-F and 6-K for foreign private issuers (SKHY, SPOT) | Yes (acceptance timestamp) | Free. Identifying User-Agent required, at most 10 requests per second. The client must handle both form families |
| Prices | Returns, sector ETF | Partly | Yahoo Finance via `yfinance` (decided 2026-12-22). Unofficial and free, for research use. Yahoo's `Close` is already split-adjusted (a live check showed Netflix near 112 before its 2025 split date) and `Adj Close` also adjusts for dividends. Both are revised retroactively and truly unadjusted prices are not available, so a series is consistent only within one pull. Rules: store every pull whole with its retrieval time and make it visible only from then; compute a return from the `Adj Close` of a single pull per series, never by splicing pulls; refuse a pull taken before the return window closed. The split table comes from the same source and also feeds the EPS adjustment (section 3) |
| Intraday bars | Reaction-size experiment | Yes (bar timestamps) | Databento `ohlcv-1m`, single-venue feeds only (`XNAS.ITCH`, `XNYS.PILLAR`) from 2018-05-01, because consolidated history starts 2023-03. Priced per request and capped. Tested once (docs/eval_log.md, 2026-12-23): no gain over the daily signals |
| Google Trends | Search interest | Partly | Unofficial, rate-limited, values are re-scaled per query; store raw pulls with the date retrieved |
| News | Tone and events | Limited | GDELT's DOC 2.0 API searches only roughly the last 3 months (GDELT's own announcement), asks for at most one request per 5 seconds, and returned HTTP 429 to every probe on 2026-12-23, so it supports forward collection only. History before that needs the GKG tables in BigQuery (a Google Cloud project; raw GKG files are 96 a day) and has not been tried. Other sources only from the day collection starts |
| Job postings | Hiring signal | **No history** | Forward-collected only; first to cut if time is short |
| Consensus EPS | Street-beat experiment and forward log | Partly: stamped at retrieval, history reconstructed | Yahoo's earnings table via `yfinance`, single source, no definitions. Not the primary target (section 3). See "Basis of Yahoo's street figures" below |

Anything with no history is evaluated only through the forward test, and the README says which signals are which.

### Basis of Yahoo's street figures (added 2026-12-30)

Yahoo's earnings table gives an estimate, a reported EPS and a surprise percent, and defines none of them. Alpha Vantage's
documentation does not define its equivalents either (read 2026-12-30). Three things were measured against the companies'
own releases and Alpha Vantage (docs/eval_log.md, 2026-12-30; filings read by subagents, 31 quarters of 18 companies in all):

- **"Reported" is sometimes GAAP and sometimes adjusted, and which one depends on the company and the quarter.** For
  Constellation Brands Yahoo's reported EPS is the company's "Comparable EPS" in all four quarters read. For WSM, LULU, TSCO and
  CTAS it is the GAAP figure in the quarters read, against an estimate that sits near the adjusted figure; Yahoo's surprise for
  those quarters is wrong-basis by construction (WSM 2026-08-26: +38% on Yahoo's figures, +2% on the company's non-GAAP).
- **The two Yahoo versions seen so far look like two bases, not a right one and a wrong one.** Where the two saved pulls differ in the reported
  figure, the alternate pull equals the release's printed GAAP EPS in 10 of 11 testable quarters drawn at random from the
  differences, and the pull the log is built from does in 1 (it carries figures that look analyst-adjusted: Costco 5.15 for a printed
  5.29 less a stated $0.14 tax benefit). Each pull's estimate and reported figure move together, so each is consistent on its
  own basis. That is an inference: releases do not print the consensus, so the estimate side cannot be checked against them.
- **The label is stable and the size is not.** Across 4,679 quarters in both pulls the beat, in-line or miss call in whole cents is the same
  in 99.2% and the model's own beat flag differs in 0.77%. The reported figure differs by more than $0.02 in 2.1% of quarters
  and the estimate in 2.7%, and the surprise percent, and so `last_surprise_pct` and `mean_surprise_4`, move for the names
  affected (in a 25-name random draw, `mean_surprise_4` moved by 2 points or more for 24% on Alpha Vantage's figures, by 5 or more for 12%).

Rules that follow:
1. Nothing may call Yahoo's reported figure "GAAP" or "adjusted", or its surprise a surprise "against consensus" without the
   words "Yahoo's" and the single-source note. The dashboard says once, at page level, that a reported figure can be GAAP against an adjusted estimate.
2. The street-beat model and its forward log are frozen and stay on the pull they were built from. This finding does not change
   them and is not a reason to refit.
3. The retry guard in the log and grade steps (it pulls again when the past figures no longer match the log) is, plausibly,
   enforcing one basis as well as catching a bad pull; that is an inference, not tested. It stays.
4. A new street experiment must pre-register its basis. See section 12.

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

Streamlit, refreshed on a schedule as new data lands. Built in stages (decided 2026-12-29): the forward-log page
first, because it needs no model change; the evidence and performance pages after.

**Unranked, beside baselines (decided 2026-12-29).** The table does not rank. It lists each name by its expected release
date, shows P(beat) next to the baselines it has to beat (own beat rate over the last 8 quarters, all quarters, the pooled
rate, last quarter's outcome), and shows no upcoming estimate (the log holds only its hash). Sorting is the reader's
click, not a default. No ranking column, no "top picks", no buy or sell wording. A number with no graded releases behind
it is labelled as such on the page, in words, above the table.

Spotlight page (built second, stage 1 of 3; decided 2026-12-29). A short list of companies reporting soon whose recent
earnings surprises against the analyst estimate were the largest, each on a card with its figures and a one-sentence
reason. It is deliberately a different thing from the table, so it has its own rule, and the rule never reads the model:

- Selection: names whose release is ahead and within 7 days; ordered by the size of the 4-quarter average surprise, in
  either direction, then by ticker; at most 6 cards. P(beat) is not an input and is not shown, so the page is not a list
  of picks. A test changes P(beat) and checks the cards do not move.
- An empty week: if nothing is expected within 7 days, the window starts at the first release that is ahead and runs 7
  days from it, and the page says so in words. It does not switch to "just reported", which is a different question. If
  no release is ahead at all, one line says there is nothing to spotlight.
- Card: ticker, expected date, average surprise over the last 4 quarters, last quarter's surprise, how many of the last 8
  reports beat the estimate beside the pooled rate, a templated sentence built from those numbers (past figures only; no
  forecast, no direction-of-price wording), and the forward-log entry the figures were read from.
- Every figure is read from the committed log entry (the log's per-quarter surprise is capped at 50%). Code chooses the
  names and writes the sentences; no model and no vendor is called.
- No per-card disclaimer. The not-advice line is the page footer, once.
- Stage 2 (built 2026-12-29, not yet scheduled): a news note per card from Tavily, under the citation contract (each
  claim has a link and a verbatim quote that code finds in the stored snippet; a verifier failure means the claim is not
  published; the judge only flags). `python -m equity_agents spotlightnews` writes `data/spotlight/news.json`; the page
  only reads it, shows nothing for a name with no verified claim, and hides a file older than 14 days. A flagged claim
  gets one repair attempt (the model rewrites it to say only what its quote supports; the rewrite must pass the code check
  and be judged again), and if still flagged stays visible with a marker. Sources are an allowlist (Yahoo Finance, Reuters, Finviz /news/, PR Newswire, Business Wire,
  Morningstar /news/ and investor-relations hosts), enforced in code. Code removes quote and rating pages, price-move headlines, off-topic and undated items,
  and items whose date disagrees with the date in their URL, before the model sees anything, and rejects any claim whose
  quote or sentence carries price-move, rating or advice wording. Live-only. The weekly `spotlight-news` workflow
  (docs/spotlight_news.md) pushes the file to a review branch and opens a pull request with a review sheet; merging it
  is the publication step, and the workflow never commits to `main`. Alpha Vantage is not used for blurbs (its terms are
  unread and news sentiment is a premium feature). Stage 3: a "just reported" section, which needs the grade record to store the size
  of the surprise.

Forward-log page (built first):

- Top section: title with a chain badge (green and "intact", or red and "broken") and the log's age; a one-line
  statement of what the page is; a "how to read this page" panel (what a beat is, what each baseline is, why nothing is
  ranked, the known limits including the single data source); four counts (names scored, next release, releases graded,
  names awaiting a grade); an evidence-progress card that shows how far graded releases and quarters are from the
  thresholds a first reading needs; and a chart of expected releases per week, so a reader can see when evidence arrives.
- Look: colours, font sizes and chart palettes live in `.streamlit/config.toml` (light and dark), with no custom CSS and
  no web fonts, so a visitor's browser calls no third party. Built from native Streamlit elements only.
- Filters above the table: release window, state, and a ticker search.
- Header: chain status (intact or broken, from the same hash check the CLI uses), entries, names, skipped names with
  reasons, releases graded, the reading text from `street_report` (it says when n is too small to support a conclusion).
- Table: one row per name, latest entry, with data age and days to the expected release.
- Drill-down per name: every entry logged for it, what changed between entries, and a flag on entries written after an
  accepted revision of Yahoo's history.
- The earlier SUE-class log shown as a secondary table, without its rank column.
- Reads the committed files only; it never calls a vendor or a model and never writes.

Later stages:

- Drill-down per stock (filings): the filing brief with numbered citations, each linking to the source with the quote
  expandable; the "what changed" diff against the same company's previous filing; alt-data panels with their sources.
- Performance page (built 2026-12-30): backtest results with n, baseline and interval on every row, and the forward test's
  progress toward a first reading. `python -m equity_agents performance build` copies each comparison out of the saved
  experiment reports in `data/models/` (gitignored) into `data/performance/results.json` (committed, with the SHA-256 of
  every report); the page reads only that file and the forward log. Nothing is recomputed, and each row shows the interval
  its verdict was judged on (95%, or 99% for the tree models, which made six comparisons at once), so the two always
  agree; a test checks this on the committed file. The street-beat model comes first; the earlier filings-based
  experiments are in a closed section. Rows are never ranked, and the page says they are backtests (reconstructions), not
  the forward test. Forward-test results will be added as releases are graded.
- Footer on every page, including the first: research prioritization, not investment advice.

## 9. Build order

Stop at any layer that is solid. Steps 1 to 3 already make a credible project.

Status 2026-12-23: steps 1 and 2 are built, including the faithfulness flag (for filing briefs and for risk-factor diff
claims), table coverage step, tracing and a risk-factor diff between consecutive 10-Ks (a 10-Q only gets a code status,
since it usually points back to the 10-K). Step 2 has been run live on earnings releases from Progress, Netflix, Spotify
and SK hynix and on one 10-K pair (see `docs/eval_log.md`, which also lists what is still open). Guidance is reported per
metric, each item needing its own verbatim quote, with the overall label (`none`, `introduced`, `raised`, `lowered`,
`maintained`, `withdrawn`, `mixed` or `unsupported`) derived by code and never by the model. The diff brief sends changes in
batches with code-computed word deltas and must account for every change (described, or skipped with a stated reason). A
command line (`python -m equity_agents check|brief|diff`) runs both agents under a cost cap, and `evals/` holds the
drivers, gold labels and pinned filing text.

The LangGraph run graph is built (`runner.py`, `python -m equity_agents run`): plan, a parallel fan-out per ticker to the
filings agent (brief plus risk-factor diff, both real) and the alt-data agent, join, a conditional budget-stop edge,
feature store with a point-in-time guard, score, reconcile and emit. Real today: the filings agent, the join, the
feature store and emit. **Stubs, listed in every report:** `plan` (code only, no model call), the alt-data agent, `score`
(returns no scores and no ranking) and `reconcile`. The budget guard reserves each call's worst case, so parallel branches
cannot together pass the cap.

The earnings-event dataset is built (`dataset.py`, `splits.py`, `baselines.py`, `python -m equity_agents dataset build`):
one row per company-quarter for the nine evaluated domestic filers, with both targets, no model call and no cost. Rules
fixed in code before any result: a release is matched to the latest quarter that ended at least 7 days before it and at
most 110; a quarter with two Item 2.02 releases is kept but excluded from both targets; only simple ratios from the price
source count as share splits (spin-off adjustments do not); a training row counts only once its label was known when the
test quarter began; at least 40 training rows before a fold is scored. SKHY and SPOT are not built (no automatic
release marker for 6-K filers). `baselines.py` scores the naive baselines of section 3 walk-forward; see `docs/eval_log.md` for the numbers and
their limits.

Step 3 is built (2026-12-23): `signals.py`, `model.py`, `backtest.py`, `forward.py`, `scoring.py`, with the commands
`model backtest` and `forward log|grade|report`. Decisions I made where this file was silent, open to review:

- **The score** is `P(up) - P(down)` from a softmax regression on the SUE class (-1 to +1); names are ranked by it. The
  5-day return model's prediction is logged and ranked too, but is a record, not a recommendation.
- **Four signals, all code-only, fixed before any result:** last SUE, mean of the last four SUEs, last 5-day excess return,
  and 20-day stock-minus-ETF drift up to the last public close. Regularisation is fixed at L2 = 1.0, and nothing is tuned.
  The report states the number of features tried.
- **Backtest signals are reconstructed.** Filings and prices were fetched after the events, so a backtest signal cannot
  satisfy "retrieved before t". The guard checks `published_at` for it (as section 7's second sentence says), flags it
  `reconstructed`, and the backtest is reported as a reconstruction. Forward signals are never reconstructed: both stamps
  count, and a signal fetched after the log time is refused.
- **A fixed verdict rule:** a model "beats" a baseline only if the 95% interval of the paired difference, resampled by
  calendar quarter, is entirely above zero; "worse" if entirely below; otherwise not distinguishable.
- **The forward log** is a hash-chained JSONL file, append-only in code and in git; grades live in a separate file; a
  release with two earnings filings is recorded as excluded rather than left waiting. For Progress this is stricter
  than section 3 (which allows its 5-day return): it excludes both targets for a quarter with a pre-announcement.
- **Run graph (updated 2026-12-28):** `score` and `reconcile` there are real when a street-beat forward log is present: `score` reads the log's latest entry for each name, never ranks and never recomputes; `reconcile` is code only and lists mechanical conflicts. Without a log both stay stubs and the report says so. The SUE score is still not wired in.
- **Tree models were also tried** (a depth-3 tree and a 300-tree forest, fixed hyper-parameters, 99% intervals for the
  six comparisons). Neither beat its baseline; see `docs/eval_log.md`. The score remains the softmax model's.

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
- Models (revised 2026-12-22 from Claude to Gemini), Google Gemini API through the `google-genai` SDK, key in
  `GEMINI_API_KEY`. Three tiers set by environment variable, with **no model id in the code or in this file**: Gemini
  model names and availability change often and the sources disagree, so the ids are read from `.env` and checked
  against the key's live model list (`models.list`) at startup. A configured id the key cannot use stops the run with a
  clear error and never falls back silently.

  | Tier | Env var | Used for |
  |---|---|---|
  | Supervisor (top tier) | `MODEL_ORCHESTRATOR` | Orchestrator: plans each run, assigns work, reconciles subagent outputs, decides what to re-run, writes the cross-stock synthesis. Few calls |
  | Subagents (mid tier) | `MODEL_SUBAGENT` | Filing brief agent, alt-data and news agent: structured extraction and summarization with cited claims |
  | Routing and volume (lowest tier) | `MODEL_ROUTER` | Classifying filings and sections, routing items to the right agent, first-pass triage of headlines and postings, any high-volume low-judgment step |
| Faithfulness judge, simple | `MODEL_JUDGE` | Flag claims whose wording does not follow from their quote, for one brief at a time |
| Faithfulness judge, bulk | `MODEL_JUDGE_BULK` | The same check when judging many briefs or more than 40 claims at once |

- **Free versus paid tier.** Google says free-tier content may be used to improve its products and paid-tier content
  is not. Only public SEC filings, public prices and public web data are sent, never personal data, but prefer a paid
  key for any run whose output is kept, and never put anything private in a prompt. Free-tier rate limits are low and
  will slow the larger filings.
- **Thinking tokens are billed.** Gemini reasoning ("thinking") tokens count toward output cost. The cost cap counts
  them, from the usage metadata of each response, and the price table lives in config and carries the date it was
  last checked, because rates change.

- Escalate a task up a tier only when a cheaper tier fails its tests on stored fixtures, and record why. Do not default
  upward.
- **The verifier is code, not a model.** The quote check, the point-in-time check and the schema validation never call
  an LLM, so no tier can talk its way past them.
- **Observability (added 2026-12-22).** Every node and LLM call is an OpenTelemetry span with OpenInference attributes,
  exported to a local Arize Phoenix server when `setup_tracing` is called, and a no-op otherwise. The core depends only
  on `opentelemetry-api`; Phoenix lives in the optional `observability` dependency group. A run's root span records the
  agent-quality outcomes (claims verified, first-pass and final rejections, repair used, stability across runs,
  guidance label, cost, call count). These measure the agent, not the model's predictions: whether the scores predict
  is judged only by the walk-forward backtest and the graded forward log (section 7). Traces stay local, and
  `TRACE_CONTENT=0` records metadata only.
- Per-run cost cap: `LLM_COST_CAP_USD`, default 5, enforced before each call from a running token count. A run that
  would exceed it stops and reports, never degrades silently to a cheaper tier.

## 11. Honesty rules for the README and any CV or letter that cites this project

- Claim only what exists and ran. A planned feature is described as planned.
- No performance number appears until the forward test or backtest produced it, with n stated.
- Describe the evaluation design as the contribution before describing any result.

## 12. Open decisions

- [x] Prediction target (decided 2026-12-22, section 3): SUE proxy from GAAP diluted EPS, plus the 5-day excess return
- [x] Universe list (v1 decided 2026-12-22, section 3). Remaining: re-check the estimated earnings dates when companies announce them
- [x] Price data provider: Yahoo Finance via yfinance (section 6)
- [x] Model tiers: top, mid and lowest tier by role (section 10), vendor changed from Claude to Gemini on 2026-12-22. Cost cap defaults to $5 per run and can be revised after the first real run
- [x] Orchestration framework: LangGraph (section 4)
- [ ] Gemini model id for each tier: pick from the key's live model list once the key is in `.env`
- [ ] Public or private repo
- [ ] Optional extension: data versioning with DVC and private cloud storage (section 13.1). Not started; triggers listed there
- [ ] **Basis of the street surprise for any new experiment (opened 2026-12-30, section 6 "Basis of Yahoo's street figures").** Not decided. The estimate and
  the reported figure must be on the same basis or the label means nothing. Options, with what each costs: (A) GAAP on both sides: the reported side is point-in-time from EDGAR,
  but consensus is not GAAP, so the estimate has no matching source; (B) the street's adjusted basis from a vendor: matches the estimate, but the vendor's definition is undocumented
  and not reproducible; (C) both, with the result required to hold on each (a robustness check, not a choice); (D) keep only quarters where the two bases give the same label (99.2% of
  quarters), which drops the quarters with a one-off, the ones that matter most, so the screen must be reported with the result. Whatever is chosen is written into the pre-registration before any data is read.
- [x] Analyst node with cash-flow projections (decided 2026-12-28, section 13.2): no LLM analyst and no projection in the score. Open: build the code-only fundamentals node as a pre-registered experiment; the scenario panel waits for the dashboard

## 13. Optional extensions

Nothing here is needed for any claim the project makes, and none of it is built. Each item says what it would add,
what it would cost, what must be true before it is worth building, and what it must not change.

### 13.1 Data versioning: DVC with a private cloud remote (added 2026-12-28)

**What it adds.** Today a forward-log entry records the hash of the Yahoo pull it was built from (`pull_sha256`, and the
`data_version` tag on a feature), which *identifies* a version but cannot *return* it. The raw pull is kept only as a
GitHub Actions artifact for 90 days. DVC would store each raw pull permanently in a private bucket, content-addressed by
hash, with a small pointer file committed to git. Then any logged entry or grade can be traced to the exact bytes that
produced it, years later. That is the missing piece for three things the project already cares about:
- **Replay.** `replay_check` and the grading guard compare a log entry with the pull of the day. With stored versions
  they can be rerun against the pull the entry came from, not only today's.
- **The two-version Yahoo problem.** Both versions would be kept, so a later source (Alpha Vantage, WRDS/IBES) can be
  compared with the version the log actually used, not with whichever one arrived last.
- **Reproducibility.** A reviewer given access can restore the frozen backtest data and every live pull by hash.

**What goes in the store, and what stays in git.**
- In the store: the raw weekly Yahoo pulls (`data/consensus/live/`), price pulls, `crosscheck` reports and the Alpha
  Vantage responses they came from, and any Databento bars pulled later. Third-party data whose redistribution terms
  are unread (Yahoo's, Alpha Vantage's) therefore stays **private**; that is the reason for a private remote rather than
  a public branch.
- Stays in git: the forward log and its grades (the audit trail, public and hash-chained), the fixed model file, code,
  docs, and the DVC pointer files (hashes and sizes only, no data).

**Size and cost.** A raw pull is about 3.9 MB (about 0.4 MB compressed); a weekly pull is about 22 MB a year before
compression. Storage at that size costs very little on any of the main clouds, but the price is the provider's to state,
and the owner should check it. Egress matters only if the data is restored often.

**Design.**
- One remote: a private bucket on S3, GCS or Azure (the owner's choice; **the owner creates the bucket and credentials**
  and adds them as repository secrets and to `.env`; an agent never signs up or creates storage).
- The street-forward workflow adds a step after the pull: `dvc add` the new pull, `dvc push`, and commit the pointer
  file in the same commit as the log entries it supports. A log commit therefore pins its own data.
- DVC is an optional dependency group (as `observability` is). Tests never need it, the network or a key.
- **[DECIDE] failure policy.** Default: the log step writes nothing if the push failed, so no entry ever refers to data
  that cannot be recovered. The cost is a skipped week during a storage outage. The alternative (write anyway and
  push later) keeps the log current but can leave an entry whose version is gone.

**Worth building when.** (a) The Alpha Vantage spot check or any later source needs both Yahoo versions kept for
comparison (met in part on 2026-12-30: the comparison of the two bases was possible only because two pulls happened to have been saved), or the version fingerprint shows the alternate version recurring; (b) the 90-day artifact window is about to
lose a pull that a log entry depends on; or (c) the dashboard needs to serve historical pulls. Until one of these is
true the artifact is enough.

**Acceptance.** On a clean clone with the credentials, restoring a pointer by hash returns bytes whose SHA-256 equals
the logged `pull_sha256`, and `replay_check` run against that restored pull reproduces the entries made from it. A test
fails if any log entry's `pull_sha256` has no stored pull.

**Must not change.** The forward log stays append-only and hash-chained in git, the workflow stays the only writer,
nothing in the store is ever overwritten, and no performance claim depends on the store.

**Considered, and why Delta Lake is not the archive.** The archive's job is to return the *exact bytes* a pull had, so
that the stored file hashes to the logged `pull_sha256`. DVC stores files as they are. Delta Lake stores tables as
Parquet and would re-encode each pull, so the original bytes (and their hash) would not come back unless the raw file
were also kept as a binary column, which defeats the point. The data is also small, has one writer and is append-only,
so transactions and concurrent-write handling buy nothing here. A plain content-addressed bucket would meet the need
without DVC; DVC is preferred because it is the standard tool for this job and keeps the pointer-in-git pattern without
custom code.

Delta Lake (or plain Parquet) has a real use on top of the archive, as a **derived analysis table**: one row per
(pull hash, ticker, release date, estimate, reported), rebuilt from the stored pulls, so questions such as "which
quarters differ between versions, and by how much" become one query instead of a script over files. That is a later,
optional layer; it would be rebuilt from the archive and never be the record.

### 13.2 A fundamentals node and a scenario panel, not an LLM analyst (added 2026-12-28)

**The question.** Should the graph get an "analyst" node that projects cash flows when evaluating a company, and should
that feed the model? **Decision: no LLM analyst that chooses assumptions and no projection in the score.** Two
code-only forms fit the project's rules, below. Reasons for the refusal:
- *Wrong target.* The model predicts whether a company beats consensus EPS at its next release. A cash-flow projection
  values a company over years and is dominated by the discount rate and terminal growth; it carries little information
  about next quarter's surprise.
- *Unverifiable.* The verifier proves a quote exists and its numbers are in it. A projected figure has no source, only
  assumptions, and a model choosing growth and margin assumptions is an opinion with false precision.
- *Breaks the rules.* Anything a model produces is live-only and not backtest evidence; a projection that ends in a fair
  value reads as a price target; the spec says the tool never emits buy or sell calls and the table is unranked.

**A. Fundamentals node (code only; a candidate model input, only through an experiment).**
- *What.* Earnings-quality measures computed from reported figures, each as of the filing date: operating cash flow
  against net income, accruals against average assets, year-on-year change in gross margin and in operating margin,
  and the change in working capital against revenue. Five measures, fixed in the pre-registration; the number tried is
  stated with every result.
- *Source.* SEC XBRL company facts, where every value carries its filing date. **Open check before any use:** that the
  filing dates and restatements behave as point-in-time for these items (a restated figure must not appear earlier than
  its restatement), in the same way the SUE target's EPS was checked.
- *How it could enter the model.* The street-beat model is fitted once and never refit, so these measures never touch
  it. They would form a **new model** under a new pre-registration, compared with the existing logistic model by the
  fixed verdict rule (paired difference in log loss, resampled by calendar quarter). Backtest results on them are a
  reconstruction and labelled so. A new model gets its own forward log; entries are never added to the existing one.
- *Also useful with no experiment.* The measures can be shown in the dashboard's drill-down as context, with their
  source and filing date, clearly not part of the score.

**B. Scenario panel (dashboard only; never logged, never scored).**
- *What.* Code projects free cash flow (reported operating cash flow less capital expenditure, last four quarters) from a
  fixed growth path that fades from trailing growth, capped, and shows a **grid of present values per share** across
  fixed ranges of discount rate and terminal growth. The ranges and the fade rule live in config and are printed on
  the panel. There is no single "fair value", no price target, and **[DECIDE]** no comparison with the market price (a
  comparison reads as a call; leaving it out makes the panel less useful but keeps it inside the no-calls rule).
- *The model's part.* It may describe what the grid shows (for example, how fast the value falls as the discount rate
  rises). Every number it quotes must appear in the computed table, checked in code like any other claim.
- *Label.* "An illustration of stated assumptions, not a forecast." Names with negative free cash flow show "not
  meaningful". It is live-only, so it is not evidence about the model.

**Status (2026-12-31).** The node and its point-in-time check are built and passed: `src/equity_agents/fundamentals.py` (5 measures,
first-filed values, as-of guard), `evals/fundamentals_pit_check.py`, results in docs/eval_log.md (2026-12-31), two names checked by
hand (META, WSM). **Panel (2026-12-31)**, the "also useful with no experiment" use above: `python -m equity_agents fundamentals build`
writes `data/fundamentals/latest.json` (the five measures per logged name, each with its quarter, the day it became public and its
SEC accession numbers), and an "Earnings quality" expander on each Spotlight card shows them, labelled as context and not part of
P(beat). The measures were fixed before any result, so the panel chooses nothing. Names with no saved SEC facts are left out of
the file rather than filled in; `--fetch` downloads them (one SEC request per name). Not built: the experiment (which would be a
new model with its own pre-registration, including which of first-filed and latest-public-by-as-of it uses).

**Worth building when.** A: after the dashboard's forward-log page exists and the point-in-time check above passes, as
its own pre-registered experiment. B: with the dashboard, after A reports, so the panel does not shape which
measures are chosen.

**Acceptance.** A: every measure is computed only from facts filed on or before the prediction time (the existing
point-in-time guard refuses otherwise); two names are checked by hand against their filings; the experiment report
states n, the features tried and the verdict. B: the same inputs always give the same grid (tested), no output is
ranked or labelled buy or sell, and the footer is present.

**Must not change.** The street-beat model and its forward log, the verifier as the only gate, and the rule that no
model picks a number that appears in a score or a table.
