"""The fundamentals node, form A of SPEC.md section 13.2: five earnings-quality measures from SEC XBRL company facts.

Code only. No model is involved, so every measure is backtest-eligible in principle, but nothing here enters the
street-beat model or its forward log (that model is frozen). The measures are context for a name's drill-down, and a
candidate input to a new, separately pre-registered model.

Five measures, fixed here before any result was looked at (definitions below are the pre-registration):

* ``ocf_to_net_income``   operating cash flow / net income, for the latest quarter; None unless net income is positive
* ``accruals_to_assets``  (net income - operating cash flow) / average of total assets at the quarter's two ends
* ``gross_margin_change`` gross margin minus the same quarter a year earlier (gross margin = gross profit / revenue)
* ``operating_margin_change`` operating margin minus the same quarter a year earlier
* ``working_capital_change`` change in (current assets - current liabilities) over a year / revenue of the last four
  quarters

Point-in-time rules, in code:

* A value is used only if it was filed on or before ``as_of`` (the SEC ``filed`` date is the stamp).
* For each period the **first-filed** value is used and later restatements are ignored, the same rule as ``eps.py``,
  so a restatement can never leak backward.
* A quarter derived by differencing (a 10-Q reports cash-flow items year to date; Q4 is the year less nine months) is
  public only when every part of it is, so its stamp is the latest of its parts' filing dates.
* A missing input gives None for that measure. Nothing is imputed, and a measure never borrows a different definition.

What this does not do: it does not say these measures predict anything. It does not handle foreign filers (no 10-K or
10-Q), and it reads only the us-gaap taxonomy, so a company that tags a line with an extension element gets None.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from equity_agents.features import Feature

REVENUE = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
COST_OF_REVENUE = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")
GROSS_PROFIT = ("GrossProfit",)
OPERATING_INCOME = ("OperatingIncomeLoss",)
NET_INCOME = ("NetIncomeLoss",)
OPERATING_CASH_FLOW = (
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
)
ASSETS = ("Assets",)
CURRENT_ASSETS = ("AssetsCurrent",)
CURRENT_LIABILITIES = ("LiabilitiesCurrent",)

MEASURES = (
    "ocf_to_net_income",
    "accruals_to_assets",
    "gross_margin_change",
    "operating_margin_change",
    "working_capital_change",
)

FORMS = ("10-K", "10-Q")  # amendments (10-K/A, 10-Q/A) are included by prefix; first-filed ignores them in practice
_QUARTER = (80, 100)  # a 13-week quarter is 91 days, a 14-week one 98
_HALF = (170, 200)
_NINE = (260, 290)
_YEAR = (350, 380)
_YEAR_AGO_DAYS, _TOLERANCE_DAYS = 364, 21
_PRIOR_QUARTER_DAYS = 91


@dataclass(frozen=True)
class Value:
    """One figure, with where it came from."""

    end: date
    value: float
    filed: date  # when the last part of it became public
    accessions: tuple[str, ...]
    derived: bool = False  # True when computed by differencing, not read directly


@dataclass(frozen=True)
class Input:
    label: str
    end: date
    value: float
    filed: date
    accessions: tuple[str, ...]


@dataclass(frozen=True)
class Measure:
    name: str
    value: float
    period_end: date  # the quarter the measure describes
    available_at: date  # the latest filing date among its inputs
    inputs: tuple[Input, ...]


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _is_periodic_filing(form: str | None) -> bool:
    return bool(form) and form.startswith(FORMS)


def _entries(facts: dict, tags: Sequence[str]) -> list[tuple[int, dict]]:
    """Every USD entry for the tags from a 10-K or 10-Q, with the tag's priority (0 is first choice)."""
    gaap = facts.get("facts", {}).get("us-gaap", {})
    out = []
    for rank, tag in enumerate(tags):
        for e in gaap.get(tag, {}).get("units", {}).get("USD", []):
            if _is_periodic_filing(e.get("form")) and "end" in e and "filed" in e and "val" in e:
                out.append((rank, e))
    return out


