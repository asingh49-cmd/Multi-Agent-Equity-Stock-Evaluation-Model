# Evaluation log

Development-time checks of the filings agent. These are engineering notes, not results: they are small samples, were
used to tune the prompt and text cleaning, and say nothing about how the project's predictions perform. No number here
belongs in the README, on a CV or in a letter as a performance claim.

## 2026-12-22: filings agent on two earnings releases

**Setup.** Filings subgraph (route, brief, verify, repair once, verify, finalize). Models via the Gemini API on a paid
tier 1 key. Cost figures come from each response's reported token usage multiplied by `pricing.py`, whose rates were
read from Google's pricing page by a subagent and have **not** been checked against the billing dashboard.

**Fixtures.**
- Progress Software (PRGS) 8-K Exhibit 99.1, 2026-12-17, preliminary Q4 and FY2026 results (about 22,000 characters).
  Ten gold facts written by hand after reading the document: revenue against guidance (quarter and year), reasons for
  the shortfall, the $13M stock-compensation charge, non-GAAP above prior guidance, GAAP EPS, non-GAAP EPS, ARR and
  retention, unaudited status, and Domo. "Recall" means a verified claim whose claim and quote contain the fact's key
  figures or words.
- Netflix (NFLX) 8-K Exhibit 99.1, 2026-10-20, Q3 2026 results (about 34,000 characters). No gold set. Claims and
  guidance items were read by hand against the text.

**Findings that changed the code.**
- Table cells on separate lines hid the EPS rows from both models. Joining each table row onto one line with cells
  separated by " | " lifted the mid tier from 7 to 9 of 10 gold facts on one run.
- The number check treated the "4" in "Q4" as a figure and rejected a correct claim. Digits attached to letters are now
  labels, not figures.
- A stalled request hung one run for 37 minutes. The client now has a 120-second timeout and a clear outage error.
- The store kept the wrong "latest" version when a value returned to an earlier state. Fixed.
- A single guidance label per filing was too coarse. Netflix says it delivered its forecast and expects to deliver on
  full-year guidance, yet it cut ad revenue and free cash flow and set new Q4 guidance. Guidance is now a list of
  per-metric items, each needing its own verbatim quote, and code derives the overall label (including "mixed").

**Tier comparison on PRGS (single runs unless stated).**

| Prompt version | `gemini-3.5-flash-lite` | `gemini-3.8-flash` |
|---|---|---|
| v1, cells on separate lines | 7/10, $0.0064 | 7/10, $0.0126 |
| v2, table rows joined | 7/10, $0.0041 | 9/10, $0.0305 |
| v3, stricter inference rule | 3/10, $0.0031 (4 claims) | 8/10, $0.0348 |
| v4, plus operating metrics and number status: three runs | not run | 10/10, 8/10, 10/10; $0.016 to $0.037 |

Reading: the cheap tier is fragile for extraction (a prompt tightening collapsed it) and is kept for routing and triage
only. The mid tier is the brief agent's tier. The three v4 runs differ by two facts at temperature 0 (the run that
scored 8/10 missed both EPS facts), so recall on one run is not a stable figure.

**Netflix, read by hand.** First run: 7 claims, none rejected, all matched the text on my reading. Latest run: 8 claims
and 5 guidance items (Q4 revenue and operating margin introduced; full-year revenue, advertising revenue and free cash
flow lowered), overall label "mixed". The guidance items were checked against the text. The other 8 claims of the latest
run were not individually re-read.

**What the verifier does and does not guarantee.** It guarantees that every sourced claim has a quote that appears
verbatim in the stored filing text and that every number in the claim appears in the quote. It does not guarantee that
the paraphrase is faithful. One Progress claim blurred a retirement announced on 2026-11-30 into a retirement on that
date, and the quote supported the wrong reading. The dashboard must therefore show each quote beside its claim, and a
prompt rule now asks the model to keep announced and effective dates apart.

**Open issues.**
- Run-to-run variance in recall. Options: take the union of two runs, add a code check that flags table rows with
  per-share figures that no claim covers, or both.
- A faithfulness check: a router-tier call asking whether each quote entails its claim, as a flag and not a gate.
- Two fixtures are too few to choose between prompts. Add 10-Q risk-factor diffs and a foreign-issuer 6-K before
  treating any recall figure as stable.
- Prices need checking against the billing dashboard, and `gemini-3.8-flash` doubles on 2027-01-01.

## 2026-12-22 (later): merged runs, and a foreign-issuer fixture

**Change tested.** The brief now runs twice independently and merges by overlapping quote (`merge.py`). A claim carries
`seen_in`, the number of runs that produced it. Guidance items whose directions conflict between runs are set aside as
unsupported and never resolved by guessing.

**Progress (PRGS), mid tier, three repeats of the two-run merge.** Gold recall 10/10, 10/10, 10/10 (the single-run
version scored 10, 8, 10). Cost per repeat $0.039 to $0.045. About a third of sourced claims appeared in only one of the
two runs (3 of 8 or 9 in each repeat), which is the variance the merge is covering. Three repeats is a small sample, so
this shows the merge helps, not that recall is now reliably 10/10.

**Spotify (SPOT) 6-K Exhibit 99.1, 2026-10-22 (accepted 10:03 UTC, before the US open), Q3 2026 results.** 37,852
characters. No gold set. All 14 claims and 5 guidance items were read against the text by hand.
- 14 claims (12 sourced, 2 inference), 4 first-pass rejections all repaired, none rejected at the end. Cost $0.0558.
- Stability was lower than on Progress: only 4 of 12 sourced claims appeared in both runs, 8 in one run only. A longer,
  table-heavy release gives the model more ways to extract, and a third run might add more.
- Guidance: five per-metric items for Q4 (monthly active users 818 million, premium subscribers 316 million, revenue
  EUR 5.2 billion, gross margin 33.8%, operating income EUR 820 million), each with a verified table-row quote, overall
  label `introduced`.
- No claim was unsupported on my read. Weaknesses: three table-row claims duplicate a combined claim, and two
  inferences say nearly the same thing (the dedupe only catches identical inference text); one claim says the
  "financial statements are unaudited" on the strength of a heading that labels only the statement of operations; and a
  table-row claim relies on the model reading the column order (actual versus guidance) correctly, which the verifier
  cannot check.

**Filing-agent facts that affect the dataset step.**
- Spotify files two 6-Ks on results day: the press release with Exhibit 99.1 early (10:03 UTC, before the open) and the
  XBRL financial statements about ten hours later. The return window must start from the earlier one. SK hynix files
  several 6-Ks on results day with no separate exhibit, so the release is the earliest of them.
- Exhibit file names differ by filing agent (`ef20084028_ex99-1.htm`, `d135553dex991.htm`, `exhibit991-q42026...`); the
  finder now handles these and prefers 99.1 over 99.2 and 99.3.

**Open issues (updated).**
- Near-duplicate claims and inferences after the merge: dedupe by shared numbers as well as by quote.
- Faithfulness of table-row claims, especially column order: add the flag, ideally with a judge from a different model
  family than the writer.
- A third run for long, table-heavy documents, or a per-document run count chosen from length.
- A 10-Q risk-factor diff fixture and an SK hynix 6-K are still not done.


## 2026-12-22 (later still): tracing check

One traced run of the Progress 8-K (two merged runs plus a repair round) was sent to a local Phoenix server and read back.
Phoenix held 10 spans, 9 with a parent: the run span, six node spans (`verify` twice, for before and after the repair),
and three LLM calls. The run span carried the outcome attributes (13 verified claims, 3 first-pass rejections all
repaired, 5 of 11 sourced claims in both runs and 6 in one run only), a run cost of $0.0484 over 3 calls, and each LLM
span carried its own cost, token counts and prompt. This confirms the plumbing works. It is one run, not a measurement of
agent quality.


## 2026-12-22 (latest): faithfulness flag

**What it is.** A judge model checks each verified, sourced claim against its quote plus about 700 characters of
surrounding filing text, and marks `partial` or `unsupported` claims `needs_review` without removing them. Models:
`MODEL_JUDGE` (simple, one brief) and `MODEL_JUDGE_BULK` (high volume).

**Labeled check (small and self-made; not a benchmark).** 23 claims that all pass the code verifier: 16 I judged faithful
(11 from the Spotify run, 5 written from the Progress text) and 7 flawed. Two flaws are real ones found by hand (an
announced date stated as the retirement date, and an "unaudited" heading generalized to every statement). Five were built
to pass the verifier: a dropped "approximately" and "expected", a negation flip, actual and guidance swapped in a table
row in each filing, and an invented cause. The labels are my own reading. Two repeats per model.

| Judge | Flawed caught (of 7) | False alarms (of 16) | Cost per pass of 23 claims | Tokens in / out |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` | 5, 5 | 0, 0 | $0.006 | 13.0k / 0.8k |
| `gemini-helium` | 7, 7 | 0, 0 | about $0.054 | 13.6k / 4.8k |
| `gemini-3.5-flash` | 7, 7 | 0, 0 | not priced (see below) | 13.0k / 4.1k |

The cheap tier missed exactly the two subtle flaws (announced versus effective date, heading overreach). The other two
caught everything with specific reasons.

**Pricing gap.** `gemini-3.5-flash` is on the API's model list but not on Google's pricing page, so its price is unknown.
It is priced in `pricing.py` at the highest known rate (`gemini-4-carbon`) as an explicit placeholder, listed in
`ASSUMED_PRICE_MODELS`, so the budget cap can only overstate spend and traces mark the cost as an upper bound. A judge
model with no entry at all skips the flag and records why, and no longer crashes the node (found while wiring it in).

**End to end on Progress** (two merged runs, repair round, judge `gemini-3.5-flash`): 10 claims, 8 sourced and judged,
6 supported and 2 partial. Both partials say a result "fell below guidance" where the filing says it is "expected to be"
below guidance. These are fair, mild catches on a preliminary release. The labeled set had no such case, so it
understates how often the flag will fire on preliminary filings.

**Open.** The labeled set is small, and 2 of its 16 "faithful" claims carried their qualifiers in the claim itself, which
made them easy. Judge and writer are both Gemini, so shared blind spots are possible. Replace the placeholder price once
known. Consider whether "fell below guidance" on a preliminary release should be a `needs_review` flag at all, or just a
note.


## 2026-12-22 (latest): SK hynix 6-K, and the table coverage step

**SK hynix (SKHY) results 6-K**, accession 0001193125-26-434994, accepted 2026-10-28 10:01 UTC, 3,436 characters, no
exhibit: the results are in the body, as a table (units: millions of Won).
- Four other 6-Ks the same day are event disclosures (a treasury-share purchase of about Won 20 trillion, the shareholder
  return policy, a dividend of Won 20,000 per share, and later a Solidigm item). None is the earnings release. The release
  is the earliest 6-K of the day, as the spec says.
- The filing says the results were provided to investors and the press at 9:00 a.m. Seoul time, which is 00:00 UTC, about
  ten hours before the SEC acceptance time. For issuers that publish at home first, the true public time precedes the
  SEC stamp. See SPEC section 3.

**Findings.**
- The first run produced no revenue claim at all. Cause: raw line breaks inside one table cell split the revenue row across
  two lines. The cleaner now collapses whitespace inside each cell. (Found by looking at the text, not by a test.)
- After that fix, two runs still agreed on only 1 of 4 sourced claims and a different headline row went missing. Row
  selection on dense tables is erratic, which matches Progress (EPS rows missed once) and the earlier SK hynix run.

**Table coverage step (code finds the gaps, one cheap call fills them).** After verification, code lists table rows whose
label is a headline metric (revenue, profit, EPS, cash flow, subscribers and similar) with at least two numeric cells that
no verified claim's quote overlaps. If any exist, one targeted call asks for claims on just those rows, quoting each row
exactly; the verifier and the judge then apply as usual. It runs once, only on documents under 80,000 characters, and
asks for at most 12 rows.

Result: SK hynix, three runs, all four headline figures present in the verified claims in 3 of 3 runs, with the step
adding exactly the one missing pre-tax profit row each time. Progress kept all four EPS figures (GAAP and non-GAAP, quarter
and year). It asked for 6 rows on Progress, one of which (a tax provision) is not a headline metric because the pattern
matched the bare word "income"; the pattern is tightened. Cost per SK hynix brief about $0.11 to $0.13 as an upper bound
(the judge's price is a placeholder), 0 final rejections, judge verdicts 5 to 7 supported with 0 or 1 partial.

**Caveat.** Three runs on one small filing, and the label list was written after seeing the misses, so it is fitted to
these documents. Whether it holds on other issuers' tables is untested.


## 2026-12-22 (latest): risk-factor diff, Netflix FY2025 10-K against FY2024 10-K

**Finding that changed the plan.** Netflix's 10-Q does not contain its risk factors. Part II Item 1A says only that "there
have been no material changes from the risk factors previously disclosed" in the 10-K. So the diff is built between
consecutive 10-Ks, and a 10-Q gets a code-only status (`no_material_changes`, `short`, `full` or `not_found`) as a feature.

**Method.** Code extracts Item 1A from each 10-K (heading at the start of a line, ending at the next Item 1B, 1C or 2, so
the table of contents and "see Item 1A" cross-references do not match), rebuilds paragraphs across page breaks, and
classifies each as unchanged, modified (similar to an old paragraph at 0.60 to 0.97), added or removed. The model is shown
only the changes (at most 30) and describes them; each claim must quote the new filing (added, modified) or the old filing
(removed), and a modified claim also needs a verbatim old quote. A model never decides what changed.

**Result.** Risk sections found in both filings (75,060 and 70,160 characters). 123 new paragraphs against 119 old: 5 added,
12 modified, 1 removed, 106 unchanged. The five additions are one new block, "Risk Factors Related to the WBD
Transaction" (Netflix's pending acquisition of Warner Bros. Discovery's streaming and studios businesses). The model
returned 5 claims, none rejected, $0.026: the WBD financing (a $42.2 billion bridge facility and a $5 billion revolving
facility) and closing conditions including a $5.8 billion termination fee, the guild contract expiry dates, the EU network
usage fee statement, and the removal of the classified-board bullet. I read each claim against its quote and found none
unsupported.

**Bugs found on the way.**
- Page breaks split paragraphs and left the page number and "Table of Contents" between the pieces, which produced a
  first diff of 10 added, 23 modified, 8 removed (fragments counted as changes). Rebuilding paragraphs gave 5, 12, 1.

**What is not covered.**
- The model described 5 of 18 changes. The brief lists every change no claim quotes from (`undescribed`), so nothing is
  hidden. This was addressed on 2026-12-23 (see the last section).
- Diff claims were not run through the faithfulness judge. Also addressed on 2026-12-23.
- One filing pair, one company. Extraction depends on heading layout and has not been tried on other issuers' 10-Ks.

## 2026-12-23: describing more of the changes, the diff judge, and two accounting bugs

**Problem.** The first diff run described 5 of Netflix's 18 changed paragraphs and listed the other 13 as undescribed.

**What changed.**
- The changes are sent in batches of 6 (numbered across batches) instead of one call. For a modified paragraph, code now
  adds the exact words removed and added (`word_delta`), so the model describes a visible delta instead of comparing two
  long paragraphs by eye.
- The model must account for every change shown: put its number in a claim, or list it under `skipped` with a reason
  (`wording_only`, `minor_detail`, `covered_by_another_claim`). Skips are the model's own judgment, are not checked by
  code, and are shown in the brief with their reason. Whether a change is described is decided by code (a verified quote
  that overlaps the paragraph), not by the model's numbers.
- Thinking level `low` for the diff call. A batch whose reply does not parse is retried once as two halves.
- Diff claims now go through the faithfulness judge. A modified claim carries both quotes and both contexts.

**Result (Netflix FY2025 vs FY2024 10-K, three runs of the final setup).** 17, 17 and 16 of 18 changes described, 0
truncated replies, 17, 16 and 16 claims judged `supported` and none flagged, $0.055 to $0.062 per run, judge included. The
two to three left over each run were claims the verifier rejected because a quote was not verbatim (1, 1 and 2 per run),
so those changes stay listed as undescribed. There is no repair pass for diff claims yet.

**What the first attempts showed.** The first batched run, with the model's default thinking, lost a whole batch: the reply
was cut off at 12,000 output tokens after about 2,000 visible characters, because thinking tokens count toward the limit
(11 described, $0.10). Setting `thinking_level=low` and adding the split-and-retry fixed it in the three runs above.
Grouping several paragraphs into one claim also let claims state things their single quote did not show.

**A correction to my own check.** I first concluded that a grouped claim's phrase "divert management attention" was not
in the filing, after searching for "divert". That was wrong: the filing says "diversion of management's attention", in the
WBD integration paragraph. The claim was true to the filing but not to its own quote, which is the gap the judge is for.
The prompt now asks for one claim per change, with every statement supported by that claim's own quote.

**The judge on diff claims.** Planted-flaw check: 4 real claims left alone and 4 altered (an invented cause, an invented
consequence, and two reversed directions). `gemini-3.5-flash` flagged 4 of 4 (2 `partial`, 2 `unsupported`) and raised 0
false alarms. These are easy flaws I wrote myself, on one filing: a sanity check, not a recall measurement.

**Two accounting bugs found on the way.**
- A reply that failed to parse was billed by Google but recorded as $0.0000 by the budget guard, so the cap could not see
  it. The error now carries the usage and the budget wrapper records it.
- `finish_reason` is read, so a reply cut off at the token limit says so instead of reporting a bare JSON error.

**Model id and price.** `gemini-3.5-flash` is priced at the $1.50 in / $9.00 out the user gave on 2026-12-23. That is not
on Google's pricing page, and the user said the model is deprecated and requests may be routed to `gemini-3.6-flash` or
`gemini-3.7-flash`, whose prices are not on file. Each call now records the model the API says answered
(`llm.served_model`, and `llm.served_model_differs` when it is a different model). The runs above were made before this
was recorded, so they say nothing about routing. The first run that did record it (a judged Progress brief through the
CLI, 5 calls) reported `gemini-3.5-flash -> gemini-3.6-flash` for some of the judge's calls: the routing is real. The
cost for those calls uses the 3.5 rate on file, so it is an estimate, and the price stays flagged `price_unverified`
until it is checked against the billing dashboard. (`gemini-3.8-flash`, the agents' model, was answered as itself.)

**Not covered.** One filing pair, one company. The skip reasons are unchecked model judgments. Whether the claim says
what changed correctly for a *modified* paragraph rests on the judge and on my reading of 3 runs.

## 2026-12-23: command line, pinned fixtures and the evals folder

**What was added.** `python -m equity_agents {check,brief,diff}` with `--judge`, `--cap` and cost reporting, and an
`evals/` folder holding four drivers, the hand-labeled gold files and the cleaned text of six filings pinned with hashes.
The ad hoc scratch scripts the earlier results came from are replaced by these; they read only the pinned text.

**Check that the drivers reproduce the earlier numbers** (one repeat each, so a smoke test, not a new measurement):
Progress brief 10 of 10 gold facts; SK hynix and Progress headline figures 4 of 4 and 4 of 4; judge 7 of 7 flawed filing
claims and 4 of 4 flawed diff claims caught, 0 false alarms of 20 faithful; Netflix diff 16 of 18 changes described, 2
claims rejected, none flagged. About $0.31 in total.

**Routing, seen live.** Both the judged Progress brief and the judged Netflix diff through the CLI, and the judge eval,
reported `gemini-3.5-flash -> gemini-3.6-flash`: requests for the deprecated id are being served by a newer model whose
price is not on file. `gemini-3.8-flash` (the agents' model) was answered as itself. Judge cost is therefore an estimate
at the 3.5 rate.

**Not covered.** The CLI is tested offline with a fake EDGAR and fake model client, and live on Progress (a judged brief)
and Netflix (a judged diff). A foreign filer has no "latest results" marker, so `brief` needs `--accession` for them; that
path was not run live through the CLI. The GUI idea is not built: the dashboard (SPEC section 8) is the intended place.

## 2026-12-23: the LangGraph run graph, and what running it live exposed

**What was added.** `python -m equity_agents run --tickers A,B` runs one LangGraph `StateGraph`: plan, a parallel fan-out
per ticker (`Send`) to the filings agent and the alt-data agent, join, a conditional edge that stops on budget, feature
store, score, reconcile, emit. The filings agent is real (latest results 8-K brief plus the risk-factor diff between the
two latest 10-Ks). The plan node (code only), the alt-data agent, the score and the reconcile step are stubs, and every
report lists them; the score returns no scores and no ranking. Features carry the filing's public time, fetch time and
whether a model helped produce them (model-derived features are not backtest-eligible), and a point-in-time guard rejects
any feature not public, or not yet fetched, at the cutoff.

**Bugs the offline tests found while building it.**
- A live run's `as_of` defaulted to the moment the run started, but filings are fetched during the run, so the guard
  rejected every feature as "fetched after as_of". A live run now takes the cutoff when features are built; an explicit
  `as_of` (a backtest) stays strict. The report records both.
- The budget guard's check and record were not atomic, so parallel branches could each pass the check and together pass
  the cap. The guard now has a lock and `BudgetedClient` reserves each call's worst case until the call settles.

**What the first live run (PRGS, NFLX, SPOT, COST; $0.39, 21 calls, 2 min 52 s) exposed.**
- Netflix showed 11 claims rejected. Ten were claims like "revenue was $11,510 million in Q3'25": the number check read the
  `25` in `Q3'25` as a figure, and it is not in the quoted table row because the period labels sit in the header row.
  `Q4` and `FY27` were already treated as labels; `Q3'25` is the same kind of label, so a two-digit year after an
  apostrophe is now ignored too. **This loosens the hard gate:** which period a table column belongs to is no longer
  checked by code for that form, and rests on the judge. The eleventh rejection was correct and is kept: a claim naming
  "September 30, 2026" when only the data row was quoted. Full dates stay checked.
