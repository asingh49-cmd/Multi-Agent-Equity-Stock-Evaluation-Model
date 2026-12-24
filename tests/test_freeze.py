"""The freeze step: the canary must catch a planted leak and be shown able to; the audit draw is fixed."""

from __future__ import annotations

import random

from test_splits_baselines import make_row

from equity_agents.freeze import (
    CANARY_MIN_ACCURACY,
    audit_rows,
    canary_guard,
    canary_passed,
    canary_teeth,
    format_freeze,
    freeze_report,
)


def many_rows(names=8, years=(2019, 2020, 2021, 2022)):
    rng = random.Random(1)
    rows = []
    for n in range(names):
        for y in years:
            for m, d in ((1, 30), (4, 28), (7, 29), (10, 28)):
                label = rng.choice(["up", "flat", "down"])
                excess = rng.uniform(-0.1, 0.1)
                rows.append(make_row(ticker=f"T{n}", released=(y, m, d), label=label, excess=excess))
    return rows


class TestCanary:
    def test_the_guard_rejects_every_planted_leak(self):
        rows = many_rows()
        assert canary_guard(rows) == {"rows": len(rows), "accepted_by_guard": 0}

    def test_a_model_fed_the_leak_scores_nearly_perfectly_so_the_test_has_teeth(self):
        t = canary_teeth(many_rows())
        assert t["scored"] > 50 and t["accuracy"] >= CANARY_MIN_ACCURACY

    def test_the_canary_fails_if_the_guard_were_to_accept_a_leak(self, monkeypatch):
        import equity_agents.freeze as fz

        monkeypatch.setattr(fz, "features_for", lambda row, feats: (list(feats), []))  # a broken guard
        rep = freeze_report(many_rows(), {}, [])
        assert rep["canary_guard"]["accepted_by_guard"] > 0 and not canary_passed(rep)
        assert "FAILED" in format_freeze(rep)[-1]


class TestAuditAndReport:
    def test_the_audit_draw_is_fixed_and_independent_of_row_order(self):
        rows = many_rows()
        a = audit_rows(rows)
        b = audit_rows(list(reversed(rows)))
        assert [r.release_accession for r in a] == [r.release_accession for r in b]
        assert len(a) == 15 and len({r.release_accession for r in a}) == 15

    def test_the_report_counts_flags_sectors_quarters_and_big_moves(self):
        rows = many_rows(names=2, years=(2020,))
        rows.append(make_row(ticker="T0", released=(2021, 1, 28), excess=0.55, flags=("odd",)))
        rep = freeze_report(rows, {"T0": "Energy", "T1": "Utilities"}, [{"ticker": "X", "reason": "r"}])
        assert rep["rows"] == 9 and rep["names"] == 2
        assert rep["by_sector"] == {"Energy": 5, "Utilities": 4}
        assert rep["by_flag"] == {"odd": 1} and len(rep["moves_over_40_percent"]) == 1
        assert rep["moves_over_40_percent"][0]["excess_return"] == 0.55
        assert len(rep["skipped_names"]) == 1 and "2021Q1" in rep["by_quarter"]