def _first_filed(entries: Iterable[tuple[int, dict]], as_of: date, *, instant: bool, latest: bool = False) -> dict:
    """Per period keep one entry made on or before ``as_of``: the earliest-filed one (the default, the rule of
    ``eps.py``) or, with ``latest``, the most recently filed one that was public by ``as_of``. Both are point in time;
    they differ only where a company recast a period after first reporting it. A period seen under two tags keeps the
    higher-priority tag's value unless the other was filed earlier (or later, with ``latest``)."""
    best: dict = {}
    for rank, e in entries:
        if _d(e["filed"]) > as_of:
            continue
        if instant:
            key = _d(e["end"])
        else:
            if "start" not in e:
                continue
            key = (_d(e["start"]), _d(e["end"]))
        cur = best.get(key)
        if cur is None:
            best[key] = (rank, e)
        elif latest:
            if (e["filed"], -rank) > (cur[1]["filed"], -cur[0]):
                best[key] = (rank, e)
        elif (e["filed"], rank) < (cur[1]["filed"], cur[0]):
            best[key] = (rank, e)
    return {k: v[1] for k, v in best.items()}


def instant_series(facts: dict, tags: Sequence[str], as_of: date, *, latest: bool = False) -> dict[date, Value]:
    """Balance-sheet values by period end, first-filed (or latest public with ``latest``), public by ``as_of``."""
    picked = _first_filed(_entries(facts, tags), as_of, instant=True, latest=latest)
    return {end: Value(end, float(e["val"]), _d(e["filed"]), (e.get("accn", ""),)) for end, e in picked.items()}


def _within(days: int, bounds: tuple[int, int]) -> bool:
    return bounds[0] <= days <= bounds[1]


def flow_series(facts: dict, tags: Sequence[str], as_of: date, *, latest: bool = False) -> dict[date, Value]:
    """Quarterly flow values by quarter end, first-filed, public by ``as_of``.

    A direct three-month entry is used as filed. Otherwise the quarter is the difference between two year-to-date
    entries that start the same day (six months less three, nine less six, twelve less nine), and it is marked derived.
    """
    picked = _first_filed(_entries(facts, tags), as_of, instant=False, latest=latest)
    direct: dict[date, Value] = {}
    cumulative: dict[tuple[date, int], tuple[date, dict]] = {}  # (start, months) -> (end, entry)
    for (start, end), e in picked.items():
        days = (end - start).days
        if _within(days, _QUARTER):
            direct[end] = Value(end, float(e["val"]), _d(e["filed"]), (e.get("accn", ""),))
        for months, bounds in ((3, _QUARTER), (6, _HALF), (9, _NINE), (12, _YEAR)):
            if _within(days, bounds):
                cumulative[(start, months)] = (end, e)
    out = dict(direct)
    for (start, months), (end, e) in cumulative.items():
        if months == 3 or end in out:
            continue
        previous = cumulative.get((start, months - 3))
        if previous is None:
            continue
        _, prev = previous
        out[end] = Value(
            end,
            float(e["val"]) - float(prev["val"]),
            max(_d(e["filed"]), _d(prev["filed"])),
            tuple(dict.fromkeys((e.get("accn", ""), prev.get("accn", "")))),
            derived=True,
        )
    return out


def _near(series: dict[date, Value], target: date, tolerance: int = _TOLERANCE_DAYS) -> Value | None:
    best = None
    for end, v in series.items():
        gap = abs((end - target).days)
        if gap <= tolerance and (best is None or gap < abs((best.end - target).days)):
            best = v
    return best


def _input(label: str, v: Value) -> Input:
    return Input(label, v.end, v.value, v.filed, v.accessions)


def _ratio(num: Value, den: Value, label_n: str, label_d: str) -> tuple[float, tuple[Input, ...]] | None:
    if den.value == 0:
        return None
    return num.value / den.value, (_input(label_n, num), _input(label_d, den))


