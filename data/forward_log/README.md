# Forward-test log

Append-only record of (timestamp, stock, score, rank) written at the moment each score is produced. Rows are graded
only after the outcome exists, and never edited. This directory is committed on purpose: its git history is the audit
trail that the scores were not backfilled. See SPEC.md section 7.

## Second chain: street beat

`street_log.jsonl` and `street_grades.jsonl` are a separate hash chain for the street-beat forward log (see
`docs/eval_log.md`, 2026-12-27). `street_model.json` is the fixed model, fitted once and never refit. Entries hold a hash
of the analyst estimate rather than the number. Same rules as above: append-only, graded only after the outcome exists.

Only the `street-forward` GitHub workflow writes the street-beat chain. Run `streetforward` locally with `--dry-run` only:
Yahoo's figures differed between a runner and a Mac once and agreed later (cause unknown, see the 2026-12-27 correction in `docs/eval_log.md`), so one writer keeps pulls comparable.

Each workflow run keeps its raw Yahoo pulls as an artifact for 90 days. The log step refuses to write if more than 2% of
names have revised history (signals moved with no new quarter); entries written after an accepted revision carry
`revised_history: true`. The 2% is a judgment made without a measured base rate, to be reviewed after several weeks
of runs; the reasoning is in `docs/eval_log.md`, 2026-12-27, "keeping the street-beat log consistent".

Grading replays each ungraded entry against today's pull, as of the moment it was logged. If more than 2% of entries no
longer reproduce, nothing is graded; below that, the entries that do not reproduce are held for a later pull. Each grade
records `pull_sha256` and `replay_matches`.

When a pull trips either guard (more than 2% of names or entries no longer match the log), the command waits 120 seconds
and pulls again, up to 3 pulls in all (`--pull-attempts`, `--pull-wait`). Only if every pull trips the guard does the
step fail, and its message lists how many names or entries mismatched on each. Every attempt's raw pull is saved and
uploaded with the artifact. A blocked pull (empty tables) is not retried, and `--accept-revisions` means one attempt.
The grade step prints a `replay check: N of M ungraded entries reproduce` line on every run.
