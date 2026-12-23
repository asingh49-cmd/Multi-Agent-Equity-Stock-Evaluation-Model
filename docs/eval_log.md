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