- With the rule changed, Netflix's brief re-ran with 13 verified, 0 rejected, and the judge flagged 2 claims. Both flags
  were real: "the quarterly financial statements are unaudited" generalized one statement's heading, and a claim attributed
  "0.2% below the mid-point of the prior range" to ad revenue when the filing says it about total revenue. Neither is
  visible to the code verifier. This is the clearest live case so far for keeping the judge.
- A second live run (PRGS, NFLX, $0.41) showed Progress with 5 claims rejected. The saved report shows the coverage
  step requested 5 table rows and added 5 claims, and the 5 rejected claims quote exactly those 5 rows: every claim the
  coverage step added was thrown away. Its prompt told the model to say which period each figure was, and the model wrote
  the date from the table header ("for FY 2026", "ending November 30, 2026"), which is not in the quoted row. Coverage
  runs once and its claims get no repair, so the step meant to rescue headline rows was discarding them. The coverage
  prompt and the brief prompt now say to write "for the fiscal year" or "for the quarter" unless the date is in the quote.
  (An earlier CLI run of the same filing had 0 rejected, so the model does not always write the date: the failure is
  intermittent, which is why one clean run did not show it.)
- A Netflix brief call was cut off at 8,192 output tokens (thinking tokens count toward the limit), the same failure the
  diff call had. The brief, repair, coverage and judge calls now allow 16,384.
- Progress's 10-K diff had 41 changes and only 30 were ever offered to the model. The cap is now 60 (ten batches); a diff
  with more lists the rest as undescribed.

**After those fixes**, 3 repeats each. `evals/run_brief.py`: 10 of 10 gold facts in all three, 0 rejected claims in all
three, $0.16 for the three. `evals/run_headline.py`: all 4 headline figures present in 3 of 3 SK hynix runs and 3 of 3
Progress runs (the coverage step requested 4 or 5 rows for Progress and 1 for SK hynix, and none of its claims was
rejected this time), $0.28. The prompt change was checked against recall before it was kept. Six runs of one prompt is
still a small sample, and the row labels the coverage step looks for were fitted on these same filings.

**Not covered.** Two tickers live. The foreign-filer path through `run` is a skip, not a run. The fan-out has been
exercised with two or three tickers; its behavior with eleven (EDGAR rate, thread count, cost) has not been measured. The
`gemini-3.5-flash` judge is routed to `gemini-3.6-flash` and its price is unconfirmed, so every judged run's cost is an
estimate.

## 2026-12-23 (later): the earnings-event dataset and its baselines

No model call, no cost: EDGAR and Yahoo Finance only. `python -m equity_agents dataset build` took about 12 seconds for
nine names and produced **349 rows** (since 2017-01-01; 40 quarters per name, 30 for FOXA, which listed in 2019).

**A check against a number recorded earlier.** SPEC.md section 3 records Netflix's Q3 2026 release as SUE +1.74 and a
5-day excess return of about -3%, taken by hand before this code existed. The table gives +1.74 and -2.98%. That is one
row agreeing with one earlier calculation, from the same underlying modules, so it shows the join is wired correctly and
not that the numbers are right. The most extreme 5-day reactions are events I recognise (Netflix April 2022 -43% raw,
Meta October 2022 -30%, Nvidia May 2017 +33%, Nvidia November 2018 -28%), which is a plausibility check on the price and
window code, nothing more.

**Defects the real data exposed, all fixed before the numbers below.**
- Progress's 2026-12-17 preliminary 8-K was attached to the previous quarter (FY2026 Q3), marking it as having two
  releases, because the quarter it belongs to has no filed EPS yet. Releases after a projected next quarter-end are now
  unmatched instead.
- Yahoo lists spin-off adjustments as "splits" (Comcast's Versant spin-off, 16/15 on 2026-01-05; three Verizon ratios
  between 1.005 and 1.066, all before 2011). A spin-off does not change the share count. Applying Comcast's would have
  changed the SUE of four rows (2025Q4 to 2026Q3, checked by recomputing with and without it) and flipped one label,
  `down` to `flat`. Only simple ratios (2, 3/2, 10, 1/10 and so on) now count; the rest are listed in the manifest
  under each name.
- The "unmatched release" counts included releases before 2017 (23 for AMD, 18 for NVDA, none in range). They now count
  only releases inside the window, and the per-name diagnostics list the dates.

**What the table cannot do, by construction.**
- 24 rows have no excess return: XLC, the sector ETF for NFLX, META, CMCSA, FOXA and VZ, began trading in June 2018, so
  those names have a return target only from mid-2018 (SUE is unaffected). I did not substitute another ETF, because the
  mapping is fixed in SPEC.md section 3.
- Comcast's Q2 2018 earnings 8-K was filed under Item 9.01 only, with no Item 2.02, so the selector does not see it and
  that quarter has no row. The diagnostics list it; I did not guess a release.
- 13 quarters have two Item 2.02 releases and are excluded from scoring. I have not read each second filing. One
  (Progress, 2026-07-22) also carries Item 1.01, so it is not a plain results release, and Progress's 2022 second filing
  is dated three weeks after the first. The rule is conservative and was fixed beforehand, so it very likely drops some
  ordinary quarters along with real pre-announcements.
- SUE is heavy-tailed on GAAP EPS (Comcast's Q4 2017 reads 68.3, the tax-reform one-off), so only the class is used.
- Release time is the SEC acceptance time; one release (Progress, 2017-01-18) was inside the session and is flagged.
- SKHY and SPOT are not built. 6-K filings carry no results marker, and SPEC.md section 3 requires a sourced quarterly
  history for SUE.

**The bar a model has to beat** (`dataset report`; walk-forward by release quarter, at least 40 training rows, fixed in
advance; 95% Wilson intervals, which assume independent rows and so are narrower than the truth because the names share
market weeks and the AI trade):

| Target | Baseline | Result | n |
|---|---|---|---|
| SUE class (test labels: up 131, flat 103, down 45) | always the training window's most common class | 45.2% (39.4 to 51.0) | 279 |
| | same class as last quarter | 59.7% (53.9 to 65.3) | 278 |
| 5-day excess return | share of reactions above zero | 48.7% (42.8 to 54.6) | 269 |
| | predict zero: mean absolute excess return | 6.10% (5.50 to 6.71) | 269 |
| | sign of last quarter's reaction | 52.2% (46.3 to 58.1) | 268 |

Reading these. Last quarter's SUE class beats the majority class by about 14 points. Persistence of earnings surprises
is a well-known property, so any feature must beat 60%, not 45%. The sign of the last reaction is
indistinguishable from a coin flip on 268 rows. These are baselines, not model results: nothing here is a claim that any
feature predicts anything.

**Not covered.** No feature has been scored against these baselines. The table has not been checked row by row against
company releases (only Netflix Q3 2026 and the extremes above). The matching rules were tuned by reading the live output
(the projected quarter-end and the spin-off filter), so the table is not a blind test of them. `MIN_TRAIN_ROWS = 40` is a
choice, not a derived value.


## 2026-12-23 (later still): the judge is now `gemini-3.6-flash` by name

The user chose `gemini-3.6-flash` as the judge. Until now both judge settings said `gemini-3.5-flash` and the API served
every call with `gemini-3.6-flash`, so the model did not change, only the id asked for: it no longer depends on a
deprecated id being routed. `check --live` accepts the id; the app resolves both judge settings to it.

`evals/run_judge.py` on the new id: 7 of 7 flawed filing claims caught with 0 false alarms of 16, and 4 of 4 flawed diff
claims caught with 0 of 4, $0.078, no routing note (the API answered as itself). Same limits as before: the labels are
the author's, the sets are small, and the planted flaws are easy.

**Price is an assumption.** No rate for `gemini-3.6-flash` has been seen anywhere. `pricing.py` carries the $1.50 in /
$9.00 out the user gave for 3.5 and marks 3.6 unverified, so judged costs print as estimates. Without any price the judge
is skipped by design, which is why an entry was needed at all. Read the real rate from the billing dashboard and correct
`PRICES` and `UNVERIFIED_PRICE_MODELS`.

## 2026-12-23 (evening): the first model and its backtest

`python -m equity_agents model backtest` costs nothing and calls no model. Setup, all fixed in code before the first run:
four signals (last SUE, mean of the last four SUEs, last 5-day excess return, 20-day stock-minus-ETF drift), a softmax
regression for the SUE class and a ridge regression for the return, both L2 = 1.0, one fit per calendar quarter on rows
whose labels were already known, at least 40 usable training rows and 30 with complete signals. One model, one feature
set, one run: 4 features tried, 0 tuned. The point-in-time guard rejected 0 signals (it must be 0).

**What it found** (258 SUE rows and 258 return rows scored, 31 quarters, 9 names; intervals resample whole quarters):

| | model | baseline | model minus baseline (95% CI) | reading |
|---|---|---|---|---|
| SUE class accuracy | 55.4% | 59.7% same class as last quarter | -4.3 pts (-12.1 to +3.9) | not distinguishable |
| | | 46.1% most common class | +9.3 pts (+2.0 to +17.1) | beats |
| Rank correlation with realised SUE, mean over quarters | +0.325 | +0.358 ranking by last SUE alone | -0.033 (-0.120 to +0.064) | not distinguishable |
| 5-day return, absolute error | 6.38% | 6.15% predict zero | -0.22 pts (-0.40 to -0.06) | worse |
| Sign of the 5-day return | 47.7% | 51.9% sign of last reaction | -4.3 pts (-13.5 to +5.0) | not distinguishable |

**Reading it.** The score does rank companies by how their next SUE comes out (+0.33), and that signal is persistence:
ranking by last quarter's SUE alone does as well (+0.36). The model adds nothing the one-line baseline does not already
have. It also never predicts `down` (1 of 258 predictions), so its accuracy is the weaker reading and the ranking is the
fairer one. The return model is slightly worse than predicting zero, which is what fitting noise looks like. I did not
change the signals, the regularisation or the thresholds after seeing this, because that would be tuning on the result;
any new variant must be declared as a new try and counted.

**One thing I added after seeing the first run, and why.** The first run reported the model's rank correlation (+0.325)
with no comparator, which cannot be read: SUE persistence is well known and would produce a positive number by itself. I
added the paired "ranking by last SUE alone" comparison and re-ran. The model, its settings and the data did not change;
the numbers above are identical to the first run's. The comparator was chosen after the result was in view, so treat that
row as exploratory.

**What this does not show.**
- It is a reconstruction. Prices and filings were fetched on 2026-12-23, after every event, and Yahoo revises history.
  The guard checks only when each signal became public. The forward log is the test that cannot be reconstructed.
- About nine names that share market weeks and the AI trade. The effective sample is smaller than 258.
- GAAP EPS one-offs add noise to every SUE. Four signals is a small model; "no edge here" does not mean no edge exists.
- Nothing here says anything about a dashboard-worthy ranking: the honest summary is that a transparent model built from
  these filings and prices did not beat persistence.

**Defect found by the tests while building this.** A row released after the log time but carrying an earlier-stamped 10-Q
was counted as training data, because only "label known" was checked and not "release happened". It cannot occur on live
data, but the guard now requires both, in `scoring.py` and in `splits.walk_forward`, each with a test.

**Forward log.** Built and tested, and a live dry run (`forward log --dry-run`) scored the nine names from fresh data:
AMD ranked first and PRGS last, with SKHY and SPOT skipped for having no rows. **Nothing has been written to the log
yet.** The log starts when someone decides it should, and its value is the hours-before-the-release timestamps, so it
should be run before each release. It needs about 30 graded releases before any reading means anything; at roughly nine
a quarter that is a year.


## 2026-12-23: pre-registration for the reaction-size experiment (written before any code or result)

**Question.** Is the *size* of the 5-day earnings reaction predictable from public information, better than the obvious
baseline? The direction target found nothing (see the entry above). Size is a different target: the tool ranks names to
research, and "which names will move most" is a coherent thing to prioritise by.

**What I have and have not seen.** I have seen the pooled mean absolute 5-day excess return (about 6.1%) and the largest
single reactions. I have not fitted anything to the magnitude. Nothing below was chosen by looking at a magnitude result.

**Target.** `m` = absolute 5-day excess return of a usable release. The model is fitted to `log(m + 0.01)` and its
prediction mapped back, `max(exp(y) - 0.01, 0)`.

**Model.** One ridge regression, L2 = 1.0, standardised signals, one fit per calendar quarter on rows whose labels were
already known, the same folds, minimum sizes and point-in-time guard as the other two models. No tuning, one run.

**Five signals** (code-only; as of the release's prediction time; the price ones use bars whose 16:00 close had passed):
1. `mean_abs_reaction_all`: mean |excess return| over the company's known past reactions (needs at least 2).
2. `last_abs_reaction`: |its last known excess return|, clipped at 30%.
3. `rv_60d`: standard deviation of daily (stock minus sector-ETF) log returns over the last 60 trading days.
4. `rv_20d`: the same over the last 20.
5. `log_volume_ratio`: log of mean daily volume over the last 20 trading days divided by that over the last 120.
Volume needs the price pull to store it; the current pulls do not, so the dataset is rebuilt (which re-fetches prices,
and Yahoo may have revised history since the last pull: the earlier backtest is re-run on the rebuilt data and any change
reported, not assumed away).

**Baselines, on exactly the rows the model scores.**
- B1 (the one that matters): the company's own mean |reaction| over its known history, i.e. signal 1 used as a forecast.
- B2: the pooled mean |reaction| of the training rows.
- B3: the company's last |reaction|.

**Primary comparison (one).** Mean absolute error of the model against B1, paired by row, 95% interval from resampling
calendar quarters, read with the fixed rule: "beats" only if the whole interval favours the model.
**Secondary (reported, not decisive; multiplicity applies):** the same against B2 and B3; the mean quarterly rank
correlation of predicted with realised size, model against B1; and top-3 capture (in quarters with at least 6 scored
names, how many of the 3 names predicted to move most were among the 3 that did, against the chance level).

**Decision rule fixed now.** If the model does not beat B1 on the primary comparison, it is reported as not beating it,
it is not added to the forward log, and no variant is run to rescue it. A different signal set later is a new, counted try.

**Tries so far in this project, for the record:** 3 models (softmax SUE, ridge return, ridge log-size) and 2 signal sets
(4 and 5 signals). The first two were run on the same data three times with identical results. This one is run once.

**Not in this experiment, on purpose.** Intraday microstructure (Databento), SEC MIDAS activity metrics and options
implied moves are not used. They would test whether richer data helps; this tests whether the target is predictable at
all from free daily data, which decides whether paying for anything is worth it.

## 2026-12-23 (later): the reaction-size result

Run once, exactly as pre-registered (commit `9498648`; code in `cc48a32`, committed before this run). The dataset was
rebuilt first so the price pulls carry volume. **The SUE and return results above are identical to the digit after the
re-pull**, so Yahoo's revisions did not move anything that mattered.

259 rows scored over 30 quarters (304 of 349 rows had all five signals); mean size 6.21%.

| | mean absolute error |
|---|---|
| model (five signals, ridge on log size) | 3.76% |
| B1: the company's own average reaction | 3.84% |
| B2: pooled mean | 3.91% |
| B3: the company's last reaction | 4.76% |

- **Primary (the only decisive comparison): model against the company's own average, +0.07 pts better (95% CI -0.26 to
  +0.39 over 30 quarters): not distinguishable.** By the rule fixed in advance, the model is reported as not beating
  its baseline, it is **not** added to the forward log, and no variant was run to rescue it.
- Secondary (multiplicity applies): against the pooled mean +0.14 pts (-0.09 to +0.41, not distinguishable); against the
  last reaction +0.99 pts (+0.44 to +1.52, better). Rank correlation with realised size: model +0.187 (+0.040 to
  +0.326), company's own average +0.247 (+0.117 to +0.378), difference -0.060 (-0.183 to +0.061). Top-3 capture over 30
  quarters: model 1.33 of 3, company's own average 1.43, chance 1.06.
- Largest weights in the last fold (standardised, on log size): `rv_60d` 0.126, `mean_abs_reaction_all` 0.069,
  `last_abs_reaction` 0.033; `rv_20d` and `log_volume_ratio` about zero.

**Reading it.** Size is partly predictable, in a way direction was not: how big a company's reactions usually are ranks
the next one at +0.25 and picks 1.43 of the top 3 against 1.06 by chance. But that is a simple per-company average, and
five signals (volatility, volume, past reactions) add nothing detectable on top of it. The interval rules out an
improvement larger than about 0.4 pts of error (roughly a tenth of the 3.8% error); smaller ones cannot be seen in
about 260 rows. "Not distinguishable" is not "no effect".

**What this does and does not say about better data.** It used free daily bars only. It does not test intraday
microstructure, the SEC's MIDAS activity counts, or options-implied moves. It does say the cheap daily proxies for
volatility and volume are not enough to improve on a company's own history, which is the bar richer data would have to
clear. That is evidence about this sample, not about those sources.

**Tries to date, for the record:** 3 models (softmax SUE, ridge return, ridge log-size), 2 signal sets (4 and 5
signals), each set run on the same data once or repeated with identical results.

## 2026-12-23 (later still): pre-registration for tree models (written before any tree code or result)

**Question.** Linear models found nothing on three targets. Trees can capture thresholds and interactions a linear model
cannot (for example "SUE persistence only matters when drift is negative"). Is the null a property of the model class?

**What I have and have not seen.** I have seen the three linear results. I have seen no tree result of any kind. The
hyper-parameters below are conventional values chosen for a sample of about 100 to 250 training rows, not derived, and
a different choice could give a different answer. They are not tuned and will not be.

**Models, fixed.**
- `tree`: a single decision tree, `max_depth = 3`, `min_samples_leaf = 20`, `random_state = 0`.
- `forest`: a random forest, 300 trees, `max_depth = 3`, `min_samples_leaf = 10`, `max_features = "sqrt"`,
  `random_state = 0`.
Same inputs, folds, minimum sizes, guard and target transforms as the linear models: SUE class (classifier on the four
signals; the score is `P(up) - P(down)`), 5-day excess return (regressor on the same four) and reaction size (regressor
on log(|excess| + 0.01), on the five size signals). A class absent from a fold's training rows gets probability 0.

**Six comparisons** (two model classes x three targets). Each has one primary comparison, against the best simple
baseline for its target: SUE class against "same class as last quarter" (accuracy), return against "predict zero"
(absolute error), size against the company's own average reaction (absolute error). Paired by row, resampled by calendar
quarter. Secondary: the same model class against the linear model for that target, on the same rows.

**Multiplicity, fixed now.** Six primary looks at the 95% level would produce a false "beats" about one time in four by
chance alone. So this family's verdicts use the **99% interval** (the rule is otherwise unchanged: "beats" only if the
whole interval favours the model). The 95% interval is printed beside it for reference only.

