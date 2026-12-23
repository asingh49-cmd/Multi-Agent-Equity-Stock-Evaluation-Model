"""The only door to an LLM (SPEC.md sections 4 and 10).

Graph nodes and tests talk to ``LLMClient``. ``GeminiClient`` is the real implementation (google-genai SDK) and
``BudgetedClient`` wraps any client with the cost cap. Nothing else in the project imports a vendor SDK.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Protocol

from equity_agents.pricing import BudgetGuard


class LLMOutputError(RuntimeError):
    """The model returned something that is not valid JSON for the requested call.

    The call was still billed, so ``usage`` (when known) is carried on the error and the budget wrapper records it.
    """

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage


class LLMUnavailable(RuntimeError):
    """The provider kept refusing or failing after every retry (overload, rate limit, outage)."""


class ModelUnavailable(RuntimeError):
    """A configured model id is not usable with this key."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int  # candidates plus thinking tokens, because both are billed as output


@dataclass(frozen=True)
class LLMResult:
    data: dict
    text: str
    usage: Usage
    model: str  # the id we asked for
    vendor: str = "google-gemini"
    # The id the API says answered. Differs from ``model`` when a deprecated id is routed to a newer model.
    served_model: str | None = None


class LLMClient(Protocol):
    def generate_json(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        schema: dict,
        max_output_tokens: int = 8192,
        thinking: str | None = None,
    ) -> LLMResult: ...


# Gemini's thinking tokens are billed as output and count toward max_output_tokens. `None` leaves the model's default.
THINKING_LEVELS = ("low", "medium", "high")


def estimate_tokens(*texts: str) -> int:
    """Deliberately high (3 characters per token) so the budget check errs on the side of stopping."""
    return sum(len(t) for t in texts) // 3 + 1


@dataclass
class Models:
    orchestrator: str
    subagent: str
    router: str

    @classmethod
    def from_env(cls) -> Models:
        missing = [
            n
            for n in ("MODEL_ORCHESTRATOR", "MODEL_SUBAGENT", "MODEL_ROUTER")
            if not os.environ.get(n, "").strip()
        ]
        if missing:
            raise ModelUnavailable(f"set {', '.join(missing)} in .env (see .env.example)")
        return cls(
            os.environ["MODEL_ORCHESTRATOR"].strip(),
            os.environ["MODEL_SUBAGENT"].strip(),
            os.environ["MODEL_ROUTER"].strip(),
        )

    def ids(self) -> list[str]:
        return [self.orchestrator, self.subagent, self.router]


