"""The fundamentals node: five measures from SEC company facts, point in time, first-filed, nothing imputed.

A synthetic company whose expected values are worked out by hand. No cached SEC file and no network are used."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from equity_agents import fundamentals as fd
from equity_agents.features import point_in_time

AS_OF = date(2026, 8, 10)  # after the Q2 2026 10-Q (filed 2026-08-05)

QUARTER_ENDS = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}
FILED = {1: "05-05", 2: "08-05", 3: "11-05"}  # month-day of the 10-Q for Q1..Q3; the 10-K comes the next February


def entry(start, end, val, filed, form="10-Q", accn=None):
    e = {"end": end, "val": val, "filed": filed, "form": form, "accn": accn or f"acc-{filed}"}
    if start:
        e["start"] = start
    return e


def flow(by_quarter: dict, *, direct=True, years=(2024, 2025, 2026)) -> list[dict]:
    """Entries the way a 10-Q and 10-K report a flow: ``direct`` adds three-month figures for Q1 to Q3, and every
    quarter adds the year-to-date figure. Q4 is only in the full-year figure. ``by_quarter`` is {(year, q): value}."""
    out = []
    for y in years:
        cum = 0.0
        for q in (1, 2, 3, 4):
            if (y, q) not in by_quarter:
                break
            v = by_quarter[(y, q)]
            cum += v
            start_q = f"{y}-{(q - 1) * 3 + 1:02d}-01"
            end = f"{y}-{QUARTER_ENDS[q]}"
            if q < 4:
                filed = f"{y}-{FILED[q]}"
                if direct or q == 1:
                    out.append(entry(start_q, end, v, filed, accn=f"q{q}-{y}"))
                if q > 1:
                    out.append(entry(f"{y}-01-01", end, cum, filed, accn=f"q{q}-{y}"))
            else:
                out.append(entry(f"{y}-01-01", end, cum, f"{y + 1}-02-20", form="10-K", accn=f"fy-{y}"))
    return out


def instant(by_quarter: dict) -> list[dict]:
    out = []
    for (y, q), v in by_quarter.items():
        filed = f"{y}-{FILED[q]}" if q < 4 else f"{y + 1}-02-20"
        out.append(entry(None, f"{y}-{QUARTER_ENDS[q]}", v, filed, form="10-Q" if q < 4 else "10-K", accn=f"i{q}-{y}"))
    return out


def company(**tags) -> dict:
    return {"facts": {"us-gaap": {t: {"units": {"USD": e}} for t, e in tags.items()}}}


Q = [(y, q) for y in (2024, 2025, 2026) for q in (1, 2, 3, 4) if (y, q) <= (2026, 2)]
REV = {k: {2024: 1000.0, 2025: 1100.0, 2026: 1200.0}[k[0]] for k in Q}
GM = {2024: 0.40, 2025: 0.42, 2026: 0.44}
OM = {2024: 0.10, 2025: 0.12, 2026: 0.13}
GP = {k: REV[k] * GM[k[0]] for k in Q}
COGS = {k: REV[k] - GP[k] for k in Q}
OP = {k: REV[k] * OM[k[0]] for k in Q}
NI = {k: {2024: 70.0, 2025: 80.0, 2026: 90.0}[k[0]] for k in Q}
OCF = {k: {2024: 80.0, 2025: 96.0, 2026: 108.0}[k[0]] for k in Q}
ASSETS = {k: 2000.0 + 100 * i for i, k in enumerate(Q)}  # 2026 Q1 = 2800, Q2 = 2900
CA = {k: 500.0 for k in Q} | {(2026, 2): 620.0}
CL = {k: 300.0 for k in Q} | {(2026, 2): 340.0}


def base(**overrides) -> dict:
    tags = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": flow(REV),
        "GrossProfit": flow(GP),
        "OperatingIncomeLoss": flow(OP),
        "NetIncomeLoss": flow(NI),
        "NetCashProvidedByUsedInOperatingActivities": flow(
            OCF, direct=False
        ),  # year to date only, like a real cash flow
        "Assets": instant(ASSETS),
        "AssetsCurrent": instant(CA),
        "LiabilitiesCurrent": instant(CL),
    }
    tags.update(overrides)
    return company(**{k: v for k, v in tags.items() if v is not None})


class TestSeries:
    def test_a_direct_quarter_is_used_as_filed(self):
        rev = fd.flow_series(base(), fd.REVENUE, AS_OF)
        v = rev[date(2026, 6, 30)]
        assert v.value == 1200.0 and v.filed == date(2026, 8, 5) and not v.derived

    def test_the_fourth_quarter_is_the_year_less_nine_months_and_public_with_the_annual_report(self):
        rev = fd.flow_series(base(), fd.REVENUE, AS_OF)
        q4 = rev[date(2025, 12, 31)]
        assert q4.value == 1100.0 and q4.derived and q4.filed == date(2026, 2, 20)
        assert set(q4.accessions) == {"fy-2025", "q3-2025"}

    def test_cash_flow_reported_year_to_date_is_differenced_into_quarters(self):
        ocf = fd.flow_series(base(), fd.OPERATING_CASH_FLOW, AS_OF)
        assert ocf[date(2026, 6, 30)].value == 108.0 and ocf[date(2026, 6, 30)].derived
        assert ocf[date(2026, 3, 31)].value == 108.0 and not ocf[date(2026, 3, 31)].derived
        assert ocf[date(2025, 12, 31)].value == 96.0  # FY 384 less nine months 288

    def test_a_derived_quarter_is_public_only_when_every_part_is(self):
        early = date(2026, 8, 1)  # the Q2 10-Q is not filed yet
        ocf = fd.flow_series(base(), fd.OPERATING_CASH_FLOW, early)
        assert date(2026, 6, 30) not in ocf and date(2026, 3, 31) in ocf

    def test_filings_after_as_of_are_invisible_and_other_forms_are_ignored(self):
        facts = base(NetIncomeLoss=[*flow(NI), entry("2026-04-01", "2026-06-30", 999.0, "2026-04-02", form="DEF 14A")])
        ni = fd.flow_series(facts, fd.NET_INCOME, AS_OF)
        assert ni[date(2026, 6, 30)].value == 90.0  # the proxy-statement figure never counts
        assert max(v.filed for v in fd.flow_series(base(), fd.NET_INCOME, date(2025, 1, 1)).values()) <= date(
            2025, 1, 1
        )

    def test_a_14_week_quarter_is_still_a_quarter(self):
        facts = company(NetIncomeLoss=[entry("2026-01-01", "2026-04-08", 50.0, "2026-05-01")])  # 97 days
        assert fd.flow_series(facts, fd.NET_INCOME, AS_OF)[date(2026, 4, 8)].value == 50.0


class TestFirstFiled:
    def test_a_later_restatement_never_replaces_the_first_filed_value(self):
        restated = entry("2025-04-01", "2025-06-30", 500.0, "2026-03-01", form="10-K/A", accn="restate")
        facts = base(NetIncomeLoss=[*flow(NI), restated])
        ni = fd.flow_series(facts, fd.NET_INCOME, AS_OF)
        assert ni[date(2025, 6, 30)].value == 80.0 and ni[date(2025, 6, 30)].accessions == ("q2-2025",)

    def test_the_restatement_check_counts_how_often_a_later_filing_changed_a_figure(self):
        restated = entry("2025-04-01", "2025-06-30", 88.0, "2026-03-01", form="10-K/A", accn="restate")
        facts = base(NetIncomeLoss=[*flow(NI), restated])
        r = fd.restatements(facts, fd.NET_INCOME, AS_OF)
        assert r["changed"] == 1 and r["relative_changes"] == [pytest.approx(0.1)]
        assert fd.restatements(facts, fd.NET_INCOME, date(2026, 2, 1))["changed"] == 0  # not yet restated then


class TestMeasures:
    def test_every_measure_equals_its_hand_worked_value(self):
        m = fd.compute(base(), AS_OF)
        assert m["ocf_to_net_income"].value == pytest.approx(108 / 90)
        assert m["accruals_to_assets"].value == pytest.approx((90 - 108) / ((2900 + 2800) / 2))
        assert m["gross_margin_change"].value == pytest.approx(0.44 - 0.42)
        assert m["operating_margin_change"].value == pytest.approx(0.13 - 0.12)
        assert m["working_capital_change"].value == pytest.approx(
            ((620 - 340) - (500 - 300)) / (1100 + 1100 + 1200 + 1200)
        )
        assert all(x.period_end == date(2026, 6, 30) for x in m.values())

    def test_the_latest_public_quarter_moves_with_as_of(self):
        early = fd.compute(base(), date(2026, 5, 10))  # only Q1 2026 is public
        assert all(x is None or x.period_end == date(2026, 3, 31) for x in early.values())
        assert fd.compute(base(), date(2020, 1, 1)) == dict.fromkeys(fd.MEASURES)

    def test_no_input_is_filed_after_as_of_and_available_at_is_the_latest_input(self):
        for as_of in (date(2025, 6, 1), date(2025, 12, 1), date(2026, 3, 1), AS_OF):
            for m in fd.compute(base(), as_of).values():
                if m is not None:
                    assert all(i.filed <= as_of for i in m.inputs)
                    assert m.available_at == max(i.filed for i in m.inputs) <= as_of

    def test_a_loss_gives_no_cash_flow_ratio_but_the_other_measures_stay(self):
        loss = {k: (-5.0 if k == (2026, 2) else v) for k, v in NI.items()}
        m = fd.compute(base(NetIncomeLoss=flow(loss)), AS_OF)
        assert m["ocf_to_net_income"] is None and m["accruals_to_assets"] is not None
        assert m["gross_margin_change"] is not None

    def test_a_missing_input_gives_none_and_never_a_made_up_number(self):
        m = fd.compute(base(OperatingIncomeLoss=None, NetCashProvidedByUsedInOperatingActivities=None), AS_OF)
        assert m["operating_margin_change"] is None and m["ocf_to_net_income"] is None
        assert m["accruals_to_assets"] is None
        assert m["gross_margin_change"] is not None and m["working_capital_change"] is not None

    def test_gross_margin_falls_back_to_revenue_less_cost_and_otherwise_is_none(self):
        no_gp = base(GrossProfit=None, CostOfRevenue=flow(COGS))
        assert fd.compute(no_gp, AS_OF)["gross_margin_change"].value == pytest.approx(0.02)
        neither = base(GrossProfit=None)
        assert fd.compute(neither, AS_OF)["gross_margin_change"] is None

    def test_a_revenue_tag_switch_across_years_is_bridged_per_quarter(self):
        old = flow({k: v for k, v in REV.items() if k[0] == 2024}, years=(2024,))
        new = flow({k: v for k, v in REV.items() if k[0] > 2024})
        facts = base(RevenueFromContractWithCustomerExcludingAssessedTax=new, Revenues=old)
        rev = fd.flow_series(facts, fd.REVENUE, AS_OF)
        assert rev[date(2024, 6, 30)].value == 1000.0 and rev[date(2026, 6, 30)].value == 1200.0

    def test_working_capital_needs_four_consecutive_quarters_of_revenue(self):
        thin = {k: v for k, v in REV.items() if k not in {(2025, 3)}}
        m = fd.compute(base(RevenueFromContractWithCustomerExcludingAssessedTax=flow(thin)), AS_OF)
        assert m["working_capital_change"] is None

    def test_no_year_ago_quarter_means_no_change_measures(self):
        recent = {k: v for k, v in REV.items() if k[0] == 2026}
        m = fd.compute(base(RevenueFromContractWithCustomerExcludingAssessedTax=flow(recent)), AS_OF)
        assert m["gross_margin_change"] is None and m["operating_margin_change"] is None
        assert m["working_capital_change"] is None and m["ocf_to_net_income"] is not None

    def test_a_restatement_after_as_of_cannot_change_a_measure(self):
        restated = entry("2026-04-01", "2026-06-30", 1.0, "2026-11-01", form="10-Q/A", accn="late")
        late = base(RevenueFromContractWithCustomerExcludingAssessedTax=[*flow(REV), restated])
        assert fd.compute(late, AS_OF)["operating_margin_change"].value == pytest.approx(0.01)


class TestFeatures:
    def test_features_are_not_model_derived_carry_accessions_and_pass_the_point_in_time_guard(self):
        measures = fd.compute(base(), AS_OF)
        fetched = datetime(2026, 8, 9, tzinfo=UTC)  # a forward feature: fetched before the cut-off it is checked at
        feats = fd.as_features("XYZ", measures, retrieved_at=fetched, reconstructed=False)
        assert {f.name for f in feats} == set(fd.MEASURES)
        assert all(not f.llm_derived and f.backtest_eligible and not f.reconstructed and f.source_id for f in feats)
        kept, rejected = point_in_time(feats, datetime(2026, 8, 10, 23, 59, 59, tzinfo=UTC))
        assert len(kept) == 5 and rejected == []
        kept, rejected = point_in_time(feats, datetime(2026, 8, 4, tzinfo=UTC))  # before the Q2 10-Q
        assert kept == [] and len(rejected) == 5

    def test_features_rebuilt_from_history_say_so_by_default(self):
        feats = fd.as_features("XYZ", fd.compute(base(), AS_OF), retrieved_at=datetime(2026, 12, 30, tzinfo=UTC))
        assert feats and all(f.reconstructed for f in feats)

    def test_a_missing_measure_makes_no_feature(self):
        feats = fd.as_features(
            "XYZ", fd.compute(base(OperatingIncomeLoss=None), AS_OF), retrieved_at=datetime(2026, 12, 30, tzinfo=UTC)
        )
        assert "operating_margin_change" not in {f.name for f in feats} and len(feats) == 4
