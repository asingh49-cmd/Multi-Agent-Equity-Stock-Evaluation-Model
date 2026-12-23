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