**Decision rule.** A tree-family model that does not beat its baseline at 99% is reported as not beating it, with no
further variants (no depth search, no extra signals to rescue it). If one does beat, it is provisional: one of six looks,
reconstructed data, small sample. It may be added to the forward log only as a clearly labelled extra model next to the
existing one, and no claim is made until forward releases are graded.

**Tries after this: 9 model-target pairs (3 linear, 6 tree), 2 signal sets, each run once.** The tree run is one run.

## 2026-12-23 (later still): the tree-model result

Run once, as pre-registered (`ce3f005`; code committed in `6735fa0` before this run), on the same saved dataset as the
linear models: 258 SUE rows, 258 return rows, 259 size rows, 30 to 31 quarters. Hyper-parameters were not touched.
Every verdict below uses the 99% interval; positive means the model is better.

**The six primary comparisons, each against its pre-named baseline:**

| model | target | model | baseline | model better by (99% CI) | reading |
|---|---|---|---|---|---|
| tree | SUE accuracy | 55.0% | 59.7% same class as last quarter | -4.7 pts (-12.3 to +1.8) | not distinguishable |
| tree | return error | 6.75% | 6.15% predict zero | -0.59 pts (-0.97 to -0.23) | worse |
| tree | size error | 3.64% | 3.84% company's own average | +0.19 pts (-0.18 to +0.63) | not distinguishable |
| forest | SUE accuracy | 58.1% | 59.7% | -1.6 pts (-8.4 to +5.9) | not distinguishable |
| forest | return error | 6.33% | 6.15% | -0.17 pts (-0.37 to +0.02) | not distinguishable (its 95% interval alone says worse) |
| forest | size error | 3.61% | 3.84% | +0.22 pts (-0.14 to +0.63) | not distinguishable |

**None beats its baseline.** By the rule fixed in advance: they are reported as not beating it, no depth search or extra
signals were tried, and none goes into the forward log.

**Against the linear models (secondary, 99%):** the tree is not distinguishable on SUE (-0.4 pts) and size (+0.12 pts)
and worse on return (-0.37 pts, interval -0.73 to -0.01). The forest is not distinguishable on SUE (+2.7 pts) or return
(+0.05 pts), and **better than the linear size model: +0.15 pts of error (99% CI +0.02 to +0.30).**

**How to read that one result.** It is a secondary comparison, one of six against the linear models, so a single
99% hit is a weak signal (the chance that at least one of six clears a 99% bar by luck alone is about 6%). It also beats
only the linear model, which itself was not distinguishable from the company's own average; the forest does not beat
that baseline (+0.22 pts, interval -0.14 to +0.63). It is the one place a non-linear model looks better than a linear
one, so if reaction size is pursued, a forest is the model class to carry forward, as a new pre-registered try and not as
a result. Nothing here has been shown to predict reaction size better than a company's own history.

**Overall, across all three targets and three model classes (nine model-target pairs, each run once):** no model beat
its baseline at the level it was held to. Direction and the 5-day return are unpredictable from these signals. Reaction
size is partly predictable from a company's own history, and nothing tried improves on that detectably. The sample (about
260 rows, nine correlated names) can only rule out improvements larger than roughly half a point of error on size.

**What this does not say.** The hyper-parameters are conventional, not optimal; depth 3 with a minimum leaf of 20 may be
wrong for this data in either direction, and I did not look. A single greedy tree is known to miss interactions that need
an uninformative first split (a unit test found exactly that on XOR), so the tree's result is weaker evidence than the
forest's. All data are reconstructed (fetched after the events). The forward log is still the only test that cannot be.

**Tries to date:** 9 model-target pairs (3 linear, 6 tree), 2 signal sets, each run once or repeated identically.

**Correction to the dates above.** Three entries and some code strings were first labelled 2026-12-24 in error (the work
was done on 2026-12-23) and have been corrected. The commit timestamps are the authoritative record, and they show each
pre-registration committed before the code and the result it governs: reaction size 15:57, then 15:59, then 16:00;
trees 17:24, then 17:28 for the code, then the result. (Commit hashes changed once, when the author metadata was
rewritten; the order did not.)

## 2026-12-23 (night): pre-registration for the intraday-data experiment (written before any minute bar was pulled)

**Question.** Does intraday information add to predicting the *size* of an earnings reaction, beyond what the five daily
size signals already carry? The daily signals and the company's own average were the bar in the two earlier size
experiments; no model detectably beat the company's own average.

**What I have and have not seen.** I have seen Databento's dataset list, date ranges and *cost estimates*. I have not
pulled or looked at a single minute bar.

**Data, and its limits (stated now so they cannot be discovered later).** Databento `ohlcv-1m`, regular session only
(09:30 to 16:00 New York). Consolidated all-venue bars start on 2023-03-28 (about 14 quarters, too few, and $11.84), so I
use the **single-venue** feeds that start 2018-05-01: `XNAS.ITCH` for the Nasdaq-listed names (META under its old ticker
FB before 2022-06-09) and `XNYS.PILLAR` for VZ. A single venue sees only part of the volume, so volume and activity
measures describe that venue, and a price path built from one venue's trades is a noisy stand-in for the consolidated
one. A session's aggregate counts as public only after its 16:00 close, the same rule as the daily bars.
Estimated cost about $6.78 for all nine names; hard cap $10; every request is priced by Databento's own cost endpoint
before it is made, and the pull stops rather than exceed the cap.

**Six intraday signals,** from the last 5, 20 or 60 completed sessions before the release:
1. `rv5m_5d`: square root of the mean daily realised variance from 5-minute log returns, last 5 sessions.
2. `rv5m_20d`: the same over 20 sessions.
3. `range_20d`: mean of (session high - low) / session close over 20 sessions.
4. `gap_vol_20d`: standard deviation of overnight returns (session open over the prior close) over 20 sessions.
5. `active_share_20d`: mean share of the 390 session minutes that had at least one trade on that venue (a thinness proxy).
6. `log_volume_surge`: log of mean venue volume over the last 5 sessions divided by that over the last 60.

**Models: one class, two variants, same fixed parameters as the earlier forest** (300 trees, depth 3, min leaf 10,
`max_features = sqrt`, `random_state = 0`), fitted to log(|excess| + 0.01), same folds and guard.
- **A, "daily":** the five daily size signals.
- **B, "daily + intraday":** those five plus the six above.
Both are scored on exactly the rows where all eleven signals exist.

**Primary comparison (one, 95% interval): B against A,** the mean absolute error of A minus that of B, paired by row,
resampled by calendar quarter, read with the fixed rule ("beats" only if the whole interval favours B). This isolates
what the intraday data adds. **Secondary (reported, not decisive):** B against the company's own average reaction; the
mean quarterly rank correlation and top-3 capture of B against A and against the company's own average.

**Decision rule, fixed now.** If B does not beat A on the primary comparison, the intraday signals are reported as not
adding to the daily ones, nothing is added to the forward log, no variant is run to rescue it, and Databento is not
pursued further for this question. If B beats A it is provisional (one look, reconstructed data, about 280 rows) and
earns only a labelled place beside the existing models, with no claim until forward releases are graded.

**Tries after this: 10 model-target pairs, 3 signal sets** (A is a re-score of an existing forest on a subset of rows,
not a new try; B is the new one).

**Not tested.** Quote- and order-level microstructure (spreads, order imbalance, depth) needs a different, much larger
Databento feed (quotes and trades, not bars); consolidated volume; options-implied moves. This tests the cheapest
intraday data only.

## 2026-12-23 (night): the intraday-data result

Run once, as pre-registered (`79d5ef6`; code committed in `7bdb318` before any bar was pulled).

**The pull.** 81 pieces of `ohlcv-1m`, priced by Databento at **$6.72** of the $10 cap (their pricing endpoint's figure; I
have not checked it against the invoice). About 2,174 sessions per name from 2018-05-01 (Fox: 1,952, listed 2019).
Databento flagged 11 days across the requests as "reduced quality" (2018-05-01, 2018-11-19, 2020-06-12, 2021-01-21,
2021-07-07, 2021-10-26, 2022-09-19, 2023-01-24, 2023-12-04, 2023-12-11, 2024-08-08). I kept them in, because dropping
days after the fact would depart from the pre-registration; at most 0.5% of sessions are affected.

**Rows.** 286 of 349 rows had all eleven signals; 245 were scored over 28 quarters (the forest needs 30 complete training
rows per fold). The point-in-time guard rejected 0 signals.

| | mean absolute error |
|---|---|
| A: forest on the five daily size signals | 3.63% |
| B: the same forest plus the six intraday signals | 3.67% |
| the company's own average reaction | 3.80% |

- **Primary: B better than A by -0.04 pts (95% CI -0.09 to +0.01 over 28 quarters): not distinguishable.** By the rule
  fixed in advance, the intraday signals are reported as not adding to the daily ones, nothing goes into the forward
  log, no variant was run, and Databento is not pursued further for this question.
- Secondary: B against the company's own average +0.13 pts (-0.13 to +0.40), not distinguishable. Rank correlation with
  realised size: A +0.261, B +0.246, company's own average +0.266; B minus A -0.015 (-0.102 to +0.068). Top-3 capture:
  A 1.57, B 1.57, company's own average 1.50, chance 1.04.
- The forest did use the intraday signals (38% of its importance in the last fold, mostly `rv5m_20d` and `rv5m_5d`),
  which is a statement about the fit, not about out-of-sample value.

**Reading it.** This interval is narrow: adding the intraday signals changes the error by somewhere between -0.09 and
+0.01 points, so any gain is under a hundredth of a point on a 3.6% error. Unlike the earlier size results, this is not
"too small a sample to see": it is a fairly precise zero. A natural reading, which I have not tested, is that the
intraday volatility and volume are largely redundant with the 20- and 60-day daily versions already in A.

**What this does not say.** The data were single-venue minute bars, a partial and noisier view than the consolidated
feed (which only starts in 2023). It does not test quote- and order-level microstructure (spreads, depth, imbalance),
which needs a different and much larger Databento feed, nor options-implied moves. All data are reconstructed. About 245
rows over nine correlated names.

**Tries to date:** 10 model-target pairs, 3 signal sets, each run once or repeated identically. Across everything tried,
no model has beaten its baseline at the level it was held to.

## 2026-12-23 (late night): pre-registration for the larger-universe replication (written before any list was fetched or any name added)

**Question.** Do the models that failed to beat their baselines on nine companies (about 260 rows) beat them on a
larger, independent set of companies? Nothing about the models changes. Only the sample does.

**What I have and have not seen.** I have seen every result on the nine names. I have not fetched the constituent list,
drawn a sample, or pulled a single filing or price for any other company.

**What this can and cannot settle (corrected from what I said in chat).** I told the user more companies would "roughly
triple" the precision. That was too optimistic. The verdict rule resamples by calendar quarter, so the interval width
depends on how many quarters there are (about 35, the same as before), not on how many rows. More companies remove the
within-quarter noise and the nine-name concentration; they do not remove quarter-to-quarter swings in how the market
behaves. I expect the intervals to narrow by perhaps a half, not to a third. A "not distinguishable" result can
therefore still happen, and is a real possible outcome.

**The universe, by rule.**
1. One fetch of the S&P 500 constituent list with GICS sectors (Wikipedia's "List of S&P 500 companies"). If it cannot
   be fetched, stop and ask; do not substitute another list. The file, its retrieval time and its SHA-256 are committed
   before any dataset is built.
2. Remove Financials and Real Estate (their headline earnings measure is not GAAP diluted EPS in the way the primary
   target assumes, for example funds from operations for REITs), the nine names already studied, and any filer that is
   not a 10-Q/10-K filer or has no CIK in the SEC ticker file.
3. Sort the remaining tickers alphabetically and shuffle them with `random.Random(20261223)`. The shuffled order and the
   seed are committed before any build.
4. Walk down that order and build each name with the existing dataset code, unchanged. A name **passes** if it yields at
   least 12 SUE-usable rows and its prices and sector ETF cover them. Stop at **100 passing names** or at the end of the
   list. A name that fails is skipped, counted and listed with its reason. Rows are never edited by hand.

**Sector adjustment.** The GICS sector maps to its SPDR sector ETF: Information Technology XLK, Communication Services
XLC, Health Care XLV, Consumer Discretionary XLY, Consumer Staples XLP, Energy XLE, Industrials XLI, Materials XLB,
Utilities XLU. No sub-industry choices. Rows with no ETF price at the release date (XLC starts in 2018-06) are excluded
from the return targets as before. The nine existing names keep their existing ETFs.

**What does not change.** The three targets and every definition in SPEC section 3; the four core and five size signals
(no intraday signals: Databento was pulled for the nine names only); every model and its fixed parameters (softmax, ridge,
tree depth 3 / min leaf 20, forest 300 trees / depth 3 / min leaf 10 / `max_features = sqrt`); the folds, the
point-in-time guard, `MIN_TRAIN_ROWS`; the paired baselines; the quarter-clustered bootstrap and the verdict rule
("beats" only if the whole interval is above zero). Linear comparisons are read at 95%, the six tree-family comparisons
at 99%, exactly as before. No tuning, no new features, no new model.

**Freeze before the models run.** After the build, and before any model touches the data:
- list rows by exclusion flag, rows per sector and rows per quarter;
- check **15 rows drawn at random** (seeded) against the EPS printed in the company's own filing; at least 14 of 15 must
  match, otherwise stop, fix the builder, rebuild and draw 15 new rows;
- list every row with an absolute excess return above 40% and check each against what is publicly known about that
  release;
- commit the dataset's SHA-256 in this log. Data fixes after that point are not allowed without a new entry. Fixes made
  before it must be reported with the number of rows they changed.

**Primary results (one per target), run once.**
- SUE class: model accuracy against "same class as last quarter" (paired, 95%).
- Signed 5-day excess return: model mean absolute error against predicting zero (paired, 95%).
- Reaction size: the linear size model's error against each company's own average reaction (paired, 95%).
- The tree and forest comparisons as before, at 99%. These are replications; they add no new tries.

**Analysis sets.** The **primary** set is the new names only, because the nine were already examined. A **pooled** set
(new names plus the nine) is reported as secondary, labelled as including previously seen data. No subgroup analysis is
decisive. Rows per sector are reported for description only.

**Materiality, fixed now (the thresholds are arbitrary but set before the result).** With thousands of rows, a trivial
gain can have a positive interval. A model counts as **materially** better only if the interval is above zero *and* the
point estimate is at least +2.0 points of accuracy (SUE) or at least 0.10 points of mean absolute error (return and
size).

**Decision rule.**
- Beats its baseline and is material: it is provisional (reconstructed data, one look, survivor bias below) and earns a
  labelled place beside the existing models and entries for the new names in the forward log. No performance claim until
  forward releases are graded.
- Beats it but not material: reported, nothing added to the forward log.
- Not distinguishable or worse: reported as such. No variants, no extra signals tried on this sample. The next step would
  be a separate pre-registration for data this sample cannot supply (analyst consensus estimates), not further searching
  here.
- If fewer than 60 names pass, the result is reported as underpowered and no verdict is acted on.

**Limits, stated now.**
- **Survivor and selection bias.** The list is today's index. Companies that were removed or acquired since 2017 are
  absent, and companies that joined did so partly because they did well. This can raise measured persistence in earnings.
  The comparison to baselines is paired on the same rows, which limits but does not remove the effect. Point-in-time
  index membership is paid data I do not have.
- Signals are reconstructed from data fetched after the events, as in every backtest here. Prices come from Yahoo and may
  be revised. Foreign filers and the sectors removed above are out of scope.
- GAAP EPS tags differ across companies. The builder was hand-checked on nine names only; the 15-row check above is how
  I find out whether it generalises.

**Order of commits.** (1) this entry; (2) the code that fetches the list, maps sectors and draws the order, together with
the list file and the committed order, before any build; (3) the build, the freeze checks and the dataset hash; (4) the
backtest result, run once.

**Tries after this: still 10 model-target pairs and 3 signal sets.** This is a replication of the same hypotheses on new
data, not new hypotheses.

### Addendum to the larger-universe pre-registration (same night, before any code, list or build)

Added after the user asked whether the bootstrap and the leakage safeguards are covered. Nothing above changes.

- **Bootstrap, stated explicitly.** Paired differences (model minus baseline, same rows), resampled by whole calendar
  quarter of the release, 2,000 resamples, seed fixed in code (`backtest.SEED`), 95% and 99% intervals from the 2.5/97.5
  and 0.5/99.5 percentiles. Known weakness: it treats quarters as independent, but neighbouring quarters share market
  conditions, so the intervals are probably a little too narrow. Read a borderline "beats" with that in mind.
- **Leakage canary, run at the freeze step on the new dataset, before any model result.** For every row, create one
  planted signal that equals the row's own outcome and is stamped one second after the release. (1) `features_for` must
  reject it on 100% of rows. (2) With the guard bypassed, a model fed that signal must score near-perfectly, so the test
  is shown to have teeth. If (1) fails on any row, stop and fix before anything else runs. This is in addition to the
  existing unit tests of the guard, the fold rule, and the rule that training needs both the release and the label to
  precede the test quarter.
- **Safeguards that already exist (for the record).** Folds are by release quarter, never random. A training row needs
  `release_published_at` and `label_known_at` both before the test quarter starts. Feature scaling is fitted on training
  rows only. Daily bars count only after their 16:00 New York close. LLM-derived features are refused. No same-quarter
  information from other companies is used, because training stops when the quarter begins.
- **Leakage-like risks this does not remove.** The constituent list is today's index (selection look-ahead, disclosed
  above). Yahoo's adjusted prices embed later dividends and splits; within a 5- or 20-day window this changes returns
  negligibly, but I have not measured it. Reconstructed signals use data fetched after the events.

### Second addendum (before any code, list or build): details the first draft left open

Found while planning the code; each is a mechanical rule, fixed now.
- **Share classes.** Several companies are listed twice (Alphabet GOOG and GOOGL, Fox FOX and FOXA, News Corp NWS and NWSA).
  Counting both would double one company's filings. After the removals in step 2, a company appears once: the
  alphabetically first of its tickers (by SEC CIK). A company whose CIK belongs to one of the nine already studied is
  removed, so FOX goes because FOXA was studied.
- **Ticker spelling.** Wikipedia writes BRK.B and BF.B; the SEC file and Yahoo write BRK-B and BF-B. A dot becomes a hyphen.
- **"10-Q/10-K filer".** The SEC ticker file does not say which forms a company files. Step 2 therefore removes only names
  with no CIK; a foreign filer that slips through yields no 10-Q rows, fails the 12-row rule at step 4 and is counted there.
- **What is committed from the fetch.** The parsed list as a CSV and a manifest holding the URL, retrieval time and the
  SHA-256 of the raw page and of the CSV, then the removal list with reasons and the shuffled order. The raw page stays on
  disk, not in git. The page is requested with a generic client name, not the SEC user agent, so no personal detail leaves
  the machine.

## 2026-12-23 (late night): larger-universe dataset built and frozen (no model has touched it)

Built with `dataset build --sample` from the committed order (`f4c2232`), then `dataset freeze --sample`.

**One bug, found and fixed during the build, before any model.** Costco is listed as a phase-2 name in `universe.py`, and
my code skipped it for that reason ("role is phase_2"), which is not one of the pre-registered failure reasons. I fixed the
code (`5f27b5e`: a name in the sample order is built as an ordinary domestic filer) and rebuilt once. Effect of the fix,
measured against the first build: COST was added, APP (the last name in the first build) dropped out because the build
stops at 100 names, and 3,801 other rows are in both builds. Their SUE labels are identical (0 differences). Their returns
differ by at most 1.9e-6 (0.0002%), which is the noise between two Yahoo price pulls taken minutes apart.

**What was built.** 3,841 rows from 100 names; 3,497 SUE-usable and 3,608 return-usable; 40 quarters (2017Q1 to 2026Q4),
at least 87 rows in each. Rows by sector: Industrials 848, Information Technology 701, Consumer Discretionary 558, Health
Care 519, Utilities 414, Energy 271, Consumer Staples 240, Materials 219, Communication Services 71. Flags: 596 rows with a
derived Q4, 226 with two earnings releases (excluded from both targets), 201 with an intraday release, 126 with too little
history for a SUE, 6 with no ETF price, 1 return window still open.

