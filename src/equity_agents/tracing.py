"""Tracing for the agent graph (SPEC.md section 4), built on OpenTelemetry with OpenInference attribute names so Arize
Phoenix renders the spans natively.

The core depends only on ``opentelemetry-api``. With no exporter configured every span is a no-op, so tests, offline use
and installs without Phoenix behave exactly as before. ``setup_tracing`` (which needs the optional ``observability``
dependency group) points the spans at a Phoenix server.

Privacy: traces carry the prompt and the model output, which for this project are public filings. Set
``TRACE_CONTENT=0`` to record only metadata (model, tokens, cost, counts).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from equity_agents.llm import LLMClient, LLMResult
from equity_agents.pricing import UnknownModelPrice, cost_usd, price_is_unverified

TRACER_NAME = "equity_agents"
CONTENT_LIMIT = 4000
DEFAULT_ENDPOINT = "http://localhost:6006/v1/traces"

SPAN_KIND = "openinference.span.kind"


def tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


def content_enabled() -> bool:
    return os.environ.get("TRACE_CONTENT", "1").strip() != "0"


def _clip(text: str, limit: int = CONTENT_LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more characters]"


def setup_tracing(project_name: str = "equity-agents", endpoint: str | None = None):
    """Send spans to a Phoenix server. Needs ``uv sync --group observability``. Returns the tracer provider."""
    try:
        from phoenix.otel import register
    except ImportError as exc:  # pragma: no cover - exercised only without the optional group
        raise RuntimeError("tracing export needs the observability group: uv sync --group observability") from exc
    target = endpoint or os.environ.get("PHOENIX_TRACES_ENDPOINT") or DEFAULT_ENDPOINT
    # batch=False exports each span as it ends, so a short script does not exit with spans still queued.
    return register(project_name=project_name, endpoint=target, batch=False, auto_instrument=False, verbose=False)


def _same_model(asked: str, served: str) -> bool:
    """The API may report a dated or versioned id (``gemini-x-001``); that is still the model we asked for."""
    return served == asked or served.startswith(asked + "-")


class TracedClient:
    """Wraps any ``LLMClient`` and records one LLM span per call. Put it outside the budget wrapper so a refused call
    is recorded as an error span too."""

    def __init__(self, inner: LLMClient):
        self.inner = inner

    def generate_json(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        schema: dict,
        max_output_tokens: int = 8192,
        thinking: str | None = None,
    ) -> LLMResult:
        with tracer().start_as_current_span("llm.generate_json") as span:
            span.set_attribute(SPAN_KIND, "LLM")
            span.set_attribute("llm.model_name", model)
            span.set_attribute("llm.provider", "google")
            span.set_attribute("llm.max_output_tokens", max_output_tokens)
            span.set_attribute("llm.thinking_level", thinking or "default")
            if content_enabled():
                span.set_attribute("input.value", _clip(prompt))
                span.set_attribute("llm.system", _clip(system, 1000))
            try:
                result = self.inner.generate_json(
                    model=model,
                    system=system,
                    prompt=prompt,
                    schema=schema,
                    max_output_tokens=max_output_tokens,
                    thinking=thinking,
                )
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, f"{type(exc).__name__}: {exc}"))
                raise
            u = result.usage
            span.set_attribute("llm.token_count.prompt", u.input_tokens)
            span.set_attribute("llm.token_count.completion", u.output_tokens)
            span.set_attribute("llm.token_count.total", u.input_tokens + u.output_tokens)
            if result.served_model:
                span.set_attribute("llm.served_model", result.served_model)
                span.set_attribute("llm.served_model_differs", not _same_model(model, result.served_model))
            try:
                span.set_attribute("llm.cost_usd", cost_usd(model, u.input_tokens, u.output_tokens))
                span.set_attribute("llm.price_unverified", price_is_unverified(model))
            except UnknownModelPrice:
                pass
            if content_enabled():
                span.set_attribute("output.value", _clip(result.text))
                span.set_attribute("output.mime_type", "application/json")
            return result


def traced_node(name: str, fn: Callable[[Any], dict], summarize: Callable[[Any, dict], dict] | None = None):
    """Wrap a graph node so it runs inside a CHAIN span named ``node.<name>``.

    ``summarize(state, update)`` may return small scalar attributes (counts, not content) to attach to the span.
    """

    def wrapper(state):
        with tracer().start_as_current_span(f"node.{name}") as span:
            span.set_attribute(SPAN_KIND, "CHAIN")
            span.set_attribute("graph.node", name)
            update = fn(state)
            if summarize is not None:
                for key, value in summarize(state, update).items():
                    span.set_attribute(key, value)
            return update

    wrapper.__name__ = f"traced_{name}"
    return wrapper


@contextmanager
def run_span(name: str, **attributes: Any):
    """Root span for a whole run. Yields the span so the caller can attach outcome attributes."""
    with tracer().start_as_current_span(name) as span:
        span.set_attribute(SPAN_KIND, "AGENT")
        for k, v in attributes.items():
            span.set_attribute(k, v)
        yield span


def brief_outcome_attributes(brief: dict) -> dict:
    """Agent-quality outcomes from a finished brief, as scalar span attributes (SPEC.md: measuring agent outcomes)."""
    stab = brief.get("stability") or {}
    g = brief.get("guidance") or {}
    attrs: dict[str, Any] = {
        "brief.claims_verified": len(brief.get("claims", [])),
        "brief.rejected_first_pass": len(brief.get("rejected_first_pass", [])),
        "brief.rejected_final": len(brief.get("rejected", [])),
        "brief.repair_used": bool(brief.get("repair_used")),
        "brief.stopped_on_budget": bool(brief.get("stopped_on_budget")),
        "brief.errors": len(brief.get("errors", [])),
        "brief.runs": stab.get("runs") or 0,
        "brief.sourced_claims": stab.get("sourced_claims") or 0,
        "brief.in_every_run": stab.get("in_every_run") or 0,
        "brief.guidance_direction": str(g.get("direction", "")),
        "brief.guidance_items": len(g.get("items", [])),
        "brief.guidance_unsupported": len(g.get("unsupported", [])),
        "brief.prompt_hash": str(brief.get("prompt_hash", "")),
        "brief.judge_status": str((brief.get("faithfulness") or {}).get("status", ""))[:80],
        "brief.flagged_for_review": sum(1 for c in brief.get("claims", []) if c.get("needs_review")),
    }
    if stab.get("in_one_run_only") is not None:
        attrs["brief.in_one_run_only"] = stab["in_one_run_only"]
    return attrs


def run_traced_brief(graph, state: dict, *, guard=None):
    """Invoke a filings graph inside a root span that records the run's outcome and cost. Returns the graph output."""
    ids = {k: state.get(k, "") for k in ("ticker", "accession", "form")}
    with run_span("filings.brief", **ids) as span:
        before = guard.spent_usd if guard is not None else 0.0
        out = graph.invoke(state)
        for k, v in brief_outcome_attributes(out.get("brief", {})).items():
            span.set_attribute(k, v)
        if guard is not None:
            span.set_attribute("run.cost_usd", guard.spent_usd - before)
            span.set_attribute("run.llm_calls", guard.calls)
        return out