def _margin(top: dict[date, Value], rev: dict[date, Value], end: date) -> tuple[float, tuple[Input, ...], date] | None:
    a, r = top.get(end), rev.get(end)
    if a is None or r is None or r.value == 0:
        return None
    return a.value / r.value, (_input("numerator", a), _input("revenue", r)), max(a.filed, r.filed)


_GM_LABELS = {
    "gross_profit": {"numerator": "gross profit", "revenue": "revenue"},
    "cost_of_revenue": {"numerator": "gross profit (revenue less cost of revenue)", "revenue": "revenue"},
}


def _gross_margin_pair(
    gp: dict, cogs: dict, rev: dict, end: date, ago_end: date
) -> tuple[float, tuple[Input, ...], date] | None:
    """Gross margin change: from gross profit for both quarters or, failing that, revenue less cost for both."""
    for method in ("gross_profit", "cost_of_revenue"):
        series = gp if method == "gross_profit" else {e: _less(rev, cogs, e) for e in (end, ago_end)}
        now, then = _margin(series, rev, end), _margin(series, rev, ago_end)
        if now and then:
            inputs = tuple(
                Input(_GM_LABELS[method][i.label], i.end, i.value, i.filed, i.accessions) for i in now[1] + then[1]
            )
            return now[0] - then[0], inputs, max(now[2], then[2])
    return None


def _less(rev: dict[date, Value], cogs: dict[date, Value], end: date) -> Value | None:
    r, c = rev.get(end), cogs.get(end)
    if r is None or c is None:
        return None
    return Value(end, r.value - c.value, max(r.filed, c.filed), tuple(dict.fromkeys(r.accessions + c.accessions)), True)


def compute(facts: dict, as_of: date, *, latest: bool = False) -> dict[str, Measure | None]:
    """The five measures for the latest quarter public by ``as_of``. Each is a Measure or None (never imputed).

    The default takes each period's first-filed value. ``latest=True`` takes the most recent value filed by ``as_of``,
    which includes a recast the company had already published: still point in time, and for a year-over-year change it
    puts both quarters on the company's own current basis. ``evals/fundamentals_pit_check.py`` measures how often the
    two rules give a different number; which one a model would use is for its pre-registration to fix."""
    rev = flow_series(facts, REVENUE, as_of, latest=latest)
    ni = flow_series(facts, NET_INCOME, as_of, latest=latest)
    ocf = flow_series(facts, OPERATING_CASH_FLOW, as_of, latest=latest)
    op = flow_series(facts, OPERATING_INCOME, as_of, latest=latest)
    gp = flow_series(facts, GROSS_PROFIT, as_of, latest=latest)
    cogs = flow_series(facts, COST_OF_REVENUE, as_of, latest=latest)
    assets = instant_series(facts, ASSETS, as_of, latest=latest)
    ca = instant_series(facts, CURRENT_ASSETS, as_of, latest=latest)
    cl = instant_series(facts, CURRENT_LIABILITIES, as_of, latest=latest)
    out: dict[str, Measure | None] = dict.fromkeys(MEASURES)
    if not rev:
        return out
    end = max(rev)  # the quarter every measure describes: the latest with revenue public
    ago = _near(rev, date.fromordinal(end.toordinal() - _YEAR_AGO_DAYS))

    def make(name: str, value: float, inputs: tuple[Input, ...]) -> Measure:
        return Measure(name, value, end, max(i.filed for i in inputs), inputs)

    n, c = ni.get(end), ocf.get(end)
    if n and c and n.value > 0:
        r = _ratio(c, n, "operating cash flow", "net income")
        if r:
            out["ocf_to_net_income"] = make("ocf_to_net_income", r[0], r[1])
    a_now = assets.get(end)
    a_prev = _near(assets, date.fromordinal(end.toordinal() - _PRIOR_QUARTER_DAYS))
    if n and c and a_now and a_prev and a_now.end != a_prev.end:
        avg = (a_now.value + a_prev.value) / 2
        if avg:
            inputs = (
                _input("net income", n),
                _input("operating cash flow", c),
                _input("assets", a_now),
                _input("assets, prior quarter", a_prev),
            )
            out["accruals_to_assets"] = make("accruals_to_assets", (n.value - c.value) / avg, inputs)
    if ago is not None:
        gm = _gross_margin_pair(gp, cogs, rev, end, ago.end)
        if gm:
            out["gross_margin_change"] = make("gross_margin_change", gm[0], gm[1])
        om_now, om_then = _margin(op, rev, end), _margin(op, rev, ago.end)
        if om_now and om_then:
            out["operating_margin_change"] = make(
                "operating_margin_change", om_now[0] - om_then[0], om_now[1] + om_then[1]
            )
        wc = _working_capital_change(ca, cl, rev, end, ago.end)
        if wc:
            out["working_capital_change"] = make("working_capital_change", wc[0], wc[1])
    return out


