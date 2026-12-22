# Forward-test log

Append-only record of (timestamp, stock, score, rank) written at the moment each score is produced. Rows are graded
only after the outcome exists, and never edited. This directory is committed on purpose: its git history is the audit
trail that the scores were not backfilled. See SPEC.md section 7.