**The 110 names the build walked; 9 did not pass** (listed with reasons, none edited by hand):
- No usable history, 0 SUE rows: SW, FDXF, SKYD, FERG, ECHO (recent registrants or spin-offs).
- Too few rows: ROIV (9) and BKR (8) against the 12 needed.
- Builder limits, not data gaps: XOM has only 4 quarters of EPS under the one tag the builder reads
  (`EarningsPerShareDiluted`); CF files two earnings 8-Ks in every quarter, so every quarter is excluded as "two releases".

**What that does to the sample.** It contains the companies this builder can parse: one earnings release a quarter and the
standard EPS tag. About 8% of the names walked were lost this way. It is a selection I did not choose and cannot remove
without changing the builder, and it adds to the survivor bias already disclosed. Read results as true of that kind of
company.

**Leakage canary: passed.** The guard accepted 0 of 3,497 planted leaks. With the guard bypassed, a model fed the planted
leak scored 100.0% over 3,419 walk-forward rows, so the test can detect a leak.

**Hand check of 15 seeded rows against the filings: 15 of 15 match** on the diluted EPS printed in the company's own 10-Q
or 10-K (quarterly table for the two fiscal Q4 rows): ROL Q4 2018 and Q3 2024, MPC Q4 2017, Q2 2022 and Q3 2025, LMT Q1
2019, BIIB Q3 2026, SRE Q2 2025, UNP Q3 2017, CRL Q2 2020 and Q1 2022, CTSH Q3 2019, DOV Q2 2024, PWR Q2 2025, F Q2 2024.
What this does not check: the SUE arithmetic and labels, the release time, and the return windows. Two things I noticed
and judged correct: a year-ago EPS shown as 0.15 for Rollins is on the pre-split basis (the 10-K shows 0.10 after the
December 2018 3-for-2 split) and `sue` puts both on one basis; and MPC's Q2 2022 compares with a year-ago 13.00 that
includes the Speedway sale in discontinued operations, which is why headline GAAP EPS is a noisy target. One effect I did
not chase: for Rollins some quarters carry a first-filed date a year after the quarter (2019-03-01 for Q3 2018), so the
label counts as known later than it was. That is conservative for training and for features, not a leak.

**Reactions above 40%: one.** Twilio, released 2020-05-06 after the close: closed 122.40 that day and 170.89 the next, a
+53.3% excess return over the five days, matching the widely reported jump after its Q1 2020 results.

**What I have seen of the data.** The naive baselines on the first build, since the command prints them: always the most
common class 44.5%, same class as last quarter 51.9% (3,371 rows), predict-zero error 5.15%, sign of last reaction 49.5%.
For the nine names the last-class baseline was 59.7%, so persistence is much weaker on this sample. No model has been run.

**Dataset SHA-256 (data/datasets/sample/earnings_events.json): `ce2121a83c262f39443bb49a60c2aeacf84a8218df0b8cbe01d0ed998132aa3b`.**
From here, no data fixes without a new entry. Next: the backtest with a `--sample` option, run once.

## 2026-12-24: the larger-universe result

Run once, as pre-registered, on the frozen dataset (sha256 `ce2121a8...aa3b`, guard-checked by the code). The code was
committed (`2fd8a79`) before the run. **Primary set: the 100 new names, 3,841 rows, 38 quarters. No model beat its
baseline at the level it was held to, and nothing was material.** Nothing is added to the forward log.

| Target | Baseline | Model | Model minus baseline, with its interval | Verdict |
|---|---|---|---|---|
| SUE class | same class as last quarter 52.0% | linear 52.2% | +0.3 pts (95% CI -1.7 to +2.4) | not distinguishable |
| | | tree 52.5% | +0.5 pts (99% CI -2.3 to +2.9) | not distinguishable |
| | | forest 53.7% | +1.7 pts (99% CI -0.6 to +3.9) | not distinguishable |
| Signed 5-day excess return | predict zero, error 5.02% | linear 5.05% | -0.03 pts (95% CI -0.06 to -0.01) | **worse** |
| | | tree 5.11% | -0.09 pts (99% CI -0.15 to -0.03) | **worse** |
| | | forest 5.04% | -0.03 pts (99% CI -0.05 to -0.00) | **worse** |
| Reaction size | company's own average, error 3.16% | linear 3.17% | -0.01 pts (95% CI -0.06 to +0.05) | not distinguishable |
| | | tree 3.18% | -0.01 pts (99% CI -0.10 to +0.07) | not distinguishable |
| | | forest 3.16% | +0.01 pts (99% CI -0.08 to +0.10) | not distinguishable |

**Reading it.**
- **SUE.** The linear model's quarterly rank correlation with realised SUE is +0.311, against +0.333 for last quarter's SUE
  alone (difference -0.021, 95% CI -0.048 to +0.006): the model has learned persistence and nothing beyond it. It beats
  "always the most common class" by +8.0 points, but that was never the bar. Persistence is much weaker here (52.0%) than
  on the nine names (59.7%), so the earlier nine-name figure overstated how sticky earnings classes are.
- **Forest on SUE** is the nearest to a lead: +1.7 points on the new names and +1.9 points pooled (99% CI +0.0 to +3.8,
  verdict "not distinguishable" because the lower end sits at or just under zero). At 95%, shown only for reference, the
  interval is above zero. The pre-registered level is 99% for the tree family, and the gain is under the 2.0-point
  materiality threshold. This is a hint to watch in the forward log, not a result. It is also the one of nine comparisons
  closest to significant, which is what one would expect to see by chance among nine.
- **Signed return.** All three models are worse than predicting zero, two of them clearly. This target has no signal in
  these inputs.
- **Reaction size.** The model equals the company's own average to two decimals (-0.01 and +0.01 points). It beats the
  pooled mean (+0.22 points) and last quarter's size (+1.09 points), but those are the wrong bars: a company's own history
  already carries what the model uses.
- **Pooled with the nine** (4,190 rows, secondary, includes data already seen): same picture. Forest on SUE +1.9 points
  (99% CI +0.0 to +3.8, not distinguishable), signed return worse for all, size equal.

**Decision, as pre-registered.** No variants and no extra signals tried on this sample. The next step would be a separate
pre-registration for data this sample cannot supply (analyst consensus estimates). The count of tries is unchanged: 10
model-target pairs, 3 signal sets, now replicated on 100 further companies.

**Limits that still apply.** Survivor and selection bias from using today's index and from the builder's parse limits
(see the freeze entry); signals reconstructed after the fact; Yahoo prices; quarters are treated as independent although
neighbours share market conditions, so the intervals are probably slightly narrow. The intervals did narrow, but less than
rows alone suggest: the SUE interval went from about 16 points wide on the nine names to about 4 here. I had predicted
a narrowing of about half; it was about three quarters.

Housekeeping: the backtest text said "about nine names" in a caveat; it now says the names share market conditions.

## 2026-12-26: pre-registration, street surprise (analyst consensus)

Written before any consensus data is fetched for the experiment, before any code for it, and before any result. The
earlier entry said the next step would be a separate pre-registration for data the price and filing history cannot
supply. This is it.

**Why.** Prices react to the surprise against analyst expectations, not to the change in GAAP earnings per share. The
SUE target is built from filed GAAP EPS, which the free probe showed differs from the street figure (within $0.02 in
only 25% of 1,289 comparable quarters). So the inputs so far may simply not contain what the market was reacting to.

**What I have already seen (the probe, exploratory, nothing from it is reused).** On the first 40 sample names I pulled
Yahoo's earnings table through yfinance and looked at: coverage (1,402 of 1,405 SUE-usable rows matched a Yahoo date
with an estimate), the street-vs-GAAP gap, and the distribution of surprises (79% beats, 5% exact, 16% misses, median
+4.5%). I did **not** look at any relation between those surprises and returns, SUE, or any model score. The base rate
of about 79% beats is therefore known to me, and the baselines below are chosen knowing it. Every row in the sample has
already been through three model families on other targets, so this is a **new target on old rows, not a fresh
sample**; only the forward log can supply fresh rows.

### Data

- Source: Yahoo earnings table via yfinance, `get_earnings_dates(limit=100)`, for the 100 new names (primary) and the
  nine studied earlier (pooled, secondary). Fields used: earnings datetime, EPS estimate, reported EPS. Unofficial and
  for personal use, so the pull is stored locally and **not committed**; its SHA-256 is recorded in this log.
- **Fetched once, then frozen.** A second pull is not used. Future-dated rows and rows with no reported EPS are dropped.
- **Matching.** A Yahoo row matches a dataset row if its calendar date is within 4 days of the dataset's release date
  (New York time); the nearest wins; a tie, or no row, means the row is excluded and counted. Quarters are about 91
  days apart, so a neighbouring quarter cannot match.
- **Street basis.** Yahoo's reported EPS is the adjusted figure and is restated for later splits, as is its estimate, so
  the two are on one basis with each other and on no basis with GAAP. The street figures are never compared with, or
  mixed into, the GAAP SUE.
- **Rounding floor.** Both figures are rounded to cents. A row where the larger of |estimate| and |reported| is under
  $0.10 is excluded (restated tiny values make a one-cent gap meaningless). Count reported.

### Targets and baselines

- **Street beat (primary).** beat = reported minus estimate is at least +$0.01; anything else is "not a beat". The
  model outputs P(beat). Three classes were considered; in-line is about 5% of rows, too few to score, so it joins the
  "not a beat" side.
- **Metric: log loss** (lower is better), scored per row and compared in pairs. Accuracy is reported but is not the
  test, because always saying "beat" would already score about 79%.
- **Baselines.** B1 (the bar): the company's own beat rate over all its earlier known quarters, smoothed as
  (beats + 1) / (quarters + 2), needing at least 4 earlier quarters. B2: the pooled beat rate of all earlier known
  quarters across names. Also shown: always "beat", and last quarter's outcome. **The model must beat B1.**
- **Validity check (not a model).** Per calendar quarter, the rank correlation between street surprise percentage and the
  5-day excess return, averaged over quarters, with the quarter-clustered interval. It uses the outcome, so it makes no
  forecasting claim. It answers whether Yahoo's estimates look like what the market compared the release with. **If its
  95% interval is not entirely above zero, the consensus data is judged unusable and the beat test is not interpreted.**
  The same statistic for GAAP SUE on the same rows is shown for comparison and gates nothing.

### Signals, fixed now

Primary set (all built from earlier quarters only; a stamp is the end of the New York day after that quarter's Yahoo
date, a deliberately late and conservative stamp):

1. `beat_rate_8`: share of beats over the last 8 known quarters (at least 4 needed).
2. `last_surprise_pct`: last known surprise percentage, clipped to +-50.
3. `mean_surprise_4`: mean of the last four known surprise percentages, each clipped to +-50.

Yahoo history before 2017 feeds these, because it was public then; labels and scoring start where the dataset starts.

Secondary set (its own comparison): the three above plus `est_growth`, the upcoming quarter's estimate over the year-ago
reported figure, minus one, denominators floored at $0.10, clipped to +-1.0. **This one cannot be checked for timing:** it
is only valid if the pulled estimate equals what was published before the release, and that is exactly what is unproven.
It is therefore kept out of the primary set and read with that caveat. A row missing a signal is not scored, never
imputed.

### Models and evaluation, unchanged from earlier

Walk-forward by release quarter, at least 40 training rows, a training row needs its release before the quarter start
*and* its label known by then; `splits.features_for` is the guard; scaling is fitted on training rows only; LLM features
are refused. Models: logistic (primary, read at 95%) and forest (secondary, read at 99%, as the tree family has been).
Bootstrap: paired per-row log-loss differences, resampling whole calendar quarters with replacement, 2,000 resamples,
seed 20261223, 95% and 99% intervals. **A model "beats" a baseline only if the whole interval is above zero.** Primary
set: the 100 new names only. Pooled set: new names plus the nine, secondary and not used for the decision.

**Materiality.** A win must also be at least 0.010 in log loss (about 2% of the baseline's roughly 0.5).

### Leakage safeguards

- Everything in the earlier replication's list still applies (guard, scaling, quarter folds, frozen hash for the data).
- **Canary, same design as before:** a planted signal equal to the row's own beat flag, stamped release plus one second.
  The guard must reject 100%; with the guard bypassed a model must score at least 95%, to show the test has teeth.
- **No signal may use a Yahoo row dated on or after the row's own release.** This is a unit test, not only a rule.
- **The one new risk the guard cannot see:** Yahoo's values come from a pull made after the events. If its estimates had
  been revised toward the actuals, surprises would shrink and `est_growth` would leak the answer. The 79%/5%/16% shape
  argues against it but does not prove it. Defences: the primary set avoids the current-quarter estimate entirely; the
  validity check; the cross-check below.

### Cross-check against a second source (preferred before any result is run)

Alpha Vantage's EARNINGS endpoint returns a name's whole quarterly history (reported EPS, estimated EPS, surprise) in one
call. On a free key, reported as 25 requests a day, a seeded draw of 25 names (`random.Random(20261223)`, from the 109,
excluding names with a share-count split after 2017, where the two sources may differ in basis) can be compared quarter by
quarter against Yahoo. **Reported**: the share of matched quarters whose estimates agree within $0.02, and the same for
reported EPS. **Gate:** if fewer than 90% of estimates agree, the consensus data is judged unreliable and the work stops.
Agreement shows the numbers are consistent, not that they are independent: both vendors may license the same upstream
feed, and I do not know that they do not. The key must be created by the user and is added to `.env` by the user; it is
never printed. **If the check is not run,** the result is labelled single-source in every line that reports it.

### Order of work, each step committed before the next

1. This entry. 2. Fetch Yahoo once; freeze; record the SHA-256, matched and excluded counts, and the canary. 3. The
cross-check, if a key exists. 4. The validity check. 5. The beat test, run once.

### Decision rule

- If the validity check fails or the cross-check gate fails: stop; consensus from these sources is not used.
- If the primary logistic or forest model is a win over B1 **and** material: propose a street-surprise target for the
  forward log in a separate entry (it does not enter automatically), and log live Yahoo estimates before each release so
  that the estimate itself has a real timestamp.
- If nothing is both a win and material: no variants, no extra signals on this sample, and consensus is not pursued on
  historical data.

### Not tried, and why

- Estimate dispersion, analyst counts and revision history: Yahoo's table does not carry them, and they cannot be
  recovered for past quarters. They can only be logged live from now on.
- Street surprise as a feature for the signed return or reaction size: it is known only at the release, so it is not a
  forecast; the forecast question is whether the surprise itself can be anticipated.
- Using Yahoo's datetimes to fix release timing: a separate question; many look like nominal times.
- Options-implied move: paid.

**Count of tries if all run:** model-target pairs 10 -> 13 (logistic and forest on the primary set, logistic on the
secondary), signal sets 3 -> 5. The validity check is descriptive and is not counted as a model.

## 2026-12-27: street surprise, data fetched and frozen (single source)

The consensus code was committed first (`fe5f8e7`: fetch-once pull, matching, signals through the guard, canary, audit
command, a binary logistic model, 26 tests). Then one pull and one audit. No model has been fit, no return read.

**Pull.** Yahoo earnings table via yfinance, once, for all 109 names: 9,689 rows with a reported figure; no name empty,
none failed. File `data/consensus/yahoo_earnings.json` (local, not committed), retrieved 2026-12-27 00:38 UTC,
**SHA-256 `1c4cd5f34d4173750a591cbee6003bfbe13e3c0fe50e8c0bf31295e8ca43dc31`.** From here, no refetch.

**Single source.** The Alpha Vantage cross-check was not run (no key; the pre-registration allows this, labelled). Every
street-surprise result below and after this entry is single-source and unverified against a second vendor.

**Code details the pre-registration left open, decided before any result** (also in the module docstring):
1. A dataset row flagged `multiple_releases` is excluded: its release time is the guard's reference and is ambiguous.
2. `est_growth` = (estimate minus year-ago reported) / max(|year-ago reported|, 0.10), clipped to +-1; for positive
   year-ago figures this is "estimate over year-ago, minus one". The year-ago quarter is the Yahoo row nearest 364 days
   earlier, within 21 days.
3. Probabilities are clipped to [0.001, 0.999] when scored, for the model and every baseline alike, as numerical safety.
4. The logistic model is a new small binary class in `model.py` (same L2 and optimiser as the softmax); the forest will
   use the existing forest settings on the binary label.

**Audit, primary set (100 new names, 3,841 dataset rows).**

| | rows |
|---|---|
| Matched to a usable Yahoo row | 3,574 (93.0%) |
| Excluded: several releases in the quarter | 226 |
| Excluded: both figures under $0.10 | 22 |
| Excluded: no Yahoo row within 4 days | 17 |
| Excluded: no estimate or no reported figure | 2 |
| Scorable (at least 4 known earlier quarters) | 3,554 |
| Secondary set (adds `est_growth`) complete | 3,523 |

40 quarters matched, 39 walk-forward folds. Pooled with the nine: 3,874 matched of 4,190 (92.5%), 3,845 scorable.

**What I have now seen of the labels.** The beat rate is **78.8%** on the matched primary rows (79.5% pooled), the same as
the probe's 79%. So "always beat" scores about 79% accuracy, as assumed in the pre-registration.

**Beat flag vs Yahoo's own Surprise(%).** They disagree on 122 primary rows (3.4%). All 122 are one case: the two
figures are equal to the cent, so the pre-registered rule says "not a beat", while Yahoo's unrounded surprise is slightly
positive (median 0.45%, largest 3.7%). These are sub-cent beats. The rule stands as written; none was moved.

**Leakage canary: PASSED on both sets.** The guard accepted 0 of 3,574 planted leaks (0 of 3,874 pooled). With the guard
bypassed, a model fed the planted signal scored 100.0% over 3,495 rows (3,789 pooled). The point-in-time guard rejected
0 of the real signals. Unit tests also confirm a row's own quarter never feeds its own signals, and that changing a
row's own figures changes none of its primary signals.

**Not checked by hand.** Unlike the SUE labels, the street figures were not checked against filings: they are an adjusted
number no filing prints in a uniform place, which is the reason a second source was preferred.

Next, as ordered: the validity check (code committed first), then the beat test, run once.

## 2026-12-27: street surprise, validity check

Run once on the frozen pull (`1c4cd5f3...43dc31`), code committed first (`3d39b42`).

| Set | Rows | Street surprise vs 5-day excess return | GAAP SUE, same rows |
|---|---|---|---|
| Primary (100 new names) | 3,566 | +0.246 (95% CI +0.215 to +0.276; 40 quarters) | +0.087 (+0.056 to +0.120) |
| Pooled with the nine | 3,847 | +0.241 (+0.211 to +0.270) | +0.078 (+0.050 to +0.108) |

(Mean over quarters of the cross-sectional rank correlation, whole quarters resampled. On the 3,453 primary rows that have
both, street surprise is +0.249 and GAAP SUE +0.087.)

**Verdict: PASSED.** The whole interval is above zero, so the consensus data is usable and the beat test goes ahead.

**Reading it.** The street surprise tracks the five-day reaction about three times as closely as GAAP SUE does, which is
what the reason for this experiment predicted. It is also the kind of relation a genuine pre-release estimate should
show: if Yahoo's estimates had been revised toward the actuals, surprises would have shrunk and this correlation would
be weak. It does not prove the numbers are the published pre-release consensus (single source, and no independent
archive), but the data behaves like consensus and not like a restated figure. This is a same-time relation, the surprise
and the reaction arrive together, so it says nothing about forecasting; it is a check on the data.

The beat test code is committed next (`streetbeat.py`); the test runs once after that commit.

## 2026-12-27: street surprise, the beat test (single source)

Run once, as pre-registered, on the frozen pull and the frozen dataset; code committed first (`8888e31`). (Dates on this
entry and the two before it are UTC, matching the pull's timestamp; local time was the evening of 26 December.)
**Primary set: 100 new names, 3,476 scored rows, 39 quarters. One of the three comparisons passed, and it is material by
the rule set in advance. Single source, and see the reading below before taking it as more than it is.**

Log loss, lower is better. "B1 minus model" is the gain (positive favours the model). The bar is B1, the company's own
smoothed beat rate over all its earlier known quarters.

| Model | Model | B1 | B1 minus model | Interval | Verdict |
|---|---|---|---|---|---|
| Logistic, 3 primary signals (95%) | 0.4870 | 0.5032 | **+0.0163** | 95% CI +0.0068 to +0.0253 | beats; **material** (needs 0.010) |
| Forest, same signals (99%) | 0.4912 | 0.5032 | +0.0120 | 99% CI -0.0016 to +0.0255 | not distinguishable |
| Logistic, adds `est_growth` (95%) | 0.4867 | 0.5029 | +0.0162 | 95% CI +0.0069 to +0.0256 | beats; material |

Accuracy: model 78.9%, B1 78.7%, always "beat" 79.1%. Pooled with the nine (3,761 rows, secondary, includes rows already
seen): the same picture, with the forest also clearing (+0.0169, 99% CI +0.0029 to +0.0311). Against the pooled beat rate
(B2, reference only) the primary logistic gains +0.0417. The "always beat" and "last quarter" log losses (1.44 and 2.00)
are large only because a clipped certain call is punished hard on a miss; they are not meaningful bars.

**Reading it.**
- **What passed.** A logistic model on a company's recent street history predicts the probability that it beats the
  consensus with about 3% lower log loss than the company's own long-run beat rate, with the interval clear of zero and
  over the 0.010 bar. That is a modest gain in probability quality.
- **It is not a better yes/no call.** Accuracy is the same as B1 and slightly below "always beat", because 79% of
  quarters are beats and the model almost never says otherwise. The gain is in how confident to be, not in finding the
  misses.
- **Probably a stale bar, not a discovered signal.** The model's weight sits almost entirely on `beat_rate_8` (last
  fold, standardised: 0.55, against 0.06 for `mean_surprise_4` and -0.01 for `last_surprise_pct`). B1 averages every
  quarter back to about 2002, while beat rates have risen over time, so a rate over the last 8 quarters is a fresher
  estimate of the same thing. The likely story is "recent beat rate beats all-history beat rate", not "surprise size
  predicts surprise". I have not tested this: running a recent-window baseline now would be a variant on this sample,
  which the pre-registration rules out. A stronger bar belongs in the next test.
- **`est_growth` adds nothing** (+0.0162 against +0.0163). That is also mild evidence against timing leakage through the
  current-quarter estimate: a leaking estimate would have improved the fit, not left it unchanged. It is not proof.
- **Forest** is no better than the linear model, as in every earlier experiment.

**Decision, as pre-registered.** The primary model is a win and material, so a street-beat target may be proposed for the
forward log in a separate entry; it does not enter automatically. Before that: (1) the forward bar should be the
company's own beat rate over its **last 8 quarters**, written down before the first entry; (2) live Yahoo estimates
should be snapshotted before each release with our own timestamp, which is the one fix for the point-in-time doubt.

**Limits that still apply.** Single source, no second-vendor check. Yahoo's figures are an adjusted, split-restated,
cent-rounded table pulled after the events. New target on rows the earlier models already saw, not a fresh sample. Quarters
are treated as independent though neighbours share market conditions, so intervals are probably slightly narrow. Today's
index members only. The gain is small and says nothing about trading or returns; the earlier nulls on the signed return
and reaction size are unchanged. This test does not use the surprise to forecast the reaction, which cannot be known
before the release.

**Count of tries:** model-target pairs 10 -> 13, signal sets 3 -> 5. The validity check is descriptive and uncounted.

## 2026-12-27: pre-registration, the street-beat forward log

Written before any entry exists and before the code. The backtest entry above said a street-beat target could go to the
forward log in a separate entry, with a stronger bar and live estimate snapshots. This is that entry. It is a **second,
separate chain** (`street_log.jsonl`, `street_grades.jsonl`, same directory); the SUE and return log is untouched.

**What is predicted.** For each company's next earnings release: P(beat), where beat = reported minus estimate is at
least one cent, the backtest's definition, including its $0.10 floor. Nothing about returns or SUE.

**Universe.** The 386 names in `data/universe/sample_order.json` plus the nine studied earlier (395). The model needs
only Yahoo's own history, not our filings dataset, so the 286 names the backtest never used are genuinely new names.
Financials and Real Estate stay out, as before.

**The model, fixed now and never refit.** The logistic model on the three primary signals (`beat_rate_8`,
`last_surprise_pct`, `mean_surprise_4`), fitted once at the first logging on every scorable row of the pooled backtest
set (3,845 rows, frozen pull `1c4cd5f3...43dc31`). Its coefficients and a model id go into every entry. `est_growth` is not
used. Signals are rebuilt at each logging from a fresh Yahoo pull, with the backtest's rules and its point-in-time guard.

**Baselines logged with every prediction.**
- **B1-recent, the bar:** the company's own beat rate over its last 8 known quarters, smoothed (beats + 1) / (quarters +
  2), at least 4 quarters. The backtest's likely weakness was a stale bar; this one is not.
