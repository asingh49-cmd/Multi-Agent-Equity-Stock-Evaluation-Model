from datetime import date, timedelta

import pytest

from equity_agents.eps import (
    EpsPoint,
    Split,
    classify,
    quarterly_eps,
    sue,
    yoy_changes,
)


def fact(start, end, val, filed, accn="a"):
    return {"start": start, "end": end, "val": val, "filed": filed, "accn": accn, "form": "10-Q"}


def facts_doc(entries):
    return {"facts": {"us-gaap": {"EarningsPerShareDiluted": {"units": {"USD/shares": entries}}}}}


def test_first_filed_value_wins_over_a_later_restatement():
    doc = facts_doc(
        [
            fact("2025-01-01", "2025-03-31", 1.00, "2025-04-25", "orig"),
            fact("2025-01-01", "2025-03-31", 0.80, "2026-04-25", "restated"),
        ]
    )
    [p] = quarterly_eps(doc, splits=[])
    assert p.eps == 1.00 and p.accession == "orig" and p.filed == date(2025, 4, 25)


def test_comparative_in_next_years_filing_does_not_replace_the_original():
    doc = facts_doc(
        [
            fact("2025-01-01", "2025-03-31", 1.00, "2025-04-25"),
            fact("2025-01-01", "2025-03-31", 1.00, "2026-04-25"),
            fact("2026-01-01", "2026-03-31", 1.50, "2026-04-25"),
        ]
    )
    points = quarterly_eps(doc, splits=[])
    assert [(p.period_end, p.filed) for p in points] == [
        (date(2025, 3, 31), date(2025, 4, 25)),
        (date(2026, 3, 31), date(2026, 4, 25)),
    ]


def test_year_to_date_periods_are_ignored_and_q4_is_derived_and_flagged():
    doc = facts_doc(
        [
            fact("2025-01-01", "2025-03-31", 1.0, "2025-04-25"),
            fact("2025-04-01", "2025-06-30", 1.1, "2025-07-25"),
            fact("2025-01-01", "2025-06-30", 2.1, "2025-07-25"),  # six-month YTD: ignored
            fact("2025-07-01", "2025-09-30", 1.2, "2025-10-25"),
            fact("2025-01-01", "2025-12-31", 5.0, "2026-02-10"),  # annual
        ]
    )
    points = quarterly_eps(doc, splits=[])
    assert [p.period_end for p in points] == [
        date(2025, 3, 31),
        date(2025, 6, 30),
        date(2025, 9, 30),
        date(2025, 12, 31),
    ]
    q4 = points[-1]
    assert q4.derived and q4.eps == pytest.approx(1.7)
    assert not any(p.derived for p in points[:-1])


def test_annual_without_three_quarters_is_not_derived():
    doc = facts_doc([fact("2025-01-01", "2025-12-31", 5.0, "2026-02-10")])
    assert quarterly_eps(doc, splits=[]) == []


def test_missing_tag_returns_empty():
    assert quarterly_eps({"facts": {"us-gaap": {}}}, splits=[]) == []


def point(end, eps, filed, **kw):
    return EpsPoint(end, eps, filed, "a", **kw)


def history(n_quarters, step=0.1, start_year=2020):
    """Quarterly points with EPS rising by ``step`` a quarter, filed 25 days after quarter end."""
    ends = []
    y, m = start_year, 3
    for _ in range(n_quarters):
        day = 31 if m in (3, 12) else 30
        ends.append(date(y, m, day))
        m += 3
        if m > 12:
            m, y = 3, y + 1
    pts = []
    for i, e in enumerate(ends):
        pts.append(point(e, 1.0 + step * i, e + timedelta(days=25)))
    return pts


def test_yoy_changes_pairs_with_the_year_ago_quarter():
    pts = history(6)
    changes = yoy_changes(pts)
    assert len(changes) == 2  # only the 5th and 6th quarters have a year-ago match
    assert all(c == pytest.approx(0.4) for _, c in changes)


def test_sue_needs_a_full_window():
    pts = history(12)  # 8 changes exist for quarters 5 to 12, so the 12th has only 7 prior
    assert sue(pts, pts[-1], splits=[]) is None


def test_sue_computed_and_classed():
    # Constant growth makes every change equal, so the std is zero and SUE is undefined.
    pts = history(14)
    assert sue(pts, pts[-1], splits=[]) is None

    # Alternate the step so changes vary; then make the latest quarter jump.
    eps = [1.0, 1.1, 1.0, 1.2, 1.1, 1.3, 1.1, 1.4, 1.2, 1.5, 1.2, 1.6, 1.3, 1.7, 3.5]
    pts = [point(p.period_end, e, p.filed) for p, e in zip(history(15), eps, strict=True)]
    result = sue(pts, pts[-1], splits=[])
    assert result is not None
    assert result.n_window == 8
    assert result.value > 0.5 and result.label == "up"