def _working_capital_change(
    ca: dict, cl: dict, rev: dict, end: date, ago_end: date
) -> tuple[float, tuple[Input, ...]] | None:
    pairs = []
    for e in (end, ago_end):
        a, lbl = ca.get(e), cl.get(e)
        if a is None or lbl is None:
            return None
        pairs.append((a, lbl))
    ends = sorted(rev)
    if end not in ends:
        return None
    last4 = [e for e in ends if e <= end][-4:]
    if len(last4) < 4 or (end - last4[0]).days > 4 * 98:
        return None  # the last four quarters must be consecutive, or "annual revenue" is not what the sum is
    ttm = sum(rev[e].value for e in last4)
    if ttm == 0:
        return None
    (a1, l1), (a0, l0) = pairs
    change = (a1.value - l1.value) - (a0.value - l0.value)
    inputs = (
        _input("current assets", a1),
        _input("current liabilities", l1),
        _input("current assets, a year earlier", a0),
        _input("current liabilities, a year earlier", l0),
        *(_input("revenue, one of the last four quarters", rev[e]) for e in last4),
    )
    return change / ttm, inputs


def as_features(
    ticker: str, measures: dict[str, Measure | None], *, retrieved_at: datetime, reconstructed: bool = True
) -> list[Feature]:
    """The measures that exist, as point-in-time features. ``available_at`` is the end of the latest filing day among
    a measure's inputs, so the feature guard (which rejects a feature not yet public) can check it."""
    out = []
    for m in measures.values():
        if m is None:
            continue
        accessions = tuple(dict.fromkeys(a for i in m.inputs for a in i.accessions if a))
        out.append(
            Feature(
                ticker=ticker,
                name=m.name,
                value=m.value,
                source_id=",".join(accessions),
                available_at=datetime.combine(m.available_at, time(23, 59, 59), tzinfo=UTC),
                retrieved_at=retrieved_at,
                llm_derived=False,
                reconstructed=reconstructed,
            )
        )
    return out


def restatements(facts: dict, tags: Sequence[str], as_of: date) -> dict:
    """How often a later filing changed a figure the first filing gave, for one input: the check that decides whether
    using the latest value would leak. Compares, per period, the first-filed value with the last-filed one."""
    first: dict = {}
    last: dict = {}
    for _, e in _entries(facts, tags):
        if _d(e["filed"]) > as_of:
            continue
        key = (e.get("start"), e["end"])  # a balance-sheet value has no start
        if key not in first or e["filed"] < first[key]["filed"]:
            first[key] = e
        if key not in last or e["filed"] > last[key]["filed"]:
            last[key] = e
    changed = [
        (k, first[k], last[k])
        for k in first
        if last[k]["filed"] != first[k]["filed"] and float(last[k]["val"]) != float(first[k]["val"])
    ]
    rel = sorted(
        abs(float(b["val"]) - float(a["val"])) / abs(float(a["val"])) for _, a, b in changed if float(a["val"]) != 0
    )
    return {"periods": len(first), "changed": len(changed), "relative_changes": rel}
