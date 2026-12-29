# Evals

Live evaluation drivers for the two agents, the hand-labeled gold files they score against, and the cleaned filing text
they run on. They call Gemini, so they need `GEMINI_API_KEY` and the `MODEL_*` ids in `.env` and they spend money: each
driver prints its cost and stops at `--cap`. The offline checks on this folder (`tests/test_evals.py`) need no key.

Run from the repository root:

```bash
uv run python evals/run_brief.py    [--repeats 3] [--cap 1.5]    # gold-fact recall, Progress Software 8-K
uv run python evals/run_headline.py [--repeats 3] [--cap 2]      # do headline table figures reach a claim (SK hynix, Progress)
uv run python evals/run_judge.py    [--models a,b] [--cap 1]     # does the faithfulness judge catch flawed claims
uv run python evals/run_diff.py     [--repeats 3] [--judge] [--cap 1]   # Netflix risk-factor changes described
uv run python evals/run_news.py     [--repeats 3] [--judge] [--cap 0.5] # news agent on synthetic results with traps
```

Raw output of each run goes to `data/evals/` (gitignored). Dated results and what they do and do not show are in
[`docs/eval_log.md`](../docs/eval_log.md); this file does not repeat numbers.

## Fixtures

`fixtures/` holds the cleaned text of six filings, each with its source URL, SEC acceptance time, retrieval time and a
SHA-256 of the text in `fixtures/manifest.json`. The drivers refuse to run if a file does not match its hash. The text is
pinned because EDGAR documents are re-cleaned whenever `textclean.py` improves, and an eval has to score the same text
every time.

| Fixture | Filing |
|---|---|
| `prgs_8k_q4_2026` | Progress Software 8-K, Exhibit 99.1, preliminary Q4 2026 results |
| `nflx_8k_q3_2026` | Netflix 8-K, Exhibit 99.1, Q3 2026 results |
| `spot_6k_q3_2026` | Spotify 6-K, Q3 2026 results |
| `skhy_6k_q3_2026` | SK hynix 6-K, preliminary Q3 2026 results |
| `nflx_10k_fy2025`, `nflx_10k_fy2024` | Netflix annual reports (gzipped) |

These are public SEC filings. `pin_fixtures.py` rewrites them from the local raw store (`data/raw`) and never overwrites an
existing fixture without `--refresh`. If a fixture changes, re-check every gold quote that cites it.

## Gold files and their limits

| File | What it labels |
|---|---|
| `gold/prgs_brief.json` | 10 facts a good Progress brief must contain (numbers and keywords) |
| `gold/headline_figures.json` | headline figures that must reach a verified claim (SK hynix revenue and profit rows, Progress EPS) |
| `gold/judge_labeled.json` | 23 filing-brief claims, 7 flawed and 16 faithful |
| `gold/diff_judge_labeled.json` | 8 risk-diff claims, 4 real and 4 with a planted flaw |

**The labels were written by the project's author after reading the filings. They are not independent, the sets are
small, and the flawed items are easy cases, several planted by editing a real claim.** The label lists for the table
coverage step were written after seeing which rows the model missed, so a pass shows those misses are fixed, not that the
step generalizes. Treat every number these drivers print as a regression check and a sanity check, not a measured
accuracy. Gold quotes are checked against the pinned text in the offline tests, so a stale label fails loudly rather than
scoring as a miss.
