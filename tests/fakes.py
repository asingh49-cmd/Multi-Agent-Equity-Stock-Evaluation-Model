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


# --- a fake EDGAR and a thread-safe model that answers by ticker, for graph-level tests ---------------------------

import threading  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

from equity_agents.edgar import Filing  # noqa: E402


def make_filing(acc, form="8-K", items="2.02,9.01", day="2026-12-17", cik=1):
    return Filing(
        cik=cik,
        accession=acc,
        form=form,
        filing_date=day,
        accepted_at=datetime.fromisoformat(f"{day}T21:06:00+00:00").astimezone(UTC),
        primary_document="doc.htm",
        items=items,
    )


class FakeEdgar:
    """``filings``: a list (same for every company) or a dict of cik to list. ``docs``: accession to html bytes."""

    DEFAULT_HTML = b"<html><body><p>Revenue was approximately $288 million, below guidance.</p></body></html>"

    def __init__(self, filings, tickers=None, docs=None):
        self._filings = filings
        self._tickers = tickers or {"PRGS": 1}
        self._docs = docs or {}
        self.ticker_map_calls = 0
        self.filings_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def ticker_map(self):
        self.ticker_map_calls += 1
        return self._tickers

    def filings(self, cik, forms=None):
        self.filings_calls.append(cik)
        data = self._filings
        if isinstance(data, dict):
            result = data[cik]
            if isinstance(result, Exception):
                raise result
            return result
        return data

    def get_json(self, url):
        return {"directory": {"item": [{"name": "doc.htm"}]}}

    def get_bytes(self, url):
        for acc, html in self._docs.items():
            if acc.replace("-", "") in url:
                return html
        return self.DEFAULT_HTML


@dataclass
class RoutingFake:
    """Answers by what the prompt is about, not by call order, so parallel graph branches get the right reply.

    ``briefs`` and ``diffs`` map a ticker to the JSON reply; the judge gets ``verdict_reply`` for every call.
    """

    briefs: dict = field(default_factory=dict)
    diffs: dict = field(default_factory=dict)
    verdict_reply: dict = field(default_factory=lambda: {"verdicts": []})
    usage: Usage = Usage(1000, 200)
    calls: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def generate_json(self, *, model, system, prompt, schema, max_output_tokens=8192, thinking=None):
        props = schema.get("properties", {})
        with self._lock:
            self.calls.append({"model": model, "prompt": prompt, "schema_keys": sorted(props)})
        if "verdicts" in props:
            data = self.verdict_reply
        elif "skipped" in props:
            data = next(v for t, v in self.diffs.items() if f"Company: {t}." in prompt)
        else:
            data = next(v for t, v in self.briefs.items() if f"({t})" in prompt)
        return LLMResult(data=data, text=json.dumps(data), usage=self.usage, model=model)