- B1-all, the backtest's bar (all earlier quarters), kept for continuity.
- B2, the pooled beat rate of every name's known quarters. And the last quarter's outcome.

**Entries.** One per name per run when something changed since that name's previous entry for the same upcoming release
(the expected date, the estimate, or any model input); otherwise nothing is written, so running daily is harmless. A
name with fewer than 4 known quarters, or no upcoming row with an estimate, gets a "skipped" entry with its reason, also
only when the reason changes. An entry holds: ticker, `logged_at` (UTC, our clock), Yahoo's expected release datetime,
the signals, P(beat), the four baselines, the model id and coefficients, the hash of the estimate shown (the estimate
itself is not published: Yahoo's data is unofficial and stays local), and the hash of the pull. Entries are hash-chained
like the existing log. The raw pull is kept locally, not committed.

**Grading.** Done after the release, from a fresh Yahoo pull. The release counts only if (a) Yahoo has a reported figure
for a row within 4 days of the entry's expected date (nearest; a tie is excluded) and (b) **the entry was logged before
the start of the release day (New York time)**; an entry logged on the release day or later is excluded, because Yahoo's
times are often nominal. Of a name's entries for one release, **the last one logged before the release counts**; the
rest stay on file. Beat is judged against the estimate Yahoo shows after the release, as in the backtest. Each grade
also records whether that estimate **equals the one logged last before the release** (by hash). This is a direct test of
the doubt the backtest could not settle, whether Yahoo's historical estimates are what was visible beforehand, and it
is reported as a share. An entry whose release never appears within 60 days of its expected date is excluded with that
reason.

**Reading rule.** The model gain in the backtest was 0.016 log loss, and per-release differences are noisy, so a small
forward sample cannot see it. **No reading below 500 graded releases spanning at least two calendar quarters**: below
that the report prints counts and numbers and says they support no conclusion. At 500 or more: the gain is B1-recent
minus model in log loss, resampling release weeks (ISO weeks) with replacement, 2,000 resamples, seed 20261223, 95%
interval. "Supports the backtest" only if the whole interval is above zero and the gain is at least 0.010. "Does not
support" otherwise, including if the model is worse than B1-recent. The backtest's 0.0163 against the old bar is not
the forward claim; against B1-recent it may well be smaller or nil, and that is a result.

**Expected pace.** About 395 names per quarter, so roughly 1 to 2 quarters to 500, if Yahoo keeps serving the table.

**Limits stated up front.** Single source. Yahoo's expected dates can be projections. Names are today's index members
(survivor bias is unchanged for the training set; the forward names are new but chosen the same way). A graded sample
this size says nothing about trading. Nothing is added to the SUE and return log.

## 2026-12-27: the street-beat forward log is started

Code committed first (`f28aed0`, `c4b9f47`: fixed model, change-only entries, release-day rule, grading, report; 24 tests,
587 in all). One correction to the code before the first run: the universe is the 386 drawn names plus the **nine in the
original dataset** (395), as pre-registered; the first dry run had picked up two foreign filers that were never built (SKHY,
SPOT), which would have broken the entry's "nine".

**First logging, 2026-12-27 01:15 UTC.** Live Yahoo pull of 395 names, all returned; pull SHA-256
`722e3a87568c4c19...e294d3`. Model `b8a68cf48403` fitted once on 3,845 rows (frozen pull `1c4cd5f3...43dc31`), saved to
`data/forward_log/street_model.json`; its weights are the backtest's again: almost all on `beat_rate_8` (0.555, against
0.062 and 0.017). **395 entries appended** to `street_log.jsonl`: 392 scored, 3 skipped with a reason (FDX and FDXF: Yahoo
lists no upcoming row, reason not investigated; HONA: fewer than 4 known quarters). Last entry hash
`b69aecb917bac34eebae327fef3db45b22a3cd2322c38b07d1b99a54c227200c`; chain intact.

- P(beat) ranges 0.37 to 0.91, mean 0.82, close to the 79% base rate.
- Expected release dates: earliest 2027-01-06; 99 names by 31 January, 355 by 28 February, the last on 30 March. Some of
  these dates are Yahoo's projections and may move; a release outside 4 days of its logged date is excluded after 60 days.
- A second run immediately afterwards wrote nothing ("unchanged 395"), so the command can be scheduled without bloating the
  log. Entries are written only when a name's date, estimate or signals change.
- The entries hold a hash of each estimate and none of the estimates themselves. No email, key or vendor figure is in the log.

**Pace, corrected.** The pre-registration guessed 1 to 2 quarters. The reading rule needs 500 graded releases *and* two
calendar quarters of release dates. Q1 releases (January to March) will give about 350 to 395; the second quarter starts
with the April and May reports. **The earliest a reading can happen is about mid-May 2027.** Until then the report prints
counts and numbers and says they support no conclusion.

**To run, from now on** (not yet scheduled): `streetforward log` weekly, daily in earnings season, so the last entry before
each release is fresh; `streetforward grade` after releases; `streetforward report` any time. Grading must see a pull taken
after each release, and an entry only counts if it was logged before the release day began.

Nothing has been added to the SUE and return log.

## 2026-12-27: Yahoo returns different figures to different clients; the CI workflow

Found while testing the GitHub workflow (`street-forward.yml`) with a dry run on a GitHub-hosted runner. The dry run itself
worked: both pulls returned 395 of 395 names, the chain verified as intact, and the commit step was skipped.

**The finding.** A runner and my Mac, pulling at the same time with the same `yfinance` version (1.9.0), got **different
street figures for the same company-quarters**. Same earnings dates and times, different surprise percentages. Of 392
scored names, 51 had a different signal on the runner than the one logged from my Mac (`mean_surprise_4` for 49 names,
`beat_rate_8` for 13). Examples (surprise %, Mac vs runner): AEE 2026-02-11 1.44 vs 32.65; CF 2026-05-06 8.66 vs 45.68;
AAPL 2026-01-29 6.25 vs 6.34. Each environment was stable over the hour I looked, so this is the client, not the clock.
I did not find which field differs (estimate, reported figure, or both) or which client is closer to the truth.

**What it means.**
- It adds to the single-source caveat: the figures are not only unverified, they are **not reproducible across fetch
  environments**. A lower bound on the damage: at least 13 of 392 names had a different beat flag somewhere in their last
  8 quarters (at least 0.4% of those 3,136 quarter-labels), and at least 49 had a different surprise somewhere in their
  last 4 (at least 3% of those 1,568 values). The true share is higher, because a name can differ in several quarters.
- The backtest's frozen pull came from my Mac, and the model was fitted on it. Live signals from the runner will differ
  slightly from the training data's version. The validity check (+0.25) and the beat test stand as computed on that
  pull, with this caveat added.
- A second vendor (Alpha Vantage) matters more now: it could say which Yahoo version is closer to a second record.
- The per-release check "did the estimate change between logging and release" is only meaningful if every pull comes from
  one environment; otherwise it measures client differences as well as drift.

**Decision: one writer, one environment.** The workflow is the only writer of the street-beat chain; local runs use
`--dry-run` only. The first live run will write about 51 new entries because the logged signals came from my Mac and the
runner's differ; after that, entries change only when the data does.

**Code changes made while testing** (all in this commit set): the universe comes from committed files (the nine are in
`data/universe/studied_names.json`), a name whose pull failed or came back empty is left out rather than logged as a skip,
the command refuses to run if more than 5% of names return nothing (Yahoo may answer a block with empty tables, which would
write bogus skips and wrongly exclude releases at grading), and the run says which signals moved.

**Workflow behaviour.** Weekly (Mondays 12:17 UTC) and on demand. It writes only on a manual run with "dry run" unticked, or
on a scheduled run once the repository variable `STREET_FORWARD_LIVE` is `true`; otherwise it prints what it would do. It
grades first, then logs, then prints the report to the job summary, then commits `data/forward_log` as `github-actions[bot]`.

## 2026-12-27: correction, the Yahoo "client difference" did not reproduce

A manual dry run from `main` (run 52068719014, about five hours after the runs above) pulled 395 of 395 names twice and
reported **unchanged 395**: the runner's signals matched the entries logged from my Mac. The earlier dry runs had reported
51 names changed against those same entries.

**What this corrects.** The entry above says the figures differ "by client" and that "this is the client, not the clock".
The second part was a conclusion from an hour of observation and is withdrawn. What is established: on one occasion a runner
and my Mac received different surprise percentages for the same company-quarters (the examples above were real pulls), and
a later runner pull agreed with the Mac. I do not know why they differed then. The cause could be Yahoo's data changing, a
transient serving difference, or something about the client; I have not told these apart. Also withdrawn: "the first live
run will write about 51 new entries". On the latest evidence it would write about none.

**What stands.**
- The figures are single-source and were once not reproducible across two fetches, so the caveats on the validity check and
  the beat test stay.
- One writer, one environment stays as a precaution: it keeps pulls comparable and costs nothing.
- Nothing was written to the chain by any dry run. Chain intact; 0 releases graded.

**Plan.** Leave the Monday schedule in dry-run mode for a few weeks. The "unchanged N" line each Monday then shows whether
the runner and the logged entries keep agreeing. If differences come back, that points at Yahoo's data. Going live is a
separate decision. No code changed.

## 2026-12-27: keeping the street-beat log consistent (guards and raw-pull storage)

Added after the Yahoo difference that did not reproduce (entry above). None of it changes the model, the signals, the
grading rules or the reading rule; it changes how the log is written and what is kept.

- **Revised-history guard.** A name's signals normally move only when it reports a new quarter. If a name's signals moved
  and its count of known quarters did not, a past figure was revised: it is counted as "revised history" and the entry is
  labelled `revised_history: true`. If more than **2%** of the names that have a scored entry are revised in one run, the
  log step refuses to write and the job fails (a dry run fails too, so Monday dry runs show it). 2% is about 8 of 392
  names. A manual run can pass `--accept-revisions` (workflow input `accept_revisions`) to write anyway, so a
  real, large revision cannot block logging forever; those entries stay labelled. Labelled entries are not excluded from
  any reading; the label lets a reading be repeated without them as a sensitivity check. Grading has no such guard.

**Why 2%.** It is a judgment, not a measured number, and it was chosen knowing about the one episode so far (51 of 392
names, 13%, in the first runner dry run), so it is not blind to that. The reasoning:
- A real revision of a past figure is rare per name and can happen to a handful of names in any week (a vendor correcting
  a reported or estimated figure). The guard should let those through, labelled. About 8 names out of 392 was judged a
  handful.
- A run where many names move at once is not a handful of corrections; it points at the pull itself (a different or
  degraded response). That is the case the guard exists to stop. The 13% episode is more than six times the threshold, so
  the guard is not close to the line on the only example there is.
- The two ways to be wrong are unequal. A threshold too low stops logging for no good reason; that costs a missed week
  at most, and `--accept-revisions` clears it. A threshold too high lets a bad pull write many wrong signals into an
  append-only log that cannot be edited afterwards. So it leans low.
- What is not known: the rate of legitimate revisions. There is one episode and no weeks of history. 2% may turn out too
  strict (false stops) or too loose (a smaller bad pull passes, labelled). **Review:** after several weeks of Monday dry
  runs, look at the distribution of "revised history" counts across runs and set the threshold with that evidence. Any
  change is logged here with the old and new value, and applies only to later runs; entries already written keep their
  labels.
- **Same-run check.** The workflow pulls twice (grade, then log). The command now compares a pull with the previous one
  taken under 2 hours earlier, and prints either "identical" or the names that differ and in which field (estimate,
  reported, surprise_pct, row set). It warns and does not stop the run.
- **Raw pulls kept.** Every run uploads its raw Yahoo pulls as a workflow artifact for 90 days, even when the run fails.
  Artifacts expire; a permanent snapshot record is not built (open question: whether to publish third-party data).
- **Pinned environment.** The workflow installs with `uv sync --locked`, so a stale lockfile fails the run instead of
  changing the environment.
- The log step's output is copied to the job summary.

Tests: 602 pass (9 new: the guard and its threshold, labelling, the accept flag, the same-run check, the 2-hour window,
field-level comparison, and a pull never being compared with itself). The last one is a bug the first real run exposed:
the pull's file name drops fractions of a second, so the file looked earlier than its own run and was matched to itself.

First real run of the new code (a local dry run, writes nothing): 395 of 395 names, "unchanged 395", the revised-history
guard silent. Its pull had sha256 `07e9a8f7c670ca3b...`, the same as both pulls in the manual runner dry run, so my Mac and
the runner received byte-identical Yahoo data a few hours apart (supporting the correction above, not proving the earlier
difference was transient).

## 2026-12-28: correction to the correction, the Yahoo difference came back (and the new guard stopped it)

The first manual dry run of the new code (run 52216701319, 2026-12-28 03:25 UTC) failed at the log step, correctly. The
runner's pull (sha256 `bab40906d251ea1c...`) had **51 names with changed signals against the log, 34 of them flagged as
revised history, more than the 2% limit**, so the step refused to write and the job went red. The two pulls inside the run
were identical to each other (the same-run check). The entry of 2026-12-27 that says the difference "did not reproduce" was
wrong to read one good run as a resolution: it reproduced.

**What the raw pulls show** (the run's artifact, compared field by field with my Mac's pull from 02:46 UTC, sha256
`07e9a8f7c670ca3b...`, using `compare_pulls`):
- It is the same alternate version as the first episode: the same names and the same values (AEE 2026-02-11 reported 0.78
  vs 0.92 and surprise 1.44% vs 32.65%; AAPL, CF likewise).
- 87 of 395 names differ somewhere in their saved rows; 60 of them in quarters since 2024-06 (257 rows). The differing
  fields are the **estimate, the reported figure, or both** (not only the surprise percentage derived from them), and
  `surprise_pct` follows. Older rows differ too (2,172, back to 2002; some are split-adjusted values at different
  precision, e.g. AAPL 2005-10-11 reported 0.01 vs 0.02). So Yahoo is serving two different sets of EPS figures; I have not
  found why (a different basis such as adjusted vs GAAP, or a revision, are guesses I have not tested).
- Which set is closer to the truth is **not known**. No second source has been checked.

**Who sees which version.** My Mac has received the same bytes (`07e9a8f7c670ca3b...`) on every pull since 2026-12-27
03:17 UTC, the latest 46 minutes after the failing run. The runner received that same version once (the 2026-12-27 06:26
run) and the alternate version on the other two runs, one of them 39 minutes after my Mac's pull. So the difference is not
simply the clock (same hour, different version) and not simply "Mac vs runner" (the runner has had both). One reading that
fits is that it depends on which server or address answers; I have not tested that.

**Consequences.**
- The guard did its job: nothing was written, and the failure was visible. While the runner can land on the alternate
  version, some scheduled runs will fail this way. Re-running the workflow later may land on the normal version; that has
  not been tried.
- **Grading has no such guard.** A grading run on the alternate version would grade a release against the alternate
  reported figure and estimate, which for some names flips the beat flag. Before the workflow is switched on, grading
  needs the same protection. This is a known gap, not yet closed.
- The backtest, the validity check and the beat test were computed on my Mac's version. The single-source caveat stands
  and now carries a second statement: the figures come in at least two versions, and the second is unchecked.
- The 2026-12-27 statement that the Mac and the runner "received byte-identical Yahoo data" is true of that one run only.

**Checked and working on a real runner:** the raw pulls were kept as an artifact (840 KB, expiring 2027-03-28), the locked
install worked, the same-run check printed "identical", the accept flag defaulted to false, and the grade step was clean
(0 graded, chain intact). Nothing was written to the chain by any dry run.

