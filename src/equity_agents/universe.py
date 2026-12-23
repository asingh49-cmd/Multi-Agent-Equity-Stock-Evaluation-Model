"""The v1 universe (SPEC.md section 3), as data the run graph can check a ticker against.

Dates and sector ETFs live where they are used (``prices.SECTOR_ETF``); this module only says who is in, in what role,
and which filing forms they file.
"""

from __future__ import annotations

from dataclasses import dataclass

EVALUATED = "evaluated"  # in every reported result
DISPLAY_ONLY = "display_only"  # shown, never scored or reported (no earnings history)
PHASE_2 = "phase_2"  # not built in v1


@dataclass(frozen=True)
class Name:
    ticker: str
    company: str
    family: str  # "domestic" files 10-Q, 10-K, 8-K; "foreign" files 20-F and 6-K
    role: str = EVALUATED


_NAMES = [
    Name("NFLX", "Netflix", "domestic"),
    Name("PRGS", "Progress Software", "domestic"),
    Name("CMCSA", "Comcast", "domestic"),
    Name("MSFT", "Microsoft", "domestic"),
    Name("META", "Meta Platforms", "domestic"),
    Name("SKHY", "SK hynix (Nasdaq ADR)", "foreign"),
    Name("VZ", "Verizon", "domestic"),
    Name("AMD", "AMD", "domestic"),
    Name("FOXA", "Fox Corporation (Class A)", "domestic"),
    Name("SPOT", "Spotify", "foreign"),
    Name("NVDA", "NVIDIA", "domestic"),
    Name("ANT", "Anthropic", "domestic", DISPLAY_ONLY),
    Name("COST", "Costco", "domestic", PHASE_2),
    Name("CVX", "Chevron", "domestic", PHASE_2),
    Name("JEF", "Jefferies Financial Group", "domestic", PHASE_2),
]

UNIVERSE: dict[str, Name] = {n.ticker: n for n in _NAMES}


def lookup(ticker: str) -> Name:
    try:
        return UNIVERSE[ticker.strip().upper()]
    except KeyError:
        raise KeyError(f"{ticker!r} is not in the v1 universe (SPEC.md section 3)") from None
