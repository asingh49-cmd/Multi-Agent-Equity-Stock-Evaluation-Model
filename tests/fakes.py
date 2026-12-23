"""A fake LLM client for offline tests: returns queued JSON and records every call."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from equity_agents.llm import LLMOutputError, LLMResult, Usage


@dataclass
class FakeClient:
    responses: list = field(default_factory=list)  # dicts, or an Exception instance to raise
    calls: list[dict] = field(default_factory=list)
    usage: Usage = Usage(1000, 200)

    def generate_json(self, *, model, system, prompt, schema, max_output_tokens=8192, thinking=None):
        self.calls.append(
            {"model": model, "system": system, "prompt": prompt, "schema": schema, "thinking": thinking}
        )
        if not self.responses:
            raise AssertionError("FakeClient ran out of queued responses")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        if nxt == "BAD_JSON":
            raise LLMOutputError("invalid JSON")
        return LLMResult(data=nxt, text=json.dumps(nxt), usage=self.usage, model=model)
