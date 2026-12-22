# Multi-Agent Equity Stock Evaluation Model

A research-prioritization tool for equities. LLM agents turn SEC filings and alternative data into structured,
timestamped features, each claim backed by a source link and a quote that is verified in code. A transparent model ranks
a small universe of stocks, and an interactive dashboard shows the ranking, the evidence behind each row, and how the
model has performed.

> **Status: planning.** Nothing here has been built or evaluated yet. See [SPEC.md](SPEC.md) for the design and
> build order. No performance numbers are reported until a backtest or forward test has produced them.

**This is research prioritization, not investment advice.** It makes no buy or sell recommendations.

## Design priorities

1. **Evaluation honesty:** point-in-time data, walk-forward splits, a committed forward-test log, and sample sizes
   stated with every result.
2. **Traceability:** every sourced claim cites its filing or article and includes an exact quote that code checks
   against the stored source text.

## Development

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                  # create the environment
cp .env.example .env     # then fill in your keys; .env is gitignored
uv run pytest            # run the tests
uv run ruff check .      # lint
```