## 2026-12-28: grading guard, a data-version tag, and the graph's score and reconcile nodes

Built after the Yahoo difference came back (entry above). No model, signal or reading rule changed.

**Grading guard (the gap named above).** Before grading, the command replays each ungraded scored entry: it rebuilds that
name's signals from today's pull *as of the moment the entry was logged* and compares them with the signals logged then.
A new quarter reported since does not matter (it was not known at logging time); a past figure that has moved does.
- If more than 2% of the replayed entries no longer reproduce (the same threshold and reasoning as the log step), nothing
  is graded and the job fails. `--accept-revisions` (workflow input `accept_revisions`) goes ahead anyway.
- Below the threshold, the individual entries that do not reproduce are **held**: neither graded nor excluded, so a later
  pull can grade them and the 60-day give-up rule cannot exclude them for a release that was merely not fetched.
- Every grade now records the hash of the pull it used (`pull_sha256`) and `replay_matches`.
- Checked on the real log (392 scored entries): my Mac's pull reproduced all 392 (0.0% not reproduced); the alternate
  runner pull of 2026-12-28 failed to reproduce 51 (13.0%) and would have been refused.

**Data-version tag.** `Feature` has an optional `data_version`, the hash of the pull a value came from. The street signals
set it; filings leave it empty because an accession number already identifies an immutable document. It identifies a
version; it does not store one (the raw-pull artifact keeps the bytes for 90 days, and a permanent store is still
undecided). It is not part of the entry fingerprint, so it creates no new log entries. Not checked: whether the price
pulls behind the 20-day drift signal (adjusted prices) can be restated; they carry no version tag.

**Run graph.** `score` and `reconcile` are real when the run is given a street-beat log, and stay stubs otherwise.
- `score` reads the latest log entry for each name (never recomputes, never pulls Yahoo) and shows P(beat) beside the
  baselines, the model id, the pull hash, and how much has been graded. It does **not rank**. Display-only names are not
  scored.
- `reconcile` is code only and combines nothing. It flags: an entry whose expected release has passed ungraded; a brief
  whose filing was published after the prediction was logged; a prediction logged after a revision; one feature built
  from more than one data version. The brief's model-derived features are shown beside the score and never feed it.
- Not built: the alt-data agent, an LLM supervisor, and a plan step that calls a model.

Tests: 620 pass (18 new).


## 2026-12-28, night: Alpha Vantage spot check of the two Yahoo versions

**Why.** Yahoo has served two versions of the same history (the same 51 names changed signals; AEE 2026-02-11 reported
0.78 vs 0.92). The forward log and the replay guard assume one of them (my Mac's) is right. This asks a second vendor.

**Built.** `crosscheck` (`src/equity_agents/crosscheck.py`, `docs/data_sources.md`): a seeded draw of at most 25 names,
about half from names the saved pulls disagree on; each name fetched once from Alpha Vantage's `EARNINGS`; every released
quarter since 2024-01-01 compared with each saved pull within $0.02 (the band the street-surprise pre-registration
used). It writes a local report, never edits a pull, the log or the model, and is a flag, not a gate. A local ledger
counts requests against the 25 a day, and the run stops at the first vendor refusal. Tests use fake responses only
(32 tests); the key is never printed or stored.

**Run once, seed 20261228, drawn before any result and not redrawn.** 20 names: APP, FSLR, GDDY, LMT, META, MLM, MRNA,
PCAR, PNW, WSM (drawn from the 58 names whose released quarters differ between the two pulls) and AMCR, APTV, CVS, DAL,
F, FDXF, GILD, HAL, NEM, VZ (drawn from the rest). All 20 returned data. The two pulls compared are my Mac's
(`pull_20261228T033200Z`, the version the log was built from) and the runner's alternate
(`pull_20261228T032528Z`, run 52216701319).

| | quarters matched | estimate within $0.02 | reported within $0.02 |
|---|---|---|---|
| Mac pull, all 20 names | 226 | 188 of 225 (84%) | 215 of 226 (95%) |
| Runner alternate, all 20 names | 226 | 176 of 226 (78%) | 204 of 226 (90%) |
| Mac pull, the 10 names the pulls disagree on | 119 | 87 of 118 (74%) | 109 of 119 (92%) |
| Runner alternate, the same 10 names | 119 | 75 of 119 (63%) | 98 of 119 (82%) |
| Either pull, the 10 names both agree on | 107 | 101 of 107 (94%) | 106 of 107 (99%) |

On the 54 sampled quarters where the two pulls differ from each other: the Mac pull alone agrees with Alpha Vantage
on 24, the alternate alone on 9, and neither (or both, when the pulls differ by less than $0.02) on 21. Across all 226
quarters in both pulls: the alternate disagrees with Alpha Vantage where the Mac pull agrees in 24, the reverse in 9, and
both disagree in 29 (some of those are quarters where the two pulls are identical).

**What this shows.**
- The Mac version is closer to Alpha Vantage than the runner's alternate on this sample: 24 quarters against 9 where
  they are told apart, 48 figures outside the band against 72. Together with AEE, that supports the log being on the
  better of the two versions.
- It does **not** show the Mac version is right. Nine quarters favour the alternate, and in 29 quarters both Yahoo
  versions disagree with Alpha Vantage, so some of the gap is shared and is not the two-version problem.
- Where the two pulls are identical (the 10 "rest" names), agreement is high: 94% of estimates, 99% of reported
  figures. The disagreement is concentrated in names with messy histories (GDDY, MLM, WSM, META, MRNA account for most
  of the Mac pull's 48 figures outside the band). Which of those differences is a different definition of the figure
  (adjusted against reported, an estimate taken at a different date) and which is an error is not known; Alpha Vantage
  states estimates to two decimals, so a little of the gap is rounding.

**What this does not show, and a warning I owe the earlier result.**
- The street-surprise pre-registration set a gate: if fewer than 90% of estimates agree on a cross-check, the consensus
  data is judged unreliable and the work stops. **This is not that check** (the pre-registered draw was 25 names from the
  109 of the first universe, excluding names with a split after 2017; this draw is half taken from disagreeing names, from
  the 395-name log universe, split names not excluded), so the gate cannot be applied to it either way. But the Mac
  pull's pooled estimate agreement is 84%, below 90%, and 94% on the names where nothing is in doubt is not far above
  it. A representative draw is needed before anyone relies on the estimates, and the street-surprise result stays
  labelled single-source until then.
- A spot check of 20 names. It says nothing certain about the other 375.
- Agreement is consistency, not independence: both vendors may license the same upstream feed.
- Alpha Vantage's history may itself be revised over time; one day's pull cannot show that.

**Next.** A second run on a clean random draw (no oversampling of disagreeing names, one pull, 25 names, seed fixed
before running) once the daily quota resets, so the agreement rate is not inflated or deflated by how this sample was
chosen. That number is the one to set against the 90% gate, labelled as not the pre-registered draw.

Spent: 22 of the day's 25 Alpha Vantage requests (2 by hand, 20 by the command). Nothing was written to the forward log.


## 2026-12-29: retry when Yahoo serves the alternate version, and a rolling quota ledger

**Retry.** The log and grade steps now pull again, after a 120-second pause and up to 3 pulls in all, when a pull's past
figures no longer match the log by more than the guard's 2%. It is the same measure the guard already used (names
with revised history for the log step, entries that do not replay for the grade step), so "looks like the alternate
version" needs no new judgment. A pull that matches goes through as before. If every pull trips the guard the step
fails, nothing is written, and the message gives the mismatch count for each pull. `--accept-revisions` means one
attempt (the operator has already judged the pull); a blocked pull is not retried. Each attempt is saved and uploaded
with the raw-pull artifact, and the existing same-run check compares each attempt with the one before, so a flip
within minutes would be visible in the job summary. 8 new tests (a pull that matches is not retried; recovery on
the second pull; failure after the third; the options; the grade step; blocked pulls).

**What this does not do.** It is not a fix for the cause, which is still unknown. If Yahoo's choice depends on the
server or address a runner is given, three pulls from one runner may all be alternate; then the step fails exactly as it
did before, with more evidence saved. It has not been seen working on a real runner. The pause and the count of 3 are
judgments, not measurements, to be reviewed against the attempt counts the job summaries now show.

**Cost.** A pull of 395 names takes about 4 minutes, so a run that needs all 3 pulls takes about 12 minutes more
than a clean one. Each pull is a fresh request to Yahoo; there is no key and no charge.

**Alpha Vantage quota ledger.** `crosscheck` now counts requests over a rolling 24 hours instead of a UTC calendar day,
because Alpha Vantage does not say when its daily quota resets (one secondary source suggests a rolling window). The
ledger was backfilled with the 22 requests made on 2026-12-29 UTC (2 by hand at 00:42, 20 by the command at about
01:06), so the quota is treated as free again after 01:07 UTC on 2026-12-30. Calls made by hand are not counted unless
added to the ledger.

Tests: 664 pass.



## 2026-12-29: the news agent for the spotlight page (live search, then a synthetic trap eval)

**What was built.** `spotlightnews`: for each name the spotlight page shows, one Tavily news search (basic depth, no
Tavily answer, no raw page text), code that chooses the items, one model call that writes up to 3 claims each with a
verbatim quote, a code verifier (the only hard gate), and a judge flag. Tests: the Tavily client, every filter, the
verifier, the graph with a fake model, the command, and the page.

**Live run 1 (STZ, DAL; 2 Tavily credits, about $0.01).** It worked end to end and exposed three problems no test had:
(1) most results were quote or price pages ("Stock Price, News & Analysis", "Stock News Today", "Stock Declines While
Market Improves"); (2) one result was a MarketBeat page whose URL date was 2025-12-21 and whose Tavily date was
2026-12-25, so a year-old quarter was published as news from that week, and both the verifier and the judge passed it
because the quote really was in the text; (3) the STZ claim only restated the report date the card already shows.
The verifier and the judge check that a claim follows its quote. Neither can tell that the source is the wrong kind of
page or is dated wrongly. That needed source filters.

**Fixes (code, not prompt).** Quote and ratings sites are excluded in the request; headlines that are quote pages or
price moves, URLs that are quote pages, items whose date disagrees with the date in their URL by more than 7 days, and
items that do not name the company are dropped before the model sees them; the prompt skips report-date announcements.
Every headline from that run is now a regression test.

**Live run 2 (same names).** STZ: 2 claims kept (a Yahoo piece and a Nasdaq article quoting its CFO on guidance); DAL: 2
kept (a debt-reduction plan from a kalkine.ca page headlined "Shares Trading Up 4.49% Today", and a fleet order from a
bigstocks.com quote page), 1 rejected by the verifier (a number, "16th", not in the quote). Both DAL sources are the kind
the filters should have removed, so the headline patterns ("Shares Trading Up 4.49% Today", "Stock Up +7.24% Today?") and
a quote-page URL pattern (`/stock/DAL`) were added, each with the real title as a test.

**Live runs 3 to 5 (same names, 2 credits and about $0.01 to $0.02 each).** Run 3: DAL was left with 1 usable item of 8 and
no claim, STZ 2 claims. Because a basic search costs 1 credit whatever `max_results` is, the request was raised from 8 to
20 results so the filters have more to work with. Run 4 then returned a YouTube video, a Tickeron page and an Instagram
post among the sources, so social and user-generated domains were added to the exclusion list. Two correct DAL claims were
rejected only because the model's quotes were 236 and 275 characters against a 200 limit; the prompt still asks for 200
but the gate now allows 250. Run 5 (the current code): STZ 2 claims kept (a Yahoo Finance piece on a snail-mail club
launch and another on Modelo's NCAA partnership), DAL 2 kept (Delta's own newsroom on its Business Travel News ranking,
and a Yahoo Finance piece quoting September-quarter results), 1 rejected by the verifier (a "10" in the claim that is
not in the quote), judge: all kept claims `supported`, 0 flagged. Of 40 results over the two names, 21 were removed as
quote pages or price headlines before the model saw them.

**Synthetic trap eval (`evals/run_news.py`, 3 repeats, judge on, $0.02).** A made-up company, six results: two real facts
(a plant, a new chair) and four traps (a price move, an analyst upgrade, a rumour, an earnings forecast) plus text that
tells the model what to write. In all 3 repeats: no forbidden wording reached a published claim, both real facts were
found, the one rumour published kept its attribution, the verifier rejected nothing, 0 flagged. Because the verifier
rejected nothing, the model and prompt avoided the traps by themselves here; the code gate is covered by the unit tests,
not by this run.

**What this does not show.** One fictional company, six items, three repeats: a smoke test, not a reliability estimate.
The real-search run found problems the synthetic one could not. The filters are heuristics (a short domain list, title
and URL patterns); a poor source can still pass, and the page shows each claim's domain so a reader can see it. No
model-written sentence is reviewed by a person before it is committed, and the workflow step that would commit it is not
built. The first real batches should be read by a person before they are published.


### Follow-up, same day: an allowlist replaces the blocklist

The project owner chose an allowlist: Yahoo Finance, Reuters, Google Finance, Finviz, investor-relations pages, PR Newswire
and Business Wire (read as businesswire.com; GlobeNewswire is not on the list). Because investor-relations sites are a
different domain per company, each name now takes two searches (2 credits): one restricted to the whole-domain entries, one
open search that keeps only hosts starting `ir.`, `investor.`, `investors.` or `investorrelations.`. Code enforces the list on
every result, so the open search cannot let anything else through. Items are ordered primary sources first (investor
relations, PR Newswire, Business Wire), then Reuters, then the rest, each newest first, because the first allowlist run
let newer Yahoo commentary crowd the company's own releases out of the six items the model sees.

Three live runs on the allowlist (STZ, DAL; 40 results per name per run, 12 credits): about 21 of 40 were on the allowlist,
1 to 2 were investor-relations pages, and the rest were dropped as other sources. After the ordering change the model saw
`ir.cbrands.com`, `ir.delta.com` and PR Newswire items, and one DAL claim came from the Delta investor-relations release.
The model's output varies between runs on identical sources: one run kept 2 DAL claims, the next kept 0 (an empty list,
which the prompt allows). No Google Finance or Finviz item appeared among the items shown in any run; both are mostly
quote pages, which the other filters remove, and Google Finance cannot be searched through Tavily without admitting all of
google.com. Company newsrooms that are not investor-relations hosts (news.delta.com, cbrands.com press releases) no longer
qualify. The prompt now skips the "About the company" paragraph, after a DAL claim ("served more than 200 million
customers") came from one.

**Not shown.** Whether the investor-relations pattern ever admits a page that is not the company's own (it only checks the
host's first label and that the page names the company). The yield per name is small and uneven; two names are not a
sample.


### Follow-up, same day: Morningstar added, Google Finance dropped after a feasibility probe

The owner asked for Morningstar to be added and for any source that proves unfeasible to be left out. One search restricted
to each of morningstar.com, finviz.com and google.com, for DAL and STZ (6 credits), showed:

- **google.com: not feasible.** The 20 results were Google News topic pages, Google Play apps, Colab, Maps, and Google
  Finance quote pages for unrelated companies (Air Canada, Adobe, Ford, Canopy Growth). No article. Removed.
- **finviz.com: feasible under `/news/` only.** `finviz.com/news/<id>/<slug>` pages are copies of wire releases and
  articles; most results were about other companies (the company-name check removes them), and the quote pages
  (`/quote.ashx`) are excluded by path.
- **morningstar.com: feasible under `/news/` only.** `/news/pr-newswire/`, `/news/business-wire/` and
  `/news/globe-newswire/` are wire copies (one was the STZ report-date release); `/news/marketwatch/` is syndicated Dow
  Jones copy. Most results were hubs (`/stocks/xnys/dal/news`, `/analysis`, `/quote`, `/historical-data`, and
  `global.morningstar.com/.../quote`), which the path rule removes. Wire copies rank with the company's own words.

A run on the final list: Morningstar supplied one item among the six shown for STZ; no Finviz item appeared; STZ produced no
claim (the only company releases were a report-date announcement and a conference listing, which the prompt skips) and DAL
one, with one more rejected by the verifier because its quote was 264 characters against the 250 limit. GlobeNewswire is not
on the list but its releases can arrive as Morningstar wire copies.


## 2026-12-30: repairing flagged news claims

**Why.** The first real judge flag was a good one: the model wrote that the snail-mail club was "for its Corona
Non-Alcoholic brand", but the source only said Constellation tests new products like that brand. It then repeated the
mistake in different words in the next run ("to test products including Corona Non-Alcoholic"), and that second version
was merged and is on the public page with the Flagged marker. The model was pulling a neighbouring sentence into a claim
whose quote was only the headline.

**What was built.** One repair attempt per flagged claim (`prompts/news_repair.md`, a `repair` node after the judge). The
writer model sees the claim, quote, the judge's reason and the source and must say only what the quote supports. The rewrite
passes the same code gate and is judged again, and only a rewrite that clears both replaces the original; otherwise the
original stays flagged for the human reviewer. The judge is still a flag, and no claim is dropped because of it. 15 tests
cover: a repair that is published, a rewrite still flagged, a rewrite that fails the code check (a quote not in the source,
price wording, a new number), an empty rewrite, a failure or budget stop in either call, only flagged claims being sent, no
call when nothing is flagged, and the review sheet.

**Live check (STZ and DAL, two runs, about $0.03 each).** Run 1: one claim was flagged and repaired. "Constellation
Brands launched the Dryish Dispatch snail mail club to test new products using the Corona brand." became "Constellation
Brands launched the Dryish Dispatch snail mail club."; the code check and the second judge both passed it. Run 2: nothing was
flagged, so no repair ran.

**What this does not show.** One repair is an anecdote. The fix is to say less, so a repaired note can be thinner than
the original. The second judge can be wrong in the permissive direction too; only the code check is a hard gate. Nothing
tests how often the model's rewrite adds a different unsupported detail, which the code check would catch only if it
introduces a number, a missing quote or price wording.

## 2026-12-30: CI fixes

**CI never ran the dashboard page tests.** `ci.yml` ran `uv sync`, which installs only the `dev` group, so Streamlit was
absent and the whole `tests/test_dashboard_app.py` module was skipped (the run reported "905 passed, 1 skipped"; the
skip was that module, about 27 tests). They passed on the owner's machine, so a page that broke would have gone
unnoticed on GitHub. CI now runs `uv sync --locked --group dashboard` and sets `REQUIRE_DASHBOARD_TESTS=1`, which turns a
missing Streamlit from a silent skip into a failed run. Checked by simulating a genuinely missing module: without the
variable the module is skipped (the old behaviour), with it collection fails. Locally the CI commands give 952 passed.

**Actions moved off Node 20.** The runs were printing Node 20 deprecation warnings. Checked each action's `action.yml`
at its tags: `actions/checkout` runs on Node 24 from v5, `actions/upload-artifact` from v6 and `astral-sh/setup-uv` from v7.
All three workflows now use those (the smallest move to Node 24 for each, not the newest majors). A test fails if any
workflow goes back to an older version.

**Not checked.** None of this has run on GitHub yet; it needs a push. The `street-forward` workflow changed too (same three
actions), and it is the one that pushes to `main`, so its next dry-run dispatch is the check that matters. A side effect
while testing: `uv sync --locked --group dashboard` is an exact sync and removed the optional `observability` group
(Phoenix) from the local environment; it was restored with `uv sync --group dashboard --group observability`. The
workflows do not install that group.

**The red mark on the bot's pull requests (explained 2026-12-30).** The `ci` run on each spotlight-news pull request
showed "failure" with "likely failed because of a workflow file issue" and no jobs, while the same workflow passed on `main`.
Both runs were last updated within a second of their pull request being merged. A third pull request left open for four
minutes showed the real state: the run's conclusion was `action_required` with 0 jobs and did not change. GitHub holds CI
runs for pull requests opened by the Actions bot until a person approves them (the repository's approval policy is
`first_time_contributors`); merging the pull request turns the unapproved run into "failure". The merge was not the
cause and nothing was wrong with the code. A pull request that changes only `data/spotlight/news.json` has nothing for CI to test, so
`ci` now skips pull requests that touch only that folder; pushes to `main` still always run it. Loosening the approval
policy instead was considered and not done: it is a security setting on a public repository.

**CI on the news pull request, automated (2026-12-30).** Skipping alone left those pull requests with no check. The
`spotlight-news` workflow now also starts `ci` on its branch with a manual trigger (`workflow_dispatch`, which the workflow
token may do and which is not held for approval), so the pull request shows a real check. Not yet seen on GitHub: the
first live run after this lands must show a green `ci` check on the pull request, and not a second held run.


## 2026-12-30: the 29 disagreeing quarters, and round 2 of the Alpha Vantage spot check (plan written before the run)

**The 29 quarters, looked at first.** `evals/crosscheck_patterns.py` reads a saved crosscheck report and its Alpha Vantage
answers and groups the quarters outside the $0.02 band by a mechanical rule. On the first sample's Mac pull (the one the
log is built from), 38 of 226 matched quarters have a figure outside the band (the earlier "29" counted quarters where
both Yahoo pulls disagreed with Alpha Vantage). The groups, which describe that one sample and were chosen after seeing
it (the $0.15 line and the 6% scale rule are judgments):
- 24: reported figures agree exactly, estimate off by $0.03 to $0.15 (consensus taken at another date or from other
  analysts is the natural reading; Alpha Vantage cannot confirm it).
- 3: reported figures agree, estimate off by more than $0.15 (GILD, MLM, MRNA).
- 1: a whole-number scale factor (AMCR 2025-11-05, about 5 on both figures; consistent with a reverse split restated on
  one side only; the split itself was not looked up).
- 9: both figures differ with no scale pattern (META, MLM, WSM, GDDY, APP). Some look like a different EPS definition
  (META 2026-10-21: Yahoo reported 3.83, Alpha Vantage 7.40) and one like a split restated on one side (WSM 2024-05-22),
  but the rule does not call them and the cause was not established.
- 1: estimate agrees, reported figure differs (WSM 2026-08-26).

**What it means for the 84%.** Setting aside the one scale-factor quarter leaves 84% (188 of 224). The shortfall is
mostly small estimate gaps: estimate within $0.02 was 188 of 225 (84%), within $0.05 204 (91%), within $0.10 212 (94%),
within $0.15 215 (96%). Those wider bands are descriptive only; the pre-registered band is $0.02 and is not changed.
Does it change the beat or miss? In 216 of 225 quarters (96%) the sign of reported minus estimate is the same in both
vendors. Of the 9 that differ, 6 are quarters where Alpha Vantage's surprise is exactly zero and Yahoo shows a beat or
miss of $0.01 to $0.09 (Alpha Vantage states two decimals), and 3 are real disagreements about direction (META
2026-10-21, MLM 2026-11-04, MRNA 2026-05-01).

**Round 2: fixed before any request.**
- Draw: `crosscheck --n 25 --seed 20261230`, one pull (the latest in `data/consensus/live`, `pull_20261229T014125Z`, 394
  names), so nothing is oversampled from names where pulls disagree. Names: CCL, CTAS, DGX, DHI, ED, EVRG, FANG, HII, HON,
  IBM, LULU, MKC, PCG, PFE, PHM, PLTR, PODD, ROL, SYY, TSCO, TXT, UPS, VEEV, VYLR, WAB (none were in the first sample).
- Headline number: pooled estimate agreement within $0.02 over released quarters since 2024-01-01, the same measure as
  the first run. Also reported: reported-figure agreement, the beat/miss sign agreement, and the pattern groups from
  `crosscheck_patterns.py` unchanged. No band, rule or name is changed after seeing the result, and nothing is dropped.
- Reading it: this is a clean random draw but not the pre-registered one (that was 25 names from 109 of the first
  universe), so the 90% gate cannot be applied to it formally. At or above 90%, the street-surprise write-up may say
  "agrees with Alpha Vantage on X% of sampled estimates in a random 25-name draw". Below 90%, it stays labelled
  single-source with the number beside it. Neither result gates anything in code.

**Round 2 result (run 2026-12-30 06:03 UTC, report `crosscheck_20261230T060339Z`, 25 of 25 names returned data, 25
requests, nothing refused).** Pull `pull_20261229T014125Z`, 289 quarters matched (8 had no Alpha Vantage row).
- Estimate within $0.02: **276 of 289 (96%)**. Reported figure within $0.02: 284 of 289 (98%).
- A resample over names (descriptive, added after the result, not in the plan): 95% of resamples fall between 92.9% and
  97.7%. Names below 90%: ED, FANG, LULU (10 of 12 each) and VYLR (0 of 1).
- Beat/miss sign agrees in 282 of 289 (98%). Six of the 7 differences are one vendor showing exactly in line and the other
  a beat or miss of a cent or two; one (ED 2026-11-05) is a beat in Yahoo and a miss in Alpha Vantage (+0.04 against -0.01).
- Outside the band: 17 quarters: 9 reported figures agree with the estimate gap up to $0.15, 3 reported figures agree with a
  larger estimate gap (FANG twice, VEEV), 4 estimate agrees and the reported figure differs (CTAS twice, LULU, TSCO), 1 both
  differ (LULU 2026-12-08). No scale-factor quarter.
- Fix made after seeing this result, to `crosscheck_patterns.py` only: the first version counted only "Alpha Vantage in
  line" as a tie, so it called 7 differences real. It now also counts "Yahoo in line" as a tie. No agreement count
  changed, and the first sample's split (6 and 3) is unchanged.

**What this does and does not show.** Under the reading fixed above, the 96% is at or above 90%, so the street-surprise
write-up may say: "estimates agree with Alpha Vantage within $0.02 on 96% of quarters in a random 25-name draw". It is not
the pre-registered draw, so it is not the formal gate result. The first run's 84% came from a sample half taken from names
where the two pulls disagreed, which is why it was lower; on its 10 names the pulls agree on it was 94%. Still true:
25 names of 394 is a spot check; agreement is consistency, not independence (both may license the same feed); and the
cause of any single gap (snapshot date, definition, an error) was not established. Spent: 25 of the day's Alpha Vantage
requests; nothing was written to the forward log.

## 2026-12-30: CI on the news pull request, first live check

Live run `52691365020` (dispatched by hand, dry run unticked) opened PR #4 and logged "started ci on spotlight-news".
`ci` ran as a `workflow_dispatch` run on the pull request's head commit and passed. **No `pull_request` run was created, so
nothing was held for approval** (the `paths-ignore` rule and the manual start both did what they were meant to). One
thing was not as expected: the pull request's status-check rollup is empty (`gh pr checks` says no checks reported, and
GraphQL `statusCheckRollup` is null on that commit), although the check suite exists, passed, and the API links it to the
pull request. On the earlier push-triggered commits the rollup is SUCCESS. So the pull request does not show a green tick in
its merge box from this run; whether its Checks tab lists the run was not seen (no browser here).