def test_sue_uses_only_changes_public_before_the_target():
    eps = [1.0, 1.1, 1.0, 1.2, 1.1, 1.3, 1.1, 1.4, 1.2, 1.5, 1.2, 1.6, 1.3, 1.7, 3.5]
    pts = [point(p.period_end, e, p.filed) for p, e in zip(history(15), eps, strict=True)]
    target = pts[-1]
    base = sue(pts, target, splits=[])
    # An extra later quarter must not change the SUE of the earlier target.
    later = point(date(2024, 3, 31), 9.9, date(2099, 1, 1))
    assert sue([*pts, later], target, splits=[]).value == pytest.approx(base.value)


def test_sue_as_of_hides_the_target_if_not_yet_filed():
    eps = [1.0, 1.1, 1.0, 1.2, 1.1, 1.3, 1.1, 1.4, 1.2, 1.5, 1.2, 1.6, 1.3, 1.7, 3.5]
    pts = [point(p.period_end, e, p.filed) for p, e in zip(history(15), eps, strict=True)]
    assert sue(pts, pts[-1], splits=[], as_of=pts[-1].filed.replace(year=pts[-1].filed.year - 1)) is None


@pytest.mark.parametrize(
    "value,label", [(0.51, "up"), (0.5, "flat"), (0.0, "flat"), (-0.5, "flat"), (-0.51, "down")]
)
def test_thresholds_are_strict_and_fixed(value, label):
    assert classify(value) == label


# --- stock splits (found by a live check on Netflix's 10-for-1 split) -------------------------------------

VARIED = [1.0, 1.1, 1.0, 1.2, 1.1, 1.3, 1.1, 1.4, 1.2, 1.5, 1.2, 1.6, 1.3, 1.7, 3.5]


def split_history(split_after_index, ratio):
    """History whose values before the split are filed on the old basis (x ratio) and after on the new basis."""
    pts = []
    for i, p in enumerate(history(15)):
        scale = ratio if i <= split_after_index else 1.0
        pts.append(point(p.period_end, VARIED[i] * scale, p.filed))
    return pts


def test_a_split_without_declaring_it_breaks_the_sue():
    pts = split_history(9, 10.0)
    wrong = sue(pts, pts[-1], splits=[])
    right = sue(split_history(-1, 1.0), split_history(-1, 1.0)[-1], splits=[])
    assert wrong is None or wrong.label != right.label or abs(wrong.value - right.value) > 1.0


def test_declared_split_restores_the_unsplit_sue():
    pts = split_history(9, 10.0)
    # The split takes effect between the 10th quarter's filing and the 11th quarter's.
    effective = pts[9].filed + (pts[10].filed - pts[9].filed) // 2
    assert pts[9].filed < effective < pts[10].filed
    got = sue(pts, pts[-1], splits=[Split(effective, 10.0)])
    clean = split_history(-1, 1.0)
    want = sue(clean, clean[-1], splits=[])
    assert got.value == pytest.approx(want.value)
    assert got.label == want.label


def test_a_split_after_the_target_is_not_applied():
    pts = split_history(-1, 1.0)
    future_split = Split(date(2099, 1, 1), 10.0)
    assert sue(pts, pts[-1], splits=[future_split]).value == pytest.approx(
        sue(pts, pts[-1], splits=[]).value
    )


def test_derived_q4_is_computed_on_the_annual_filings_share_basis():
    # Q1 to Q3 filed before a 10-for-1 split on the old basis; the 10-K filed after it, on the new basis.
    doc = facts_doc(
        [
            fact("2025-01-01", "2025-03-31", 10.0, "2025-04-25"),
            fact("2025-04-01", "2025-06-30", 10.0, "2025-07-25"),
            fact("2025-07-01", "2025-09-30", 10.0, "2025-10-25"),
            fact("2025-01-01", "2025-12-31", 4.0, "2026-02-10"),  # 4.00 per new share = 40 per old share
        ]
    )
    [*_, q4] = quarterly_eps(doc, splits=[Split(date(2025, 11, 17), 10.0)])
    assert q4.derived
    assert q4.eps == pytest.approx(1.0)  # 4.00 - (10 + 10 + 10) / 10
    # Without declaring the split the same data gives a nonsense negative quarter.
    [*_, bad] = quarterly_eps(doc, splits=[])
    assert bad.eps == pytest.approx(-26.0)
