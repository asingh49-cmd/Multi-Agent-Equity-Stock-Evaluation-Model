"""Gemini price table and the per-run budget guard (SPEC.md section 10).

Output prices include thinking tokens, so ``output_tokens`` everywhere means candidates plus thoughts. Rates change
often: this table carries the date it was last checked and where the numbers came from. A model that is not in the
table is refused, never priced at zero.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime

PRICES_CHECKED = date(2026, 12, 22)
PRICES_SOURCE = (
    "https://aistudio.google.com/docs/pricing (paid tier, Standard, per 1M tokens); read by a subagent on "
    "2026-12-22, not yet spot-checked by hand"
)


@dataclass(frozen=True)
class Rate:
    input_per_m: float
    output_per_m: float  # includes thinking tokens


# (effective_from, rate): the latest entry whose date is on or before the day applies.
PRICES: dict[str, list[tuple[date, Rate]]] = {
    "gemini-3.5-flash-lite": [(date(2000, 1, 1), Rate(0.30, 2.50))],
    "gemini-3.8-flash": [
        (date(2000, 1, 1), Rate(0.75, 3.75)),
        (date(2027, 1, 1), Rate(1.50, 7.50)),  # announced doubling
    ],
    "gemini-4-carbon": [(date(2000, 1, 1), Rate(4.00, 20.00))],
    # Priced for high-volume work per Google's page; one entry, no announced change as of 2026-12-22. The page does not
    # say whether `gemini-4-helium` is the same model, so only the unversioned id is priced.
    "gemini-helium": [(date(2000, 1, 1), Rate(1.50, 7.50))],
}

# Models whose rate below is NOT confirmed by Google's pricing page. gemini-3.5-flash is on the API's model list but not
# on the page (2026-12-22). The user supplied $1.50 in / $9.00 out on 2026-12-23 and said the model is deprecated, so
# requests may be served by gemini-3.6-flash or gemini-3.7-flash, whose prices are not on file. The rate is therefore
# an estimate, not a bill: spans and briefs flag it, and each call records which model the API says served it.
# Remove the model from this set once the rate is confirmed against the billing dashboard.
UNVERIFIED_PRICE_MODELS = frozenset({"gemini-3.5-flash", "gemini-3.6-flash"})
PRICES["gemini-3.5-flash"] = [(date(2000, 1, 1), Rate(1.50, 9.00))]
# gemini-3.6-flash is the judge model (chosen by the user 2026-12-23; it is what gemini-3.5-flash was being routed to).
# No price for it has been seen anywhere: this is the 3.5 rate carried over as an ASSUMPTION, so judged costs are
# estimates until the real rate is read from the billing dashboard.
PRICES["gemini-3.6-flash"] = [(date(2000, 1, 1), Rate(1.50, 9.00))]


def price_is_unverified(model: str) -> bool:
    return model in UNVERIFIED_PRICE_MODELS


class UnknownModelPrice(KeyError):
    pass


class BudgetExceeded(RuntimeError):
    pass


def rate_for(model: str, on: date | None = None) -> Rate:
    day = on or datetime.now(UTC).date()
    try:
        schedule = PRICES[model]
    except KeyError:
        raise UnknownModelPrice(f"no price on file for {model!r}; add it to pricing.PRICES before using it") from None
    current = [r for eff, r in schedule if eff <= day]
    return current[-1]


def cost_usd(model: str, input_tokens: int, output_tokens: int, on: date | None = None) -> float:
    r = rate_for(model, on)
    return input_tokens / 1e6 * r.input_per_m + output_tokens / 1e6 * r.output_per_m


def cap_from_env(default: float = 5.0) -> float:
    raw = os.environ.get("LLM_COST_CAP_USD", "").strip()
    return float(raw) if raw else default


class BudgetGuard:
    """Running spend against a cap, safe to share between parallel graph branches.

    ``check`` is called before a call with a worst-case estimate. With ``reserve=True`` it also holds that worst case
    until the call settles (``record`` or ``release``), so two branches cannot both pass the check and together pass the
    cap.
    """

    def __init__(self, cap_usd: float, *, today: date | None = None):
        if cap_usd <= 0:
            raise ValueError("cost cap must be positive")
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self.calls = 0
        self._today = today
        self._reserved = 0.0
        self._lock = threading.Lock()

    def check(self, model: str, est_input_tokens: int, max_output_tokens: int, *, reserve: bool = False) -> float:
        """Raise ``BudgetExceeded`` if the worst case would pass the cap. Returns the worst case (the reservation)."""
        worst = cost_usd(model, est_input_tokens, max_output_tokens, self._today)
        with self._lock:
            if self.spent_usd + self._reserved + worst > self.cap_usd:
                held = f" plus ${self._reserved:.4f} held by calls in flight" if self._reserved else ""
                raise BudgetExceeded(
                    f"{model}: spent ${self.spent_usd:.4f}{held} plus a worst case of ${worst:.4f} would pass the "
                    f"${self.cap_usd:.2f} cap"
                )
            if reserve:
                self._reserved += worst
        return worst

    def release(self, reserved: float) -> None:
        """Give back a reservation for a call that never completed."""
        with self._lock:
            self._reserved = max(0.0, self._reserved - reserved)

    def record(self, model: str, input_tokens: int, output_tokens: int, *, reserved: float = 0.0) -> float:
        c = cost_usd(model, input_tokens, output_tokens, self._today)
        with self._lock:
            self.spent_usd += c
            self.calls += 1
            self._reserved = max(0.0, self._reserved - reserved)
        return c

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.cap_usd - self.spent_usd)
