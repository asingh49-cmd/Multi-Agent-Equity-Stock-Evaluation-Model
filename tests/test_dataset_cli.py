"""``python -m equity_agents dataset``: build and report, with every network call replaced."""

from __future__ import annotations

import io
from datetime import timedelta

from test_dataset import NOW, FakeDatasetEdgar, day_ny, eps_points, fetcher, release

from equity_agents import cli


def deps(fail=()):
    pts = eps_points()
    rels = [release(f"R-{i:02d}", day_ny(p.period_end + timedelta(days=28))) for i, p in enumerate(pts)]
    edgar = FakeDatasetEdgar({"MSFT": 10, "PRGS": 11, "SPOT": 12}, {10: rels, 11: rels, 12: rels}, None, fail=fail)
    return cli.Deps(edgar=lambda: edgar, prices=fetcher, now=lambda: NOW)


SINCE = ["--since", "2019-01-01"]


def run(argv, d=None):
    out = io.StringIO()
    code = cli.main(argv, deps=d or deps(), out=out)
    return code, out.getvalue()


class TestDatasetBuild:
    def test_builds_writes_both_files_and_prints_the_bar_to_beat(self, tmp_path):
        code, text = run(["dataset", "build", "--tickers", "MSFT", *SINCE, "--data-dir", str(tmp_path)])
        assert code == cli.EXIT_OK
        assert (tmp_path / "datasets" / "earnings_events.json").is_file()
        assert (tmp_path / "datasets" / "earnings_events.csv").is_file()
        assert "MSFT" in text and "written:" in text
        assert "baselines, scored walk-forward" in text and "no fold has enough training rows yet" in text

    def test_raw_pulls_land_in_the_store(self, tmp_path):
        run(["dataset", "build", "--tickers", "MSFT", "--since", "2019-01-01", "--data-dir", str(tmp_path)])
        assert any((tmp_path / "raw" / "edgar_companyfacts").iterdir())
        assert any((tmp_path / "raw" / "prices").iterdir())

    def test_a_foreign_filer_is_listed_as_not_built_with_its_reason(self, tmp_path):
        _, text = run(["dataset", "build", "--tickers", "MSFT,SPOT", *SINCE, "--data-dir", str(tmp_path)])
        assert "not built: SPOT: foreign filer" in text

    def test_one_failed_name_exits_incomplete_and_the_rest_are_saved(self, tmp_path):
        code, text = run(
            ["dataset", "build", "--tickers", "MSFT,PRGS", "--since", "2019-01-01", "--data-dir", str(tmp_path)],
            deps(fail=[10]),
        )
        assert code == cli.EXIT_INCOMPLETE and "problem: MSFT: RuntimeError" in text
        assert (tmp_path / "datasets" / "earnings_events.json").is_file()

    def test_nothing_built_is_an_error_and_writes_nothing(self, tmp_path, capsys):
        code, text = run(["dataset", "build", "--tickers", "SPOT", "--data-dir", str(tmp_path)])
        assert code == cli.EXIT_USAGE and "no rows were built" in capsys.readouterr().err
        assert not (tmp_path / "datasets").exists() and "not built: SPOT" in text

    def test_a_bad_date_is_a_clean_error(self, tmp_path, capsys):
        code, _ = run(["dataset", "build", "--since", "last-year", "--data-dir", str(tmp_path)])
        assert code == cli.EXIT_USAGE and "--since must be a date" in capsys.readouterr().err


class TestDatasetReport:
    def test_reports_on_a_saved_table(self, tmp_path):
        run(["dataset", "build", "--tickers", "MSFT", "--since", "2019-01-01", "--data-dir", str(tmp_path)])
        code, text = run(["dataset", "report", "--data-dir", str(tmp_path)])
        assert code == cli.EXIT_OK and "dataset:" in text and "baselines, scored walk-forward" in text

    def test_a_missing_table_says_how_to_make_one(self, tmp_path, capsys):
        code, _ = run(["dataset", "report", "--data-dir", str(tmp_path)])
        assert code == cli.EXIT_USAGE and "dataset build" in capsys.readouterr().err