class GeminiClient:
    def __init__(self, api_key: str | None = None, *, retries: int = 5, timeout_s: float = 120.0):
        from google import genai  # imported here so tests and offline use never need the SDK

        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ModelUnavailable("GEMINI_API_KEY is not set")
        self._genai = genai
        # A hard per-request timeout: without one a stalled call can hang a whole run for tens of minutes.
        self._client = genai.Client(api_key=key, http_options=genai.types.HttpOptions(timeout=int(timeout_s * 1000)))
        self._retries = retries

    def available_models(self) -> set[str]:
        return {
            m.name.removeprefix("models/")
            for m in self._client.models.list()
            if "generateContent" in (getattr(m, "supported_actions", None) or [])
        }

    def validate_ids(self, ids: list[str]) -> None:
        """Stop with a clear error if any id is not usable with this key. Never falls back."""
        have = self.available_models()
        bad = [m for m in ids if m not in have]
        if bad:
            raise ModelUnavailable(f"model id(s) not available to this key: {bad}")

    def validate(self, models: Models, judge: JudgeModels | None = None) -> None:
        self.validate_ids(models.ids() + (judge.ids() if judge else []))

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
        types = self._genai.types
        kwargs = {}
        if thinking:
            if thinking.lower() not in THINKING_LEVELS:
                raise ValueError(f"thinking must be one of {THINKING_LEVELS}, got {thinking!r}")
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking.upper())
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0.0,
            max_output_tokens=max_output_tokens,
            **kwargs,
        )
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = self._client.models.generate_content(model=model, contents=prompt, config=config)
                break
            except Exception as exc:  # the SDK raises several types for 429 and 5xx
                last = exc
                if not _retryable(exc):
                    raise
                if attempt == self._retries:
                    raise LLMUnavailable(f"{model}: still failing after {self._retries} retries: {exc}") from exc
                time.sleep(min(2 ** (attempt + 1), 30))
        else:  # pragma: no cover
            raise RuntimeError("unreachable") from last

        meta = resp.usage_metadata
        out = (meta.candidates_token_count or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
        usage = Usage(meta.prompt_token_count or 0, out)
        text = resp.text or ""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            cut = _hit_token_limit(resp)
            why = " (output cut off at max_output_tokens; thinking tokens count toward it)" if cut else ""
            raise LLMOutputError(f"{model} returned invalid JSON{why}: {exc}", usage) from exc
        if not isinstance(data, dict):
            raise LLMOutputError(f"{model} returned JSON that is not an object", usage)
        served = getattr(resp, "model_version", None)
        return LLMResult(data=data, text=text, usage=usage, model=model, served_model=served or None)


def _hit_token_limit(resp) -> bool:
    try:
        return "MAX_TOKENS" in str(resp.candidates[0].finish_reason).upper()
    except (AttributeError, IndexError, TypeError):
        return False


def _retryable(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 500, 502, 503, 504):
        return True
    # A stalled request that hit our own timeout is worth another try.
    return "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower()


@dataclass
class CallRecord:
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    served_model: str | None = None


@dataclass
class BudgetedClient:
    """Wraps a client: checks the cap before each call and records actual usage after it."""

    inner: LLMClient
    guard: BudgetGuard
    log: list[CallRecord] = field(default_factory=list)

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
        worst = self.guard.check(
            model, estimate_tokens(system, prompt, json.dumps(schema)), max_output_tokens, reserve=True
        )
        try:
            result = self.inner.generate_json(
                model=model,
                system=system,
                prompt=prompt,
                schema=schema,
                max_output_tokens=max_output_tokens,
                thinking=thinking,
            )
        except LLMOutputError as exc:
            # A reply that fails to parse was still billed; count it so the cap sees every dollar.
            if exc.usage:
                cost = self.guard.record(model, exc.usage.input_tokens, exc.usage.output_tokens, reserved=worst)
                self.log.append(CallRecord(model, exc.usage.input_tokens, exc.usage.output_tokens, cost, None))
            else:
                self.guard.release(worst)
            raise
        except BaseException:
            self.guard.release(worst)
            raise
        cost = self.guard.record(model, result.usage.input_tokens, result.usage.output_tokens, reserved=worst)
        self.log.append(
            CallRecord(model, result.usage.input_tokens, result.usage.output_tokens, cost, result.served_model)
        )
        return result


@dataclass
class JudgeModels:
    """Models for the faithfulness flag: a simple one for a single brief, a bulk one for high-volume judging."""

    simple: str
    bulk: str

    @classmethod
    def from_env(cls) -> JudgeModels | None:
        """None when the flag is not configured. Never guessed or defaulted to another tier."""
        simple = os.environ.get("MODEL_JUDGE", "").strip()
        bulk = os.environ.get("MODEL_JUDGE_BULK", "").strip()
        if not simple and not bulk:
            return None
        if not simple or not bulk:
            raise ModelUnavailable("set both MODEL_JUDGE and MODEL_JUDGE_BULK in .env (see .env.example)")
        return cls(simple, bulk)

    def ids(self) -> list[str]:
        return [self.simple, self.bulk]

    def pick(self, n_claims: int, *, bulk: bool = False, threshold: int = 40) -> str:
        """The simple model for one brief; the bulk model when the caller says so or there are many claims."""
        return self.bulk if bulk or n_claims > threshold else self.simple
