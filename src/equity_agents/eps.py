"""Quarterly GAAP diluted EPS from EDGAR XBRL company facts, and the SUE target (SPEC.md section 3).

SUE = (EPS_q - EPS_{q-4}) / std(EPS_k - EPS_{k-4}) over the prior 8 quarters, classed up / flat / down at fixed
thresholds. Values are the **first-filed** ones, so a later restatement can never leak into an earlier quarter.

Stock splits. A first-filed value sits on the share basis at its filing date, so a split makes quarters before and
after it incomparable (Netflix's 10-for-1 split in 2025 turned a 7.19 quarter into a 0.80 one). Callers must therefore
pass the company's splits explicitly: ``quarterly_eps`` and ``sue`` both require ``splits=``. Each value is put on the
share basis of the target's filing date, using only splits effective by then, so no later split leaks backward.
Pass ``splits=[]`` only to assert that the company has had none.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

EPS_TAGS = ("EarningsPerShareDiluted",)
UNIT = "USD/shares"

UP_THRESHOLD = 0.5
DOWN_THRESHOLD = -0.5
WINDOW = 8  # prior year-over-year changes used for the standard deviation

_QUARTER_DAYS = (80, 100)
_YEAR_DAYS = (350, 380)
_LAG_TOLERANCE_DAYS = 12
_MIN_STD = 1e-6  # dollars per share; below this the window has effectively zero variability


@dataclass(frozen=True)
class Split:
    effective: date  # first trading day at the new share count
    ratio: float  # new shares per old share: 10.0 for a 10-for-1, 0.1 for a 1-for-10


@dataclass(frozen=True)
class EpsPoint:
    period_end: date
    eps: float  # on the share basis at ``filed``; see the module docstring
    filed: date  # first time this value was public: the point-in-time stamp
    accession: str
    derived: bool = False  # True for a Q4 computed as FY minus the first three quarters


def _d(s: str) -> date:
    return date.fromisoformat(s)


def split_factor(splits: Sequence[Split], after: date, upto: date) -> float:
    """Product of the ratios of splits that took effect after ``after`` and by ``upto``."""
    factor = 1.0
    for s in splits:
        if after < s.effective <= upto:
            factor *= s.ratio
    return factor


def _first_filed(facts: list[dict]) -> dict[tuple[date, date], dict]:
    """Per (start, end) period keep the earliest-filed entry, ignoring every later restatement."""
    best: dict[tuple[date, date], dict] = {}
    for f in facts:
        if "start" not in f or "end" not in f or "filed" not in f:
            continue
        key = (_d(f["start"]), _d(f["end"]))
        if key not in best or f["filed"] < best[key]["filed"]:
            best[key] = f
    return best


def quarterly_eps(company_facts: dict, *, splits: Sequence[Split]) -> list[EpsPoint]:
    """Quarterly EPS points, oldest first, each on the share basis at its own filing date.

    Q4 is derived (annual minus Q1 to Q3) and marked ``derived``. The three quarters are first put on the annual
    filing's share basis, so a split inside the year cannot corrupt it. The derivation is still an approximation,
    because per-share figures are not exactly additive when the share count moves during the year.
    """
    gaap = company_facts.get("facts", {}).get("us-gaap", {})
    entries: list[dict] = []
    for tag in EPS_TAGS:
        entries.extend(gaap.get(tag, {}).get("units", {}).get(UNIT, []))
    periods = _first_filed(entries)

    quarters: dict[date, EpsPoint] = {}
    annuals: list[tuple[date, date, dict]] = []
    for (start, end), f in periods.items():
        days = (end - start).days
        if _QUARTER_DAYS[0] <= days <= _QUARTER_DAYS[1]:
            quarters[end] = EpsPoint(end, float(f["val"]), _d(f["filed"]), f.get("accn", ""))
        elif _YEAR_DAYS[0] <= days <= _YEAR_DAYS[1]:
            annuals.append((start, end, f))

    for start, end, f in annuals:
        if end in quarters:
            continue
        inside = [q for e, q in quarters.items() if start < e < end]
        if len(inside) != 3:
            continue
        annual_filed = _d(f["filed"])
        on_annual_basis = sum(q.eps / split_factor(splits, q.filed, annual_filed) for q in inside)
        q4 = float(f["val"]) - on_annual_basis
        quarters[end] = EpsPoint(end, q4, annual_filed, f.get("accn", ""), derived=True)

    return sorted(quarters.values(), key=lambda p: p.period_end)


def _year_ago(points: list[EpsPoint], p: EpsPoint) -> EpsPoint | None:
    end = p.period_end
    day = 28 if (end.month, end.day) == (2, 29) else end.day
    target = end.replace(year=end.year - 1, day=day)
    for q in points:
        if abs((q.period_end - target).days) <= _LAG_TOLERANCE_DAYS and q.period_end < end:
            return q
    return None


def yoy_changes(points: list[EpsPoint]) -> list[tuple[EpsPoint, float]]:
    """(point, EPS minus EPS a year earlier) for every quarter that has a year-ago match.

    The points must already be on one share basis (``sue`` arranges that).
    """
    out = []
    for p in points:
        prior = _year_ago(points, p)
        if prior is not None:
            out.append((p, p.eps - prior.eps))
    return out


@dataclass(frozen=True)
class Sue:
    period_end: date
    value: float
    label: str  # up, flat or down
    n_window: int
    derived: bool


def classify(value: float) -> str:
    if value > UP_THRESHOLD:
        return "up"
    if value < DOWN_THRESHOLD:
        return "down"
    return "flat"


def sue(points: list[EpsPoint], target: EpsPoint, *, splits: Sequence[Split], as_of: date | None = None) -> Sue | None:
    """SUE for ``target``, using only what was public when ``target`` was filed.

    Every value is put on the share basis of ``target.filed`` first. Returns None when ``target`` is not yet public at
    ``as_of``, there is no year-ago quarter, fewer than ``WINDOW`` prior changes, or no variability to scale by.
    """
    if as_of is not None and as_of < target.filed:
        return None
    basis = target.filed
    visible = [
        replace(p, eps=p.eps / split_factor(splits, p.filed, basis)) for p in points if p.filed <= basis
    ]
    changes = yoy_changes(visible)
    current = [c for p, c in changes if p.period_end == target.period_end]
    if not current:
        return None
    prior = [c for p, c in changes if p.period_end < target.period_end and p.filed < target.filed]
    prior = prior[-WINDOW:]
    if len(prior) < WINDOW:
        return None
    sd = statistics.stdev(prior)
    if sd < _MIN_STD:
        return None  # no variability to scale by; float noise must not become a huge SUE
    value = current[0] / sd
    return Sue(target.period_end, value, classify(value), len(prior), target.derived)
