# Paid and keyed data sources: Databento, Alpha Vantage, Tavily

Written 2026-12-28. Each section says what the service is, its main features, and what this project uses it for. The
vendor facts come from the vendors' own documentation pages read on that date; anything a page did not state is marked
**not stated**, and anything I could only read as a summary is marked **[summary]**. Prices and limits change, so
re-check the vendor's page before relying on a number.

The yfinance pulls that feed the street-beat forward log need no key and are not covered here.

| Service | Key variable | Status in this project | Spend so far |
|---|---|---|---|
| Databento | `DATABENTO_API_KEY` | Used once, for the reaction-size experiment. Null result; not pursued further. | $6.72 (that run's cap was $10; the account cap is $50) |
| Alpha Vantage | `ALPHA_VANTAGE_API_KEY` | Used by `crosscheck`, a spot check of saved Yahoo pulls on a seeded sample. Run on 2026-12-28 (22 of that day's 25 requests) and again on 2026-12-30 (25 requests, one pull, seed 20261230). | 25 free requests a day, rolling window |
| Tavily | `TAVILY_API_KEY` | Key is set. Read by `spotlightnews` only (news notes for the dashboard's spotlight page). | 2 credits per name per run (two searches), inside the free 1,000 a month |

## What "live" means in this document

The word is used in two senses, and every "Live role" line below is about the first.

1. **Live in this project: the running system.** The scheduled workflow, a run of the graph, the dashboard. It works on
   data as it arrives, today. The opposite is the **backtest**, which replays history on frozen, hashed data. A
   **live-only** feature may appear in the running system but never counts as backtest evidence, because we cannot
   rebuild what it would have said on a past date (model-written news summaries are the standard example).
2. **Live in the vendor's sense.** Databento's **Live API** streams real-time data; its **Historical API** downloads
   past data. Tavily's "real-time search" is the same idea.

Each service's "Live role" says what it would do in the running system, if anything.

---

## 1. Databento

**What it is.** A market-data vendor: "live and historical market data" from exchanges, billed like a utility bill
(usage-based), with a Python client. Pricing page: "Over 45 exchanges", "15+ years historical data".

**Main features**
- **Historical API.** Time series by date range (`timeseries.get_range`, returns a frame via `to_df()`) and batch jobs
  (`batch.submit_job`, re-downloadable for 30 days at no extra charge **[summary]**).
- **Live API.** Streaming real-time and intraday data. Billed per message plus pass-through exchange licence fees.
  **This project does not use it.**
- **Datasets by venue.** Examples named in the docs: Nasdaq TotalView-ITCH (`XNAS.ITCH`), NYSE Integrated
  (`XNYS.PILLAR`), US Equities Consolidated SIP, CME Globex, OPRA options.
- **Schemas.** MBO (full order book), MBP-1 and MBP-10, TBBO, BBO, Trades, OHLCV (second, minute, hour or day
  intervals), instrument definitions, statistics, status, corporate actions, adjustment factors, security master.
- **Cost endpoint.** `metadata.get_cost(...)` returns the price in US dollars of a request before it is made (it may be
  overstated unless start and end align to 10-minute boundaries). Metadata, symbology and account calls are free
  **[summary]**.
- **Pricing.** Priced by uncompressed size ($/GB); per-GB rates are **not stated** on the pages read. Plans on the
  pricing page: usage-based (pay as you go), Standard $199 a month (includes live data), Plus $1,750 a month (annual
  contract), Unlimited $4,500 a month (annual contract). "$125 in free credits" at signup, expiring after 6 months, one
  set per team.
- **Limits.** 100 time-series requests per second, 20 metadata requests per second, 20 batch submits per minute
  **[summary]**.
- **Licensing.** "Databento doesn't apply any redistribution restrictions" but passes through each venue's licensing;
  "most of our datasets can be redistributed internally or externally after 24 hours". Per-dataset terms are in their
  data catalog (not read). Plan-level commercial and external-distribution rights differ by plan; the comparison table
  was garbled in the fetch, so read it yourself before any redistribution.

**What this project uses it for**
- **Only** the pre-registered reaction-size experiment (`intraday pull`, `src/equity_agents/intraday.py`): `ohlcv-1m`
  minute bars, regular session only, single-venue feeds (`XNAS.ITCH`, `XNYS.PILLAR`) from 2018-05-01, for the nine
  original names. Every request is priced with the cost endpoint first and the pull stops at a hard cap. The command's
  default is $10 per run (`--cap` changes it). The account-level cap is $50, as stated by the project owner (not
  verified against the vendor's billing page); it is the ceiling over all runs together, so a per-run cap should stay
  well under it.
- Result: null. 81 pieces cost $6.72 of the $10 cap. Databento "is not pursued further for this question" (see
  `eval_log.md`, the intraday entries).
- The pulled bars are local, not committed (third-party data; see licensing above).

**Live role.** None today. The forward log does not use intraday data. A live use would need Databento's Live API and
a Standard plan or above, which is not justified by a null result. The tooling stays for any future pre-registered
intraday question.

**Cautions.** Minute bars cost real money. Always `--dry-run` first. The eval log lists 11 days Databento flagged as
"reduced quality"; those carry through any result that uses the bars.

---

## 2. Alpha Vantage

**What it is.** An API for stock, fundamental, forex, crypto, commodity and economic data. A key goes in the `apikey`
query parameter; responses are JSON (default) or CSV (`datatype=csv`, on most endpoints).

**Main features**
- **Core stock data.** `TIME_SERIES_INTRADAY` (premium), `TIME_SERIES_DAILY`, `TIME_SERIES_DAILY_ADJUSTED` (premium),
  weekly and monthly series, `GLOBAL_QUOTE`, `SYMBOL_SEARCH`, `MARKET_STATUS`.
- **Fundamentals.** `OVERVIEW`, `INCOME_STATEMENT`, `BALANCE_SHEET`, `CASH_FLOW`, `SHARES_OUTSTANDING`, `DIVIDENDS`,
  `SPLITS`, `LISTING_STATUS`, and the three earnings endpoints below.
- **Earnings endpoints.**
  - `EARNINGS`: "annual and quarterly earnings (EPS) for the company of interest. Quarterly data also includes analyst
    estimates and surprise metrics." Parameters: `function`, `symbol`, `apikey`.
  - `EARNINGS_ESTIMATES`: annual and quarterly EPS and revenue estimates, "along with analyst count and revision
    history".
  - `EARNINGS_CALENDAR`: upcoming scheduled earnings, CSV; optional `symbol` and a `horizon` of 3, 6 or 12 months
    **[summary]**.
- **Alpha Intelligence.** `NEWS_SENTIMENT` (premium), `EARNINGS_CALL_TRANSCRIPT`, `TOP_GAINERS_LOSERS`, insider
  transactions, institutional holdings.
- **Other families.** Options, forex, crypto, commodities, economic indicators (GDP, CPI, Treasury yield, payrolls;
  FRED-sourced, FRED's terms apply), and technical indicators (SMA, EMA, RSI, MACD and others).
- **Limits and plans.** Free: "25 API requests per day"; the per-minute limit is **not stated**. Premium (no daily
  limit): 75, 150, 300, 600 or 1,200 requests a minute, from $49.99 to $249.99 a month for the first set of plans. The
  page lists a second, dearer set ($499 to $2,499 a month) and does not say what distinguishes it. Realtime and 15-minute
  delayed US data need a separate data entitlement.
- **Definitions.** Read 2026-12-30: the `EARNINGS` and `EARNINGS_ESTIMATES` pages do not define reported EPS, estimate or
  surprise, do not say GAAP or adjusted, and do not say how the consensus is taken or whether history is split-adjusted.
  A gap between vendors therefore cannot be explained from this documentation.
- **Licensing.** "For commercial use, please contact sales." Redistribution terms are **not stated** on the pages read
  (the Terms of Service were not fetched).

**What this project uses it for**
- **Built 2026-12-28 (`crosscheck`), run once:** a second record for the street-beat forward log. The pre-registration in `eval_log.md`
  ("cross-check against a second source") called for the `EARNINGS` endpoint compared with Yahoo quarter by quarter,
  and the experiment ran single-source and labelled that way because there was no key.
- The question it must now answer: Yahoo has served two versions of the same history (51 names changed signals, with
  figures such as AEE 2026-02-11 reported 0.78 vs 0.92). Which version agrees with a second vendor?
- Shape of the `crosscheck` command (see `eval_log.md`, 2026-12-28 night, for the first result): read-only, no ranking, writes a comparison report and never edits the log
  or the model. Agreement shows consistency, not independence, because two vendors may license the same upstream feed.

**Live role.** The cross-check would run beside the weekly workflow, and its result would become a field in the run
report ("Yahoo version agrees with Alpha Vantage on X of N sampled quarters"). It must never become a gate on its own,
because the faithfulness-style rule applies: only the deterministic verifier gates, and a second source disagreeing is
a flag.

**Cautions (these decide the design)**
- **25 requests a day.** One `EARNINGS` call per name means the 395-name universe would take about 16 days on the free
  tier (395 divided by 25). **Decision (project owner, 2026-12-28): use a sample as a spot check**, not a full
  cross-check. This is the design in the pre-registration: a seeded sample of at most 25 names per run, so it fits one
  day's quota. A spot check can show that the two vendors disagree and by how much; it cannot prove every name is right.
  Report it with the sample size and never as a statement about all 395 names. Keep a few requests a day spare for
  the other uses below.
- **Spot-check design points (to settle before building):** the draw must be seeded and logged so it cannot be
  cherry-picked; it should include names the alternate Yahoo version changed (the 51) as well as unchanged ones, so the
  check can tell the two versions apart; and the result is a flag in the run report, never a gate.
- **First calls made 2026-12-28 (2 of the day's 25 requests; the saved responses are local, not committed).**
  - `EARNINGS` for AEE returned JSON with `annualEarnings` (31 rows: `fiscalDateEnding`, `reportedEPS`) and
    `quarterlyEarnings` (123 rows: `fiscalDateEnding`, `reportedDate`, `reportedEPS`, `estimatedEPS`, `surprise`,
    `surprisePercentage`, `reportTime`). Every value is a string. This verifies the field names the documentation
    page does not state. `reportedDate` and `reportTime` (for example `post-market`) are extra fields Yahoo's pull
    lacks.
  - `EARNINGS_CALENDAR` (all names, `horizon=3month`) returned **no usable calendar**: 87 bytes, a header row and one
    row reading `I,n,f,o,r,m,a`. That looks like the start of the word "Information" cut to 7 columns, so I read it as
    a refusal whose message the CSV format hid. **The cause is not confirmed** (premium-only, a limit, or a call
    shape). It needs one more call with a `symbol` to tell, which has not been made.
  - **One data point on the Yahoo question.** AEE, quarter reported 2026-02-11. Alpha Vantage: reported 0.78, estimate
    0.77, surprise 1.2987%. The Mac pull (the version the forward log was built from): reported 0.78, estimate 0.77,
    surprise 1.44%. The runner's alternate pull (run 52216701319): reported 0.92, estimate 0.69, surprise 32.65%. So
    for this one quarter Alpha Vantage agrees with the Mac version and not the alternate. One name and one quarter is
    not evidence about the 51; it says only that the spot check can discriminate between the versions. The small gap
    in surprise (1.2987 vs 1.44) was put down to rounding (Alpha Vantage "states estimates to two decimals"); that was wrong, its values sometimes carry four decimals (0.3098, 1.9273), see docs/eval_log.md 2026-12-30.
- **Point-in-time unknown.** The pages do not say whether historical values are revised or snapshots. Treat Alpha
  Vantage as a second opinion on today's history, not as a point-in-time record, until that is tested.
- **Share counts.** The pre-registration excludes names with a split after 2017, where two sources may differ in basis.

**Other Alpha Vantage data that could be useful** (what the documentation lists; I have not called any of it, and
free-versus-premium access is **not fully verified**: the docs mark some endpoints premium and I could not confirm the
rest)

| Data | What it offers | Fit with this project's rules | Caveat |
|---|---|---|---|
| `EARNINGS_ESTIMATES` | EPS and revenue estimates with analyst count and **revision history** | Best candidate: a consensus-drift signal (how estimates moved before a release) computed by code | Whether revisions carry dates usable as of a past day is unverified. Without that it is live-only. |
| `EARNINGS_CALENDAR` | Scheduled earnings dates, with an optional symbol filter | Direct second source for expected report dates (the log's `expected_day` moves, 2 names last run) | Would be cheap on the quota (one CSV call for all names), but the all-names call returned no calendar on 2026-12-28; cause unknown |
| Insider transactions, institutional holdings | Counts and sizes of filings-derived trades | Code-only counts; backtest-eligible only through a new pre-registered experiment | History depth and as-of dates unverified |
| `EARNINGS_CALL_TRANSCRIPT` | Call text | A model reading it is LLM-derived, so live-only | Text storage and redistribution terms not read |
| `NEWS_SENTIMENT` (premium) | Vendor-computed news sentiment | Vendor model output, not ours: live-only, a dashboard panel at most | Premium plan; method undisclosed on the pages read |
| `OVERVIEW`, income statement, balance sheet, cash flow | Company fundamentals | Context for dashboard panels | Revised retroactively as far as I know; not point-in-time |
| Economic indicators (CPI, rates, payrolls) | Macro series, FRED-sourced | Context only; FRED's terms apply | Not needed by the street-beat model |

Rules that apply to all of it: nothing here enters the fixed street-beat model (it is fitted once and never refit), any
new signal needs its own pre-registered experiment before it counts as evidence, and anything a model writes or scores
stays live-only. The two worth a first look are `EARNINGS_CALENDAR` (cheap, and directly useful for the log) and
`EARNINGS_ESTIMATES` (the only one that could become a new tested signal).

---

## 3. Tavily

**What it is.** A web search and extraction API built for LLM agents: "the web layer for AI agents: real-time search,
page extraction, site crawling and mapping, and cited research, returned as clean, LLM-ready content". Base URL
`https://api.tavily.com`, POST requests, bearer-token auth.

**Main features**
- **Search** (`/search`). Options include `topic` (`general`, `news` or `finance`), `time_range` and explicit start and
  end dates, `max_results` (0 to 20), `search_depth` (`basic`, `fast`, `ultra-fast`, `advanced`), `include_domains` (up to
  300) and `exclude_domains` (up to 150), `include_published_date`, `include_answer` (an LLM-written answer) and
  `include_raw_content`. Each result has `title`, `url`, `content` (a snippet), `score`, and `published_date` when
  requested (the docs call the date "in beta"; it can be null).
- **Extract** (`/extract`). Full page content for 1 to 20 URLs; failures are reported in a separate `failed_results` list.
- **Crawl** and **Map** (`/crawl`, `/map`). Walk a site, or list its URLs, with depth, breadth and path-regex controls.
- **Research** (`/research`). A multi-step task that "searches, analyzes sources, and generates a cited report". Its
  parameters were not read.
- **Credits.** Search: 1 credit (basic) or 2 (advanced). Extract: 1 credit per 5 successful URLs (basic). Map: 1 per 10
  pages. Failed extractions are not charged.
- **Free tier and plans.** 1,000 free credits a month, no card, resetting on the first of the month; when they run out,
  "requests will stop until your credits reset or you upgrade". Paid: Project 4,000 credits for $30, Bootstrap 15,000 for
  $100, Startup 38,000 for $220, Growth 100,000 for $500, pay as you go $0.008 per credit.
- **Rate limits.** 100 requests a minute on the free plan, 1,000 on most paid plans, 1,500 on Growth; `/crawl` and `/map`
  are capped at 100 and `/research` at 20 on every plan.
- **Storage and reuse terms.** The Platform Terms of Service (last updated May 4, 2026) were read on 2026-12-29 (by a
  subagent; verify the wording at tavily.com/terms). They **do not say** whether a customer may store results or show
  them publicly: there is no storage rule, no deletion duty, no attribution rule and no restriction on feeding results to
  an LLM. Clause 1.7 says "Services" does not include "Output", so the clause limiting use of the Services to internal
  business purposes may not reach results; clause 6.6 limits using AI Functionality output in a way that breaks the
  agreement "and/or any third-party agreement or policies", and the Terms do not say whether plain search results are AI
  Functionality output. The Acceptable Use Policy (incorporated by clause 3.8) was **not read**. The project owner
  decided on 2026-12-29 to proceed on the reading that this is allowed; that is a decision, not a finding, and this is
  not legal advice. The design stays conservative on purpose: a short snippet, a short quote and a link per claim, no
  raw page text, no Tavily-written `answer`. Tavily serves cached copies of pages (`max_age_hours` controls how old), so
  a result may not be live.

**What this project would use it for**
- **Built 2026-12-29:** `python -m equity_agents spotlightnews`, which looks up news for the names on the dashboard's
  spotlight page and writes `data/spotlight/news.json` (SPEC section 8). One `topic=news`, basic-depth search per name
  with `include_answer` and `include_raw_content` off. Sources are an **allowlist** chosen by the project owner on
  2026-12-29: finance.yahoo.com, reuters.com, finviz.com (`/news/` only), prnewswire.com, businesswire.com and morningstar.com
  (`/news/` only), plus
  investor-relations sites recognised by host (`ir.`, `investor.`, `investors.`, `investorrelations.`). Two searches per
  name: one restricted by `include_domains` to the whole-domain entries, one open search whose only keepers are
  investor-relations hosts (Tavily cannot take a wildcard domain). Code enforces the allowlist on everything returned.
  An earlier version used an `exclude_domains` blocklist and was replaced. It is **live-only**: what a search returned that day, never point-in-time and never evidence for
  the model. The run graph's `alt-data` node is still a stub; this command is separate from it.
- Contribution: dashboard evidence panels (headlines with their sources), shown beside a name's brief and prediction.
- **Not** an input to the P(beat) model, and not backtest evidence: news text comes with no history that can be
  reconstructed as of a past date, and any LLM reading of it is live-only by the project's rules.

**Rules this project would hold itself to** (from `SPEC.md`; the code does not exist yet)
- Store the URL, headline, timestamp and a short snippet only, never full article text, and no redistribution of
  articles.
- Restrict to an approved domain list (`include_domains`).
- Do not use `include_answer`: the principle is that code does everything it can and the model only describes what
  code retrieved, so a vendor-written answer would put an unverified claim between the source and the reader.
- Cap credits per run, in the same way Databento pulls are capped, and log the credit count.

**Live role.** Scheduled or on-demand lookups of recent headlines for the names in the dashboard, with a per-run credit
cap. At 1 credit per basic search, the free 1,000 credits cover about 1,000 name lookups a month, or roughly 2 a day
for the full 395-name universe; the news panel would have to cover a short watch list, or a paid plan.

**Cautions.** Storage terms must be read before any result is stored in the repo (the repo is public). Published
dates are in beta and can be null, so a headline with no date should be shown as undated and never used as evidence of
when something happened.

---

## Which one decides what

- **Which Yahoo version is right?** Alpha Vantage (needs the first call checked, and a sampling or paid-plan decision).
- **Does intraday data explain reaction size?** Answered by Databento: no, in this sample. Closed.
- **What is in the news about a name?** Tavily, as a dashboard panel only.

## Open questions this document does not settle

1. Whether Alpha Vantage's history is revised over time (field names are now verified; revision needs repeated calls
   on different days to see).
2. Alpha Vantage's storage and redistribution terms (not read). Tavily's Terms were read and are silent on both; its Acceptable Use Policy was not read (see the Tavily section).
3. Databento per-GB rates (not on the pages read) and which plan's licence would cover any public redistribution.
4. Sample size and draw rule for the Alpha Vantage spot check (at most 25 names per run; decided as a spot check, so
   the paid plan is not needed unless the check shows the vendors disagree).
5. Which Alpha Vantage endpoints beyond `EARNINGS` are free for the key held. `EARNINGS_CALENDAR` without a symbol
   did not work on 2026-12-28 and the reason is unknown (one call with a symbol will say).
