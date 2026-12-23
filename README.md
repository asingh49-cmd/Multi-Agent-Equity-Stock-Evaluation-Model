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

## Observability (optional)

Every graph node and every LLM call is recorded as an OpenTelemetry span with OpenInference attribute names, so
[Arize Phoenix](https://github.com/Arize-ai/phoenix) shows the run as a trace: which node ran, how many tokens and how
many dollars each model call cost, and agent-quality outcomes on the run span (claims verified, rejected, repaired,
stable across runs). Without an exporter configured the spans are no-ops, so tests and normal use are unaffected.

```bash
uv sync --group observability                                   # installs Phoenix (not needed for tests)
PHOENIX_WORKING_DIR=data/phoenix PHOENIX_TELEMETRY_ENABLED=false \
  uv run --group observability python -m phoenix.server.main serve    # UI at http://localhost:6006
```

In code, call `setup_tracing("equity-agents")` once, wrap the client as `TracedClient(BudgetedClient(...))`, and invoke
a graph with `run_traced_brief(graph, state, guard=guard)`. Traces stay on your machine (the Phoenix database lives
under the gitignored `data/` directory). They contain the prompt and output, which here are public filings; set
`TRACE_CONTENT=0` to record only metadata.