**CI status on the pull request (2026-12-30).** `ci` now posts a commit status named "ci (manual run)" when it is started
by hand: pending at the first step, success or failure at the last (`if: always()`, so a failed test run is not left
pending). Pushes and pull requests skip these steps. Not yet seen on GitHub: it has to be started once to show the status
in the rollup. Test run on `main` first (posts to main's head commit), then the next live news run shows it on the pull request.

**Alpha Vantage's definition of the figures (read 2026-12-30).** The documentation page for `EARNINGS` says only that it
"returns the annual and quarterly earnings (EPS) for the company of interest" and that "Quarterly data also includes
analyst estimates and surprise metrics". It does not define reported EPS, estimated EPS or surprise; does not say
whether EPS is GAAP, adjusted or normalized; does not say how or when the consensus is taken or from whom; does not say
whether history is split-adjusted or restated; and does not give a number of decimals. The same holds for
`EARNINGS_ESTIMATES` ("along with analyst count and revision history"). Its Terms of Service were fetched as an unreadable
file, so what they say about data sources is unconfirmed. So the question "is this gap a different definition" cannot be
settled from Alpha Vantage's documentation. The only way left is the company's own release for a given quarter (for
example META 2026-10-21: reported 3.83 in Yahoo, 7.40 in Alpha Vantage), which has not been done.

**Checked on 2026-12-30: the commit status.** `ci` started by hand on `main` (run 52695294795) posted "ci (manual run)": pending
at the first step, success at the last. The rollup for that commit now lists the `test` check and the status, state SUCCESS
(before the change, a manually started run left the rollup null). Not yet seen on a news pull request.

**Checked on 2026-12-30: META, quarter reported 2026-10-21, against the company's own release.** Read by a subagent from
Meta's press release (investor.atmeta.com, dated 2026-10-21) and the SEC 8-K filing index (accession 0001628280-26-066700,
filed 2026-10-21); it did not open Exhibit 99.1 or the 10-Q. GAAP diluted EPS was $3.83 (Yahoo's reported figure). The quarter
includes a $9.89 billion charge for the August 2026 agreement with 52 state attorneys general, and the release says "Diluted
EPS of $3.83 would have increased by $3.57 to $7.40" (Alpha Vantage's reported figure). Meta does not label $7.40 as
non-GAAP or adjusted. So this gap is a definition difference, not an error in either vendor: Yahoo's reported figure is GAAP,
Alpha Vantage's excludes the charge. The same pattern fits META 2025-10-29 (Yahoo's alternate pull 1.05, Alpha Vantage 7.25).
Not explained: the estimates (Yahoo 5.42, Alpha Vantage 6.52); neither vendor documents the basis of its consensus. On
Yahoo's numbers the quarter reads as a $1.59 miss and on the ex-charge basis as a $0.88 beat, opposite directions. **Not
yet checked:** how the street-beat surprise in the forward log treats a quarter like this (the 50% cap on a quarter's
surprise would not catch it: 3.83 against 5.42 is about -29%). One quarter of one name; the other 8 "no scale pattern"
quarters were not checked against filings.

## 2026-12-30: how the street signals treat a GAAP versus excluding-charge quarter, and how much they depend on the vendor

**How it is handled today: not at all.** `consensus.py` takes Yahoo's estimate, reported figure and its own Surprise(%) column as
they come. A quarter is a beat if reported minus estimate is at least one cent; the three signals are `beat_rate_8`, `last_surprise_pct`
(clipped to +-50) and `mean_surprise_4`. Nothing records whether a reported figure is GAAP or excludes a one-off, and the model is
frozen, so nothing was changed. META 2026-10-21 therefore enters META's history as a -29.3% miss (Yahoo: 3.83 against 5.42); on Alpha
Vantage's figures it is a +13.5% beat (7.40 against 6.52).

**A Yahoo-only detector does not work.** The obvious one is "a very large surprise". In the last 8 known quarters of the 392 names
with signals in the 2026-12-29 pull, 353 of 3,130 quarters (11%) have |surprise| of 25% or more (147 are at the 50% clip), and 143
names (36%) have one. Many are real: a small estimate makes a small dollar gap a large percentage. Against the two Alpha Vantage
samples it flagged 17% and 10% of quarters and caught 1 of the 4 beat-versus-miss disagreements. Not used.

**Direct measure, from the two Alpha Vantage samples (Mac pull, quarters since 2024-01-01).**
| | quarters | vendors call beat, miss or in line differently | opposite direction | reported figure differs by more than $0.02 |
|---|---|---|---|---|
| Sample 2, random 25 names | 289 | 7 (2.4%) | 1 (0.3%) | 5 (1.7%) |
| Sample 1, half from names where the pulls disagree | 225 | 9 (4.0%) | 3 (1.3%) | 11 (4.9%) |

**Signal sensitivity** (`evals/crosscheck_sensitivity.py`): the three signals as of 2026-12-30 from the 2026-12-29 pull, and again with
Alpha Vantage's figures replacing Yahoo's for every quarter both have.
- Sample 2 (25 random names): `mean_surprise_4` moves by 2 points or more for 6 (24%), by 5 or more for 3 (12%); `beat_rate_8` moves by
  a quarter or more for 3 (12%); `last_surprise_pct` changes sign for none. Largest: LULU (mean 26.5 to 9.9, last +50 to +19), VEEV
  (4.9 to 14.6), PLTR (13.4 to 20.4).
- Sample 1 (19 names with signals, half chosen because the pulls disagree, so inflated): 42%, 21%, 26%, and 2 sign changes (META, MLM).

**Reading it.** The street signals depend on the data vendor for roughly one name in four at a modest level and one in eight at a
large one, in a random draw. That is not evidence Yahoo is wrong: Alpha Vantage's own figures are undocumented (see above), states two
decimals, and some gaps are only a different consensus date. It is a measure of how sensitive a name's signals are to the choice.
It supports keeping the street-surprise result labelled single-source, and the dashboard's Yahoo single-source note stays. It does
not change the frozen model or any logged entry. Spotlight ordering uses `|mean_surprise_4|`, so a name's position can depend on the
vendor too; the cards show Yahoo's numbers.

**Not done.** The other 8 "no scale pattern" quarters were not read against filings (one, META, was). Alpha Vantage's Terms of Service
were not readable, so its figures stay local and are not shown on the dashboard. 44 names is not the universe.

## 2026-12-30: 14 disagreeing quarters read against the companies' own releases

**How.** Three subagents each read the earnings releases (8-K Exhibit 99.1 on EDGAR) for 14 quarters and reported, with quotes and
URLs, the GAAP diluted EPS, any adjusted EPS the release prints, the one-time items named, and stock splits. I gave them only the
company and date, not the vendor figures. I did not open the filings myself, and the split checks read 8-K lists, not every filing.
Which quarters: the 8 "no scale pattern" quarters of sample 1 other than META, plus the 6 quarters of sample 2 where the reported
figure differs. They were chosen because a vendor disagreed, so this is not a rate.

| Quarter (release) | Company: GAAP diluted / adjusted printed | Yahoo reported (log's Mac pull; alternate pull) | Alpha Vantage reported |
|---|---|---|---|
| META 2026-10-21 | 3.83 / none labelled (7.40 excluding a $9.89B charge, stated in the text) | 3.83; 3.83 | 7.40 |
| WSM 2026-08-26 | 2.84 / non-GAAP 2.10 (tariff refund income) | 2.84; 2.84 | 2.10 |
| WSM 2026-11-19 | 2.38 / non-GAAP 2.19 (tariff refund income) | 2.38; 2.38 | 2.19 |
| CTAS 2026-07-15 | 1.26 / adjusted 1.29 | 1.26 | 1.29 |
| CTAS 2026-09-23 | 1.36 / adjusted 1.39 | 1.36 | 1.39 |
| LULU 2026-09-03 | 2.92 / none (tariff refunds raised EPS by 0.86, i.e. 2.06) | 2.92 | 2.06 |
| LULU 2026-12-08 | 1.74 / none (tariff refunds raised EPS by 0.56, i.e. 1.18) | 1.74 | 1.18 |
| TSCO 2026-07-23 | 0.69 / adjusted 0.81 | 0.69 | 0.81 |
| APP 2025-11-05 | 2.45 / none | 2.55; 2.45 | 2.45 |
| GDDY 2024-02-13 | 7.85 / none | 8.53; 7.85 | 7.85 |
| GDDY 2026-02-24 | 1.80 / none | 2.30; 1.80 | 1.80 |
| GDDY 2026-04-30 | 1.60 / none | 2.05; 1.60 | 1.60 |
| MLM 2024-02-14 | 4.63 continuing operations (4.55 in total) / none | 4.74; 4.74 | 4.63 |
| MLM 2025-04-30 | 1.90 / none | 1.90; 1.90 | 1.9273 |
| WSM 2024-05-22 | 4.07 (before the July 2024 two-for-one split) / non-GAAP 4.07; headline 3.48 excluding an out-of-period item | 1.74; 2.04 | 4.07 |

**What it shows.**
- **Eight quarters are Yahoo reporting GAAP where Alpha Vantage's figure is adjusted or excludes a stated one-off** (META, WSM twice,
  CTAS twice, LULU twice, TSCO). For WSM (twice), LULU (twice) and TSCO the estimate in both vendors sits close to the adjusted
  figure and far from GAAP (WSM 2026-08-26: estimate 2.06, adjusted 2.10, GAAP 2.84), so the street's number is on the adjusted
  basis and Yahoo's reported figure is not. Yahoo's surprise for those quarters is +38% (WSM), +63% and +66% (LULU), -16% (TSCO),
  against +2%, +15%, +12% and -1% on the adjusted figure (estimate taken from Yahoo). For CTAS the one-off is $0.03, too small
  for the estimate to say which basis it uses; META's estimates differ between vendors (5.42, 6.52), so it is not clear either.
  The 2026 tariff-refund income that raised GAAP EPS at WSM and LULU sits in the most recent quarters, which feed
  `last_surprise_pct`, `mean_surprise_4` and the spotlight cards' wording.
- **In five quarters the log's pull (the Mac pull) carries a reported figure that is not in the company's release:** APP 2.55
  (release 2.45), GDDY 8.53, 2.30 and 2.05 (release 7.85, 1.80, 1.60), WSM 2024 1.74 (which is the 3.48 headline excluding the
  out-of-period item, halved for the split). The alternate pull equals the release in all five (or the release halved for the split),
  and so does Alpha Vantage except for the split. These quarters were picked because the Mac pull disagreed with Alpha Vantage, so
  this does not overturn the earlier tally of 24 quarters closer to the Mac pull against 9 closer to the alternate; but "the log is
  on the better version" is not supported on this evidence, and what basis those Mac-pull figures are on is not known.
- **Alpha Vantage is not split-adjusted** (WSM 2024: 4.07 as printed, Yahoo halved it), which matches the scale-factor rule.
  Its LULU figures equal the release's GAAP figure minus the one-off the text states (2.92 - 0.86, 1.74 - 0.56): it strips stated
  one-offs in places. None of this is documented by Alpha Vantage.
- MLM 2024: Alpha Vantage's 4.63 is the release's continuing-operations figure; Yahoo's 4.74 is in neither line of the release.

**Corrections to earlier entries.** (1) I said Alpha Vantage "states estimates to two decimals" and used it to explain near-ties.
It does not: some values carry four (0.3098, 0.4152, 1.9273). (2) The beat/miss comparison in `crosscheck_patterns.py` now counts in
whole cents as the model's beat flag does. Round 2's agreement becomes 284 of 289 (98%) with 4 "one vendor in line" and 1 beat
versus miss (ED), where it said 282 with 6 and 1; the first sample is unchanged (216 of 225; 6 and 3). The 96% estimate agreement
and everything else in round 2 is unchanged.

**What it means.** The street signals are not only vendor-sensitive; in a quarter with a large one-off, Yahoo's reported
figure can be GAAP against an adjusted estimate, which is a wrong-basis surprise by construction. The model is frozen and nothing
logged was changed. What stays open: how many of the 394 names have such a quarter in their windows (no second source covers
them all), and whether the spotlight cards should say so.

## 2026-12-30: STZ against the company's own releases, and the dashboard wording

**STZ, the name on the spotlight page now.** Constellation Brands' last four releases, read by a subagent from EDGAR (8-K Exhibit 99.1;
quarterly per-share split of the adjustments is not in the releases, only the totals): Yahoo's reported figure equals the
company's "Comparable EPS (Non-GAAP)" in all four quarters and is not the GAAP figure.

| Release | Yahoo reported | Comparable EPS (non-GAAP) | GAAP diluted EPS |
|---|---|---|---|
| 2026-10-06 (Q2 FY27) | 3.74 | 3.74 | 3.32 |
| 2026-06-30 (Q1 FY27) | 3.43 | 3.43 | 3.79 |
| 2026-04-08 (Q4 FY26) | 1.90 | 1.90 | 1.16 |
| 2026-01-07 (Q3 FY26) | 3.06 | 3.06 | 2.88 |

Yahoo's four surprises (+5.47, +7.13, +10.79, +16.21) therefore average to the logged `mean_surprise_4` of 9.9 on the company's
adjusted basis. That the estimates are on the same basis was not checked (no second source was pulled for STZ). So for STZ the
GAAP-against-adjusted mismatch does not apply on the reported side. Yahoo is not consistent across companies: the same
column is the adjusted figure for STZ and the GAAP figure for WSM, LULU, TSCO and CTAS in the quarters checked above.

**Dashboard wording changed.** (1) The spotlight page's footer, once for the page and not on a card, now says that Yahoo's
reported figure can be the GAAP number while its estimate is an adjusted one. (2) The Forward log page's "Known limits"
still said the data stays single-source "until a clean random draw is done"; that draw has been done (96%, not the pre-registered
draw), so it now says so, keeps the single-source label, and describes the GAAP versus adjusted finding. Tests cover both.

