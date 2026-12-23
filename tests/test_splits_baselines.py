"""Walk-forward folds, the feature guard, and the naive baselines, on a table small enough to score by hand."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from test_dataset import ny

from equity_agents.baselines import (
    baseline_report,
    format_report,
    majority_class,
    previous_row,
    score_return,
    score_sue,
    wilson,
)
from equity_agents.dataset import Row
from equity_agents.features import Feature
from equity_agents.prices import NY
from equity_agents.splits import features_for, quarter_of, quarter_start, walk_forward


def make_row(ticker="AAA", released=(2020, 1, 30), label="up", excess=0.01, **kw) -> Row:
    at = ny(*released)
    day = at.astimezone(NY).date()
    base = dict(
        ticker=ticker, period_end=day - timedelta(days=30), release_accession=f"{ticker}-{day}",
        release_published_at=at, release_time_source="sec_acceptance", release_timing="amc", n_releases=1, etf="XLK",
        eps_accession="E", eps_filed=day + timedelta(days=10), eps_derived=False, sue_value=0.0, sue_label=label,
        sue_n_window=8, baseline_day=day, end_day=day + timedelta(days=7), raw_return=excess, excess_return=excess,
        flags=(), sue_usable=True, return_usable=True,
    )  # fmt: skip
    return Row(**{**base, **kw})


# One company, six quarters, the labels and reactions used in the hand calculations below.
RELEASES = [(2020, 1, 30), (2020, 4, 30), (2020, 7, 30), (2020, 10, 29), (2021, 1, 28), (2021, 4, 29)]
LABELS = ["up", "up", "down", "up", "up", "flat"]
EXCESS = [0.05, -0.02, -0.04, 0.06, 0.03, -0.01]


def table() -> list[Row]:
    return [make_row(released=d, label=lab, excess=x) for d, lab, x in zip(RELEASES, LABELS, EXCESS, strict=True)]


class TestQuarters:
    def test_quarter_is_by_new_york_date(self):
        assert quarter_of(datetime(2020, 4, 1, 2, 0, tzinfo=UTC)) == "2020Q1"  # still March 31 in New York
        assert quarter_of(ny(2020, 4, 1, 9, 0)) == "2020Q2"

    def test_quarter_start_is_a_new_york_midnight(self):
        assert quarter_start("2020Q3") == datetime(2020, 7, 1, tzinfo=NY).astimezone(UTC)


class TestWalkForward:
    def test_each_fold_trains_only_on_labels_known_before_its_quarter(self):
        folds = walk_forward(table(), "sue", min_train=2)
        assert [f.test_quarter for f in folds] == ["2020Q3", "2020Q4", "2021Q1", "2021Q2"]
        for f in folds:
            assert all(r.label_known_at("sue") <= f.train_cutoff for r in f.train)
            assert all(r.release_published_at >= f.train_cutoff for r in f.test)

    def test_a_label_that_closes_in_the_test_quarter_is_not_trained_on(self):
        late = make_row(released=(2020, 3, 30), label="down", end_day=date(2020, 4, 6), eps_filed=date(2020, 4, 10))
        early = make_row(released=(2020, 1, 30))
        rows = [early, late, make_row(released=(2020, 4, 30)), make_row(released=(2020, 5, 5))]
        for target in ("sue", "return"):
            fold = next(f for f in walk_forward(rows, target, min_train=1) if f.test_quarter == "2020Q2")
            assert early in fold.train and late not in fold.train  # known only in April: after the quarter began

    def test_a_row_released_inside_the_test_quarter_is_never_training_data_even_if_its_label_looks_early(self):
        odd = make_row(released=(2020, 5, 5), eps_filed=date(2020, 3, 1), end_day=date(2020, 3, 2))  # stamps predate it
        rows = [make_row(released=(2020, 1, 30)), odd, make_row(released=(2020, 5, 20))]
        fold = next(f for f in walk_forward(rows, "sue", min_train=1) if f.test_quarter == "2020Q2")
        assert odd not in fold.train and odd in fold.test

    def test_unusable_rows_are_in_neither_side(self):
        bad = make_row(released=(2020, 7, 30), n_releases=2, sue_usable=False, return_usable=False)
        folds = walk_forward([*table(), bad], "sue", min_train=2)
        assert all(bad not in f.train and bad not in f.test for f in folds)

    def test_too_little_history_gives_no_fold_rather_than_a_thin_one(self):
        assert walk_forward(table(), "sue", min_train=40) == []

    def test_the_split_is_by_time_never_random(self):
        shuffled = list(reversed(table()))

        def shape(rows):
            folds = walk_forward(rows, "sue", min_train=2)
            return [(f.test_quarter, [r.release_accession for r in f.test]) for f in folds]

        assert shape(table()) == shape(shuffled)


class TestFeatureGuard:
    def feat(self, available, retrieved=None, llm=False, ticker="AAA", name="x") -> Feature:
        return Feature(ticker, name, 1.0, "src", available, retrieved or available, llm)

    def test_only_what_was_public_and_fetched_before_the_release_is_kept(self):
        row = make_row(released=(2020, 4, 30))
        before = self.feat(row.release_published_at - timedelta(hours=1), name="before")
        at_release = self.feat(row.release_published_at, name="at")
        after = self.feat(row.release_published_at + timedelta(minutes=1), name="after")
        released = row.release_published_at
        fetched_late = self.feat(released - timedelta(days=2), released + timedelta(days=1), name="late")
        kept, rejected = features_for(row, [before, at_release, after, fetched_late])
        assert [f.name for f in kept] == ["before"]
        assert {r["name"] for r in rejected} == {"at", "after", "late"}
        assert all("reason" in r for r in rejected)

    def test_model_written_features_never_reach_a_backtest(self):
        row = make_row()
        kept, rejected = features_for(row, [self.feat(row.release_published_at - timedelta(days=1), llm=True)])
        assert kept == [] and "model-derived" in rejected[0]["reason"]

    def test_other_companies_features_are_ignored(self):
        row = make_row()
        kept, rejected = features_for(row, [self.feat(row.release_published_at - timedelta(days=1), ticker="BBB")])
        assert kept == [] and rejected == []


class TestWilson:
    def test_known_values(self):
        lo, hi = wilson(5, 10)
        assert (round(lo, 4), round(hi, 4)) == (0.2366, 0.7634)

    def test_edges(self):
        assert wilson(0, 0) == (0.0, 1.0)
        assert wilson(10, 10)[1] == 1.0 and wilson(0, 10)[0] == 0.0


class TestBaselines:
    def test_majority_class_and_its_tie_rule(self):
        up2 = [make_row(label="up"), make_row(label="up"), make_row(label="down")]
        assert majority_class(up2) == "up"
        assert majority_class([make_row(label="up"), make_row(label="down")]) == "up"  # up before down in a tie
        assert majority_class([make_row(label="down"), make_row(label="flat")]) == "flat"  # flat wins ties
        assert majority_class([]) is None

    def test_previous_row_must_have_been_known_at_the_time(self):
        a = make_row(released=(2020, 1, 30))
        b = make_row(released=(2020, 2, 3), eps_filed=date(2020, 2, 20))  # label known only after c's release
        c = make_row(released=(2020, 2, 10))
        by = {"AAA": [a, b, c]}
        assert previous_row(c, by, "sue") == a
        assert previous_row(a, by, "sue") is None

    def test_sue_scores_match_the_hand_calculation(self):
        rows = table()
        out = score_sue(rows, walk_forward(rows, "sue", min_train=2))
        assert out["folds"] == 4 and out["n_test_rows"] == 4
        assert out["test_label_counts"] == {"up": 2, "flat": 1, "down": 1}
        assert (out["always_most_common_class"]["correct"], out["always_most_common_class"]["n"]) == (2, 4)
        assert (out["same_class_as_last_quarter"]["correct"], out["same_class_as_last_quarter"]["n"]) == (1, 4)

    def test_return_scores_match_the_hand_calculation(self):
        rows = table()
        out = score_return(rows, walk_forward(rows, "return", min_train=2))
        assert out["n_test_rows"] == 4
        assert out["predict_zero_mean_abs_excess_return"]["value"] == pytest.approx(0.035)
        assert (out["share_positive"]["correct"], out["share_positive"]["n"]) == (2, 4)
        assert (out["sign_of_last_reaction"]["correct"], out["sign_of_last_reaction"]["n"]) == (2, 4)

    def test_report_text_states_n_and_intervals_and_the_independence_caveat(self):
        lines = "\n".join(format_report(baseline_report(table(), min_train=2)))
        assert "n=4" in lines and "95% CI" in lines and "Rows are not independent" in lines

    def test_a_table_too_small_to_fold_says_so_instead_of_inventing_numbers(self):
        lines = "\n".join(format_report(baseline_report(table())))
        assert "no fold has enough training rows yet" in lines
