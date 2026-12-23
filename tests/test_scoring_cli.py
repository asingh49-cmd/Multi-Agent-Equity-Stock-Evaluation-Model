"""Scoring the universe now, and the ``model`` and ``forward`` commands, with every network call replaced."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from test_backtest import DATES, label_of
from test_dataset import FakeDatasetEdgar, day_ny, eps_points, release, weekday_bars
from test_splits_baselines import make_row

from equity_agents import cli
from equity_agents.forward import LOG_NAME, append_entries, load, verify_chain
from equity_agents.prices import SECTOR_ETF, PricePull
from equity_agents.scoring import ScoringError, score_universe

TICKERS = ["NFLX", "PRGS", "CMCSA", "MSFT", "META", "VZ", "AMD", "FOXA", "NVDA"]
AS_OF = datetime(2022, 1, 5, 15, tzinfo=UTC)  # a Wednesday morning in New York
BUILT = AS_OF - timedelta(hours=1)


def world(seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for i, t in enumerate(TICKERS):
        for d in DATES:
            v = float(rng.normal(0, 1.5))
            ex = float(np.clip(v * 0.02 + rng.normal(0, 0.01), -0.25, 0.25))
            released = (d[0], d[1], d[2] + i % 3)
            rows.append(make_row(ticker=t, released=released, label=label_of(v), excess=ex, sue_value=v))
    return rows


def pulls_for(retrieved=BUILT, end=date(2022, 1, 4)):
    out = {}
    for sym in [*TICKERS, *set(SECTOR_ETF.values())]:
        flat = sym in SECTOR_ETF.values()
        out[sym] = PricePull(sym, retrieved, weekday_bars(date(2017, 6, 1), end, 0.0 if flat else 0.01, flat=flat), ())
    return out


def score(rows=None, pulls=None, **kw):
    return score_universe(rows or world(), pulls or pulls_for(), AS_OF, dataset_built_at=BUILT, **kw)


class TestScoreUniverse:
    def test_every_evaluated_name_gets_an_entry_and_the_foreign_filers_say_why_not(self):
        by = {b["ticker"]: b for b in score()}
        assert len(by) == 11 and set(TICKERS) <= set(by)
        assert all(by[t]["skipped"] is None for t in TICKERS)
        assert "no dataset rows" in by["SKHY"]["skipped"] and "no dataset rows" in by["SPOT"]["skipped"]

    def test_ranks_are_one_to_n_with_the_highest_score_first(self):
        scored = sorted((b for b in score() if not b["skipped"]), key=lambda b: b["rank_sue"])
        assert [b["rank_sue"] for b in scored] == list(range(1, 10))
        assert [b["score_sue"] for b in scored] == sorted((b["score_sue"] for b in scored), reverse=True)
        assert sorted(b["rank_return"] for b in scored) == list(range(1, 10))

    def test_the_score_is_p_up_minus_p_down(self):
        for b in (b for b in score() if not b["skipped"]):
            assert b["score_sue"] == pytest.approx(b["proba"]["up"] - b["proba"]["down"], abs=2e-6)
            assert sum(b["proba"].values()) == pytest.approx(1.0, abs=1e-5) and -1 <= b["score_sue"] <= 1

    def test_one_model_scores_everyone_and_the_entry_says_what_it_was_trained_on(self):
        scored = [b for b in score() if not b["skipped"]]
        assert len({b["model"]["sue_id"] for b in scored}) == 1 == len({b["model"]["return_id"] for b in scored})
        m = scored[0]["model"]
        assert m["train_rows_sue"] >= 30 and m["labels_known_by"] == AS_OF.isoformat()
        assert set(scored[0]["baselines"]) == {"majority", "last_class", "last_reaction_positive"}

    def test_every_signal_was_public_before_the_log_time(self):
        for b in (b for b in score() if not b["skipped"]):
            assert all(datetime.fromisoformat(t) <= AS_OF for t in b["signal_available_at"].values())

    def test_a_name_with_a_missing_signal_is_skipped_with_the_reason_not_imputed(self):
        pulls = pulls_for()
        del pulls["XLK"]  # MSFT and PRGS lose their drift signal
        by = {b["ticker"]: b for b in score(pulls=pulls)}
        assert "pre_drift_20d" in by["MSFT"]["skipped"] and by["NFLX"]["skipped"] is None
        assert "rank_sue" not in by["MSFT"]

    def test_a_pull_fetched_after_the_log_time_is_refused_by_the_live_guard(self):
        late = pulls_for(retrieved=AS_OF + timedelta(hours=1))
        assert all("fetched" in b["skipped"] for b in score(pulls=late) if b["ticker"] in TICKERS)

    def test_too_little_history_is_an_error_not_a_thin_fit(self):
        with pytest.raises(ScoringError, match="need 30"):
            score(rows=world()[:20])

    def test_a_naive_log_time_is_refused(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            score_universe(world(), pulls_for(), datetime(2022, 1, 5), dataset_built_at=BUILT)

    def test_it_is_deterministic(self):
        assert score() == score()

    def test_its_output_is_a_valid_log_entry_set(self, tmp_path):
        append_entries(tmp_path, score())
        assert verify_chain(load(tmp_path)[0]) == []

    def test_only_requested_tickers_are_scored(self):
        assert {b["ticker"] for b in score(tickers=["MSFT", "NFLX"])} == {"MSFT", "NFLX"}

    def test_a_row_released_after_the_log_time_is_never_a_training_row(self):
        rows = world()
        future = replace(
            rows[-1], release_published_at=AS_OF + timedelta(days=20), end_day=AS_OF.date() + timedelta(days=27)
        )
        a = score(rows=rows)[0]["model"]["train_rows_sue"]
        assert score(rows=[*rows, future])[0]["model"]["train_rows_sue"] == a


# --- commands -----------------------------------------------------------------------------------------------

NOW = datetime(2021, 6, 1, 12, tzinfo=UTC)  # a Tuesday morning; the last synthetic bar is Monday 2021-05-31


def fetch(ticker, start, end):
    flat = ticker in SECTOR_ETF.values()
    return weekday_bars(start, min(end, date(2021, 5, 31)), 0.0 if flat else 0.01, flat=flat), []


def deps(fail=()):
    pts = eps_points()
    rels = [release(f"R-{i:02d}", day_ny(p.period_end + timedelta(days=28))) for i, p in enumerate(pts)]
    ciks = {t: i + 1 for i, t in enumerate(TICKERS)}
    edgar = FakeDatasetEdgar(ciks, {c: rels for c in ciks.values()}, None, fail=[ciks[t] for t in fail])
    return cli.Deps(edgar=lambda: edgar, prices=fetch, now=lambda: NOW)


def run(argv, tmp_path, d=None):
    out = io.StringIO()
    code = cli.main([*argv, "--data-dir", str(tmp_path)], deps=d or deps(), out=out)
    return code, out.getvalue()


class TestModelCommand:
    def test_backtest_runs_on_a_saved_dataset_and_writes_its_report(self, tmp_path):
        assert run(["dataset", "build"], tmp_path)[0] == cli.EXIT_OK
        code, text = run(["model", "backtest"], tmp_path)
        assert code == cli.EXIT_OK and "walk-forward backtest" in text and "(must be 0)" in text
        assert "tree models, pre-registered 2026-12-24" in text and "99% interval" in text
        assert (tmp_path / "models" / "backtest.json").is_file()

    def test_without_a_dataset_it_says_how_to_build_one(self, tmp_path, capsys):
        code, _ = run(["model", "backtest"], tmp_path)
        assert code == cli.EXIT_USAGE and "dataset build" in capsys.readouterr().err


class TestForwardCommand:
    def test_a_dry_run_shows_the_ranking_and_writes_nothing(self, tmp_path):
        code, text = run(["forward", "log", "--dry-run"], tmp_path)
        assert code == cli.EXIT_OK and "dry run: nothing was written" in text and "rank" in text
        assert "skipped SKHY" in text and not (tmp_path / "forward_log" / LOG_NAME).exists()

    def test_logging_appends_one_entry_per_name_and_the_chain_holds(self, tmp_path):
        code, text = run(["forward", "log"], tmp_path)
        assert code == cli.EXIT_OK and "appended 11 entries" in text
        run(["forward", "log"], tmp_path)
        entries, _ = load(tmp_path / "forward_log")
        assert len(entries) == 22 and verify_chain(entries) == []
        _, report = run(["forward", "report"], tmp_path)
        assert "chain: intact" in report and "22 entries (18 scored, 4 skipped" in report

    def test_a_failed_fetch_leaves_the_log_untouched(self, tmp_path):
        code, text = run(["forward", "log"], tmp_path, deps(fail=["MSFT"]))
        assert code == cli.EXIT_INCOMPLETE and "log was not touched" in text
        assert not (tmp_path / "forward_log" / LOG_NAME).exists()

    def test_a_tampered_log_blocks_writing_and_shows_in_the_report(self, tmp_path, capsys):
        run(["forward", "log"], tmp_path)
        path = tmp_path / "forward_log" / LOG_NAME
        path.write_text(path.read_text(encoding="utf-8").replace("NFLX", "XXXX", 1), encoding="utf-8")
        code, _ = run(["forward", "log"], tmp_path)
        assert code == cli.EXIT_USAGE and "broken" in capsys.readouterr().err
        code, report = run(["forward", "report"], tmp_path)
        assert code == cli.EXIT_INCOMPLETE and "BROKEN" in report

    def test_grading_before_any_release_has_an_outcome_grades_nothing(self, tmp_path):
        run(["forward", "log"], tmp_path)
        code, text = run(["forward", "grade"], tmp_path)
        assert code == cli.EXIT_OK and "graded 0 entries" in text
        assert not (tmp_path / "forward_log" / "grades.jsonl").exists()