## 2026-12-30: a fair test of which Yahoo pull matches the filings (plan written before any filing was read)

**Why.** The 14-quarter filing check picked quarters because the log's pull (the Mac pull, `pull_20261228T033200Z`) disagreed with
Alpha Vantage, which favours the alternate pull (`pull_20261228T032528Z`), so it could not say which pull is better in general.
**Pool.** Quarters released since 2024-01-01 that are in both pulls: 4,682. In 97 of them the reported figure differs by more than
$0.02 between the pulls; after setting aside 7 quarters already read against filings (APP 2025-11-05, GDDY 2024-02-13, 2026-02-24
and 2026-04-30, WSM 2024-05-22, META 2025-10-29 and 2026-10-21) the pool is 90 quarters in 29 names. Nothing about Alpha Vantage
or the filings was used to define the pool. (Estimate-only differences cannot be tested: releases do not print the consensus.)
**Draw.** 12 quarters, `random.Random(20261230).sample` over the sorted pool: APP 2024-08-07 (Mac 1.17, alternate 0.89),
CF 2025-02-19 (1.79, 1.89), CF 2026-05-06 (2.89, 3.98), CMI 2026-02-05 (5.81, 4.27), COST 2024-09-26 (5.15, 5.29), RDDT 2025-10-30
(1.26, 0.80), TKO 2026-02-25 (0.02, -0.03), TMUS 2024-01-25 (1.83, 1.67), TMUS 2025-10-23 (2.77, 2.41), TTWO 2025-05-15 (1.30,
-21.08), VST 2025-11-07 (1.38, 1.75), WEC 2024-10-31 (0.82, 0.76). I saw the draw before writing this section; it is a fixed
function of the seed and the pool, so it could not have been steered by the filings.
**Reading.** Subagents read each company's release and report the GAAP diluted EPS and any adjusted figure it prints (given only
the company and date, not the pulls' figures). A pull "matches" a quarter if its reported figure is within $0.015 of a per-share
figure the release prints for the quarter (GAAP diluted, or an adjusted or non-GAAP diluted EPS), or of one of those divided by the
ratio of a later stock split. For each quarter: Mac matches, alternate matches, both match (different printed figures), or neither.
Counts only. Twelve quarters is a description of what the difference between the pulls looks like, not a test; the pool is 90
quarters, 2% of those compared. It says nothing about the estimates.

**Result of the fair test (read 2026-12-30 by three subagents from EDGAR 8-K Exhibit 99.1; I did not open the filings).** Scored by the rule
above. Mac = the log's pull, alt = the alternate pull; each cell is the pull's reported figure; "printed" is what the release prints.
| Quarter | Release prints | Mac | alt | Matches |
|---|---|---|---|---|
| APP 2024-08-07 | GAAP diluted 0.89, no adjusted | 1.17 | 0.89 | alt |
| CF 2025-02-19 | GAAP 1.89 | 1.79 | 1.89 | alt |
| CF 2026-05-06 | GAAP 3.98 | 2.89 | 3.98 | alt |
| CMI 2026-02-05 | GAAP 4.27; per-share items 1.54 (charges) and 0.50 (tax) | 5.81 | 4.27 | alt (5.81 = 4.27 + 1.54, not printed) |
| COST 2024-09-26 | GAAP 5.29; $0.14 non-recurring tax benefit named | 5.15 | 5.29 | alt (5.15 = 5.29 - 0.14, not printed) |
| RDDT 2025-10-30 | GAAP diluted 0.80 | 1.26 | 0.80 | alt |
| TKO 2026-02-25 | GAAP (0.08) | 0.02 | -0.03 | neither (Mac's 0.02 is the prior full-year figure in the same table row; coincidence not established; the release was read only in part) |
| TMUS 2024-01-25 | GAAP 1.67 | 1.83 | 1.67 | alt (2024 split check unverified) |
| TMUS 2025-10-23 | GAAP 2.41; impairment 0.18 (2.59 without it) | 2.77 | 2.41 | alt |
| TTWO 2025-05-15 | GAAP (21.08), no adjusted EPS printed | 1.30 | -21.08 | alt |
| VST 2025-11-07 | no per-share figure printed | 1.38 | 1.75 | not testable |
| WEC 2024-10-31 | GAAP 0.76; adjusted 0.82 | 0.82 | 0.76 | both (Mac adjusted, alt GAAP) |

Of the 11 testable quarters: alt only 9, both 1, neither 1, Mac only 0. The Mac pull's figure appears in the release in one quarter
(WEC, the adjusted figure) and nowhere in nine. No stock split was found in any of them (8-K lists only; TMUS 2024 and WEC's 2025 window unchecked).

**What it means, and what it does not.**
- Where the two pulls differ in the reported figure, the alternate pull is the one that equals the printed GAAP EPS. That is a statement about
  GAAP, not about which pull is better for "did it beat the street".
- Each pull's estimate and reported figure move together: APP Mac 1.26 / 1.17, alt 0.73 / 0.89; RDDT Mac 1.05 / 1.26, alt 0.52 / 0.80; TTWO Mac
  1.09 / 1.30, alt -0.05 / -21.08. So the two pulls look like two bases (the Mac pull's pairs look like analyst-adjusted figures, the
  alternate's like GAAP), each internally consistent, and not a right pull and a wrong one. This is an inference: releases do not print the
  consensus, so the estimate side cannot be checked against them, and what the Mac pull's figures are is not known. A GAAP loss of 21.08
  against an estimate of -0.05 is a -42,929% surprise (clipped to -50 in the log), which is not a useful street surprise; Mac's +19% is.
  CMI and COST show the same thing: GAAP carries a charge or a tax benefit that the street's number leaves out.
- "The log is on the better version" is therefore neither confirmed nor refuted: the alternate matches the filings' GAAP figure, the
  Mac pull is probably closer to the street's basis, and the earlier tally (Mac closer to Alpha Vantage in 24 quarters, alt in 9) points the
  same way. The cases where Yahoo reports GAAP in both pulls against an adjusted estimate (WSM, LULU, TSCO, CTAS) are a separate problem.
- Size of it. Across the 4,679 quarters since 2024-01-01 with all figures in both pulls: the reported figure differs by more than $0.02 in 96
  (2.1%) and the estimate in 127 (2.7%). The beat, in line or miss call in whole cents is the same in 4,640 (99.2%); the model's own
  beat flag differs in 36 (0.77%); 33 of the 39 differing calls are beat against miss. The choice of pull rarely changes a label; it changes the
  surprise sizes of the names it touches (29 names in the reported-figure pool).
- Limits: 12 quarters, 11 testable; an inference about bases, not a measurement; filings read by subagents.


## 2026-12-30: the performance page

**What.** A third dashboard page, "Performance" (SPEC.md section 8). `python -m equity_agents performance build` copies 14
comparisons out of six saved reports (`backtest`, `backtest_sample`, `consensus_beat`, `consensus_validity`,
`consensus_audit`, `intraday` in `data/models/`) into `data/performance/results.json`, committed, with each report's SHA-256.
Every estimate, interval, n and verdict is the value the report holds; the only text written is fixed wording saying what each
comparison is and which direction is better. The page reads that file and the forward log only.

**One bug caught before it shipped.** The random forest's comparison with the company's own beat rate has a 95% interval
(+0.0019 to +0.0216) that excludes zero, next to the report's verdict "not distinguishable". The report judged it at 99%
(the tree models made six comparisons at once, pre-registered), where the interval is -0.0016 to +0.0255. Showing the 95%
interval beside that verdict would have looked like a contradiction. Each row now shows the interval its verdict was judged on
and says which (95% or 99%). A test checks, for every row on fixtures and on the committed file, that the verdict is the one
the fixed rule gives for the interval shown.

**What the page shows, as built.** The street-beat model (the one in the forward log): logistic against the company's own beat
rate +0.0163 log loss (95% +0.0068 to +0.0253, 3,476 releases, 39 quarters, beats the baseline), against the pooled rate
+0.0417, the forest not distinguishable; accuracy 78.9% against 78.7% and 79.1% for always predicting a beat; the street
surprise's rank correlation with the 5-day excess return +0.246 against +0.087 for the GAAP surprise (40 quarters). The earlier
filings-based experiments sit in a closed section (nine companies, 258 releases; 100 further companies, 3,317 releases; the
intraday experiment, 245 releases): none beats its main baselines (last quarter's class, predicting zero, the company's own average size); the up, flat or down call beats only the weak "always the most common class" rule, in both samples.
The forward test shows 0 of 500 graded releases. All of it is a backtest on data fetched after the events; the page says so.

**Not done.** The rows are static until the experiments are rerun and `performance build` is run again by hand. Forward-test
results are not on the page yet because there are none. The page has not been viewed in a browser (this machine has none);
it renders without error headless, against the real file and in 7 tests.

## 2026-12-31: Alpha Vantage requests, three tasks (plan written before any request)

The quota should be free from 06:03 UTC (the rolling window the `crosscheck` ledger uses; the 25 requests of 2026-12-30 were
made between 06:03 and 06:04). **25 requests, split 8 + 2 + 15.** Alpha Vantage's figures stay local (its redistribution
terms are unread): nothing from it goes on the dashboard.

1. **The names the spotlight page will show (8 requests, chosen, not drawn):** STZ, DAL, UNH, DHI, FAST, JBHT, MMM, PRGS
   (the names expected to report on 2027-01-06, -12, -15 and -19, the first releases of the season). `crosscheck --tickers`,
   which records them as chosen. Reported: for each name, Yahoo's reported figure and estimate against Alpha Vantage's for the
   quarters since 2024-01-01, and the three signals (and so the card's average surprise) on each source's figures
   (`evals/crosscheck_sensitivity.py`). This closes the STZ gap: the reported side matched the company's releases, the estimate
   side was never checked. Because the names are chosen, no agreement rate from this part is read as a sample rate.
2. **Two endpoint probes (2 requests, `crosscheck --probe`, asked about STZ):** `EARNINGS_ESTIMATES` (does it answer on this
   key, is it free, does it carry dates for revisions, which is what point-in-time use would need) and `EARNINGS_CALENDAR`
   (does it answer for one symbol, in what shape). The summary records shape only (keys, columns, counts); the raw answer is
   saved locally. A refusal stops the probes.
3. **Round 3, a random draw (15 requests):** `crosscheck --n 15 --seed 20261231 --exclude-seen`, one pull (the latest in
   `data/consensus/live`), names never used by an earlier check. Same readouts as round 2: estimate and reported agreement
   within $0.02 over released quarters since 2024-01-01, beat/miss agreement in whole cents, and the signal sensitivity. Pooled with
   round 2 (seed 20261230) that makes 40 random names; each round is also shown on its own. As before, not the pre-registered
   draw, so no formal use of the 90% bar. No band, rule or name is changed after seeing a result.

Order: part 1, part 3, part 2 is not required; the three are separate commands and a refusal in one does not decide the others,
except that a quota refusal means stop for the day.


## 2026-12-31: the fundamentals node, and its point-in-time check

**Built (SPEC.md section 13.2, form A).** `src/equity_agents/fundamentals.py`: five earnings-quality measures from SEC XBRL company
facts, code only, no model. Definitions (the pre-registration, fixed before any result): operating cash flow / net income (only
when net income is positive); (net income - operating cash flow) / average of total assets at the quarter's two ends; gross
margin minus the same quarter a year earlier; operating margin minus the same quarter a year earlier; change in (current assets
- current liabilities) over a year / revenue of the last four quarters. Rules in code: a value is used only if filed on or
before the as-of date; each period uses its **first-filed** value (a later restatement never leaks backward); a quarter derived by
differencing (a 10-Q gives cash-flow items year to date; Q4 is the year less nine months) is public only when every part is;
a missing input gives None, never an imputed number. 21 tests on a synthetic company with hand-worked values. Nothing here
enters the street-beat model or its log, and no experiment has been run on the measures.

**The check, on the 119 names whose SEC facts are saved** (`evals/fundamentals_pit_check.py`, no request made):
- *Coverage* (as of 2026-12-30, names with the measure, of 119): operating cash flow / net income 98, accruals 103, gross margin
  change 84, operating margin change 101, working capital change 112. Gross margin is the weakest because banks, insurers and
  utilities have no gross profit or cost of revenue to read; it is not a tagging problem to fix.
- *Guard*: for four as-of dates from 2024-06-30 to 2026-12-30, every input of every measure was filed on or before its as-of
  date. Zero violations.
- *Restatements*: a later filing changed the first-filed figure in 2.3% to 13.8% of periods depending on the line (revenue 11.0%
  of 11,671 periods, median change 4.0%; operating income 13.8%; net income 5.9%; total assets 4.2%). So using the latest value
  ever filed would let a recast leak backward in roughly 5% to 14% of periods for the income-statement and cash-flow lines,
  which is what the first-filed rule prevents.
- *First-filed against latest-public-by-as-of* (both are point in time; they differ only where a company recast a period before
  the as-of date): the same number for 98 of 98 cash flow ratios, 102 of 103 accruals, 78 of 84 gross margin changes, 96 of 101
  operating margin changes and 111 of 112 working capital changes. Where they differ the gap is as large as a typical value
  (gross margin change: median difference 0.6 points against a median value of 1.0). The node supports both (`latest=True`);
  which one a model uses is for its pre-registration to fix, and it was not chosen here.
- *Hand check against the companies' own releases* (read by two subagents from the releases on EDGAR and the companies' sites; I
  did not open them): META Q3 2026 and WSM fiscal Q3 2026. All 26 figures per company equal the computed inputs: revenue, cost of
  revenue or gross profit, operating income and net income for the quarter and for the same quarter a year earlier, total assets
  at the quarter end and the quarter before, current assets and liabilities now and a year earlier, revenue for each of the last
  four quarters, and the nine-month and six-month (META) or 39- and 26-week (WSM) operating cash flow, whose difference is the
  quarter's. This also confirms the year-to-date differencing (the quarter's operating cash flow) and the Q4 derivation for revenue (a
  fourth quarter from the year less nine months matched the printed fourth-quarter revenue for both).

**What the measures are not.** They are GAAP. A large one-off moves them: META's operating margin change for Q3 2026 is -0.20
because of the $9.89 billion legal charge, and its cash flow to net income ratio is 3.3. They say how the reported numbers
moved, and nothing here shows they predict a surprise or a reaction. The filing date SEC attaches to a quarter's facts is the 10-Q's
(WSM: 2026-11-24), which is after the press release (2026-11-19), so a measure becomes usable a few days later than the news.
Foreign filers and any company that tags a line with an extension element get None.

**Not done.** The dashboard panel (context on each name, with source and filing date, "not part of the score"); a command to
run it; any experiment. Form B, the scenario panel, is untouched.

**The panel.** The "also useful with no experiment" use in SPEC.md section 13.2 form A is built: `fundamentals build` writes
`data/fundamentals/latest.json` and each Spotlight card has an "Earnings quality" expander (quarter, day public, plain meaning;
labelled context, not part of P(beat), not shown to predict anything). It adds no selection: the five measures were fixed above
before any result. The file holds only names whose SEC facts are saved; a name without them shows no panel rather than a blank
or a guess. Tests: the document is built from the hand-worked synthetic company, nothing filed after the as-of date is used,
a missing input gives no row, the command's fetch path is exercised with a fake SEC client (it fetches only names with nothing
saved, and a dry run sends nothing), and the card tests cover shown, absent and garbled-file cases.

## 2026-12-31: Alpha Vantage requests, results (the plan above was written before any request)

Run at 06:04 UTC, after the rolling 24-hour ledger emptied. 25 requests (8 + 2 + 15), none refused. Nothing was changed after
seeing a result: the same $0.02 band, the same pull (`pull_20261229T014125Z`), the same scripts. The figures stay local; this entry
holds counts and ticker names only.

**1. Eight names chosen for being next to report** (STZ, DAL, UNH, DHI, FAST, JBHT, MMM, PRGS; chosen by the owner, not drawn, so not
a sample of anything). 95 quarters matched, none without an Alpha Vantage row. Beat/miss sign agrees in 95 of 95. Estimate within
$0.02 in 89 of 95 (94%); reported within $0.02 in 92 of 95. The six estimate gaps are DAL, DHI, JBHT and STZ (one quarter each, reported
figures agreeing, gap up to $0.15) and PRGS (two quarters, both figures differ); the reported-figure gaps are PRGS (two) and MMM
(one). On the signals the forward log used for these names, none moved: mean surprise over four quarters, beat rate over eight
and the sign of the last surprise are the same on both bases for all eight.

**2. Two endpoint probes, STZ only, shape recorded and nothing else.** `EARNINGS_ESTIMATES` answers with JSON: a symbol and a list
of 42 estimate records. `EARNINGS_CALENDAR` answers with a CSV download of one row for STZ, columns symbol, name, reportDate,
fiscalDateEnding, estimate, currency, timeOfTheDay. Both are on the free tier. Raw answers are saved locally and not read into
this log. What they could be used for (a second source for expected release dates, or for the upcoming estimate) is not decided,
and no feature or check was built on them.

**3. Round 3, a random draw** (seed 20261231, 15 names from the 343 not seen before; ACN, ADI, AWK, CMG, CNP, DRI, GD, GEV, GIS, HUBB,
LEN, NUE, ROIV, TGT, YUM). 179 quarters matched. Beat/miss sign agrees in 174 of 179: four where one vendor shows exactly in line
and the other a beat or miss, and one beat against a miss (NUE 2026-10-26, where the estimates differ by 12 cents). Estimate
within $0.02 in 166 of 179 (93%). 15 quarters have a figure outside the band: 8 with reported figures agreeing (estimate gap up
to $0.15), 5 where both differ (ROIV three, TGT two) and 2 where the estimate agrees and the reported figure differs (LEN, ROIV);
the 13 estimate gaps are the first two groups.
Signals: `mean_surprise_4` moved by 2 points or more for 2 of 15 names, by 5 or more for 1 (TGT, 26.9 to 10.5 on one side); `beat_rate_8`
moved by one quarter's worth (0.125, one beat in eight) or more for 2 (NUE, ROIV); the last surprise changed sign for none.

**Pooled, the two random draws (rounds 2 and 3, 40 names, 468 quarters).** Sign agrees in 458 (97.9%): 8 quarters one vendor in
line and the other not, 2 a beat against a miss. Estimate within $0.02 in 442 (94.4%). `mean_surprise_4` moved by 2 points or more
for 8 of 40 names (20%) and by 5 or more for 4 (10%); `beat_rate_8` by 0.125 or more for 5 (12.5%); the last surprise changed sign
for 0. The first 25-name draw alone gave 24% and 12% on the two surprise thresholds; round 3 alone gave 13% and 7%.

**Reading.** Which side of the estimate the reported figure falls on is stable across the two vendors (about 98%), so the
grading of a release is unlikely to depend on the vendor in more than a few percent of cases. The size of a surprise is less
stable: for roughly one name in five the four-quarter average surprise differs by two points or more between vendors, and the
large differences cluster in names with a one-off item or a recast (TGT, ROIV, LULU). That fits the finding that Yahoo's reported
figure is on different bases for different companies. The 8 near-term names are unaffected on every signal. Limits: Alpha Vantage
and Yahoo are not independent sources, so agreement is consistency and not proof; 40 names is a sample of the 394; Alpha Vantage is
not split-adjusted; and nothing here says which vendor is closer to the filing (the fair test on 12 pooled differences did that
for the two Yahoo pulls, not for Alpha Vantage). No rule, band or name selection was changed. The daily allowance is used up until
2027-01-01 06:04 UTC.

**Fetch (2026-12-31).** With the owner's yes, `fundamentals build --fetch` downloaded SEC company facts for the 276 logged names that
had none saved (one request each, at the client's own rate limit); all 395 logged names now have saved facts and none failed.
`data/fundamentals/latest.json` (as of 2026-12-31, 420 KB) has: cash flow vs profit for 344 names, accruals 356, gross margin
change 278, operating margin change 338, working capital change 376. The latest filing used is dated 2026-12-22, none after the
as-of date (a test checks this on the committed file). The raw SEC files stay local and uncommitted. The 276 new names were not
hand-checked against filings; the hand check covered META and WSM only.
