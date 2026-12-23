"""The earnings-event dataset: matching releases to quarters, both targets, the splits ledger and the files.

Synthetic data with known answers throughout: a stock rising 1% a day against a flat ETF has a 5-day excess return of
exactly ``1.01**5 - 1``, and EPS is built so the SUE can be checked against ``eps.sue`` directly.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from equity_agents import eps as E
from equity_agents.dataset import (
    DATASET_FILE,
    MAX_GAP_DAYS,
    Row,
    assign_releases,
    build_dataset,
    build_rows,
    load_dataset,
    save_dataset,
    share_count_splits,
)
from equity_agents.edgar import Filing
from equity_agents.prices import NY, Bar, PricePull
from equity_agents.store import RawStore

EXCESS_5D = 1.01**5 - 1


def ny(y, m, d, h=16, mi=5) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=NY).astimezone(UTC)


def day_ny(d: date, h: int = 16, mi: int = 5) -> datetime:
    return ny(d.year, d.month, d.day, h, mi)


def release(acc: str, at: datetime, items: str = "2.02,9.01") -> Filing:
    return Filing(1, acc, "8-K", at.date().isoformat(), at, "x.htm", items)


def quarter_ends(first: date, n: int) -> list[date]:
    out, y, m = [], first.year, first.month
    for _ in range(n):
        out.append(date(y, m, [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]))
        m += 3
        if m > 12:
            m, y = m - 12, y + 1
    return out


def eps_points(n: int = 24, first: date = date(2015, 3, 31)) -> list[E.EpsPoint]:
    """EPS with year-over-year changes that vary (so SUE has a standard deviation), filed 25 days after quarter-end."""
    return [
        E.EpsPoint(end, 1.0 + 0.1 * i + 0.05 * (i % 3), end + timedelta(days=25), f"EPS-{i:02d}")
        for i, end in enumerate(quarter_ends(first, n))
    ]


def weekday_bars(start: date, end: date, daily: float, flat: bool = False) -> tuple[Bar, ...]:
    bars, d, px = [], start, 100.0
    while d <= end:
        if d.weekday() < 5:
            bars.append(Bar(d, px, px))
            px = px if flat else px * (1 + daily)
        d += timedelta(days=1)
    return tuple(bars)


def pulls(start=date(2015, 1, 1), end=date(2021, 3, 31), etf_start: date | None = None):
    at = datetime(2021, 6, 1, tzinfo=UTC)
    stock = PricePull("MSFT", at, weekday_bars(start, end, 0.01), ())
    etf = PricePull("XLK", at, weekday_bars(etf_start or start, end, 0.0, flat=True), ())
    return stock, etf


class TestAssignReleases:
    def test_a_release_goes_to_the_latest_quarter_that_ended_a_week_before(self):
        pts = eps_points(6)
        r = release("R1", ny(2016, 4, 28))  # 28 days after the 2016-03-31 quarter
        by_q, unmatched = assign_releases([r], pts)
        assert list(by_q) == [date(2016, 3, 31)] and not unmatched

    def test_too_soon_after_a_quarter_end_belongs_to_the_one_before(self):
        pts = eps_points(6)  # quarter-ends include 2015-12-31 and 2016-03-31
        by_q, _ = assign_releases([release("R", ny(2016, 4, 3))], pts)  # 3 days after 2016-03-31: still Q4 2015's
        assert list(by_q) == [date(2015, 12, 31)] or not by_q  # gap to 2015-12-31 is 94 days, within the limit

    def test_two_releases_for_one_quarter_are_both_kept_earliest_first(self):
        pts = eps_points(6)
        late, early = release("LATE", ny(2016, 5, 20)), release("EARLY", ny(2016, 4, 28))
        by_q, _ = assign_releases([late, early], pts)
        assert [f.accession for f in by_q[date(2016, 3, 31)]] == ["EARLY", "LATE"]

    def test_a_release_far_from_any_known_quarter_is_unmatched(self):
        pts = eps_points(3)  # ends 2015-03-31 .. 2015-09-30
        far = release("FAR", ny(2015, 9, 30) + timedelta(days=MAX_GAP_DAYS + 5))
        # beyond the projected next quarter-end too: nothing to attach it to
        assert assign_releases([far], pts)[0] == {}

    def test_a_preliminary_release_for_an_unfiled_quarter_is_not_attached_to_the_last_one(self):
        pts = eps_points(8)
        last = pts[-1].period_end
        prelim = release("PRELIM", ny(2017, 1, 1) + timedelta(days=(last - date(2017, 1, 1)).days + 108))
        by_q, unmatched = assign_releases([prelim], pts)
        assert last not in by_q and [u.accession for u in unmatched] == ["PRELIM"]

    def test_no_eps_points_means_nothing_matches(self):
        by_q, unmatched = assign_releases([release("R", ny(2016, 4, 28))], [])
        assert by_q == {} and len(unmatched) == 1


class TestShareCountSplits:
    @pytest.mark.parametrize("ratio", [2.0, 1.5, 4.0, 10.0, 7.0, 0.1, 0.5, 1.25])
    def test_simple_ratios_are_splits(self, ratio):
        real, ignored = share_count_splits([E.Split(date(2020, 1, 2), ratio)])
        assert len(real) == 1 and not ignored

    @pytest.mark.parametrize("ratio", [1.067, 16 / 15 + 0.0004, 1.0381, 1.0047, 1.0662])
    def test_spin_off_style_adjustments_are_not(self, ratio):
        real, ignored = share_count_splits([E.Split(date(2026, 1, 5), ratio)])
        assert not real and len(ignored) == 1


class TestBuildRows:
    def build(self, releases, points=None, since=date(2019, 1, 1), splits=(), stock=None, etf=None):
        points = points or eps_points()
        s, e = stock or pulls()[0], etf or pulls()[1]
        return build_rows("MSFT", releases, points, list(splits), s, e, since=since)

    def releases_for(self, points):
        return [release(f"REL-{i:02d}", day_ny(p.period_end + timedelta(days=28))) for i, p in enumerate(points)]

    def test_one_row_per_quarter_with_both_targets(self):
        pts = eps_points()
        rows, diag = self.build(self.releases_for(pts), pts)
        in_range = [p.period_end for p in pts if p.period_end + timedelta(days=28) >= date(2019, 1, 1)]
        assert [r.period_end for r in rows] == in_range
        r = rows[-1]
        assert r.release_timing == "amc"
        assert r.excess_return == pytest.approx(EXCESS_5D, rel=1e-9)
        assert r.raw_return == pytest.approx(EXCESS_5D, rel=1e-9)  # the ETF is flat, so raw equals excess
        assert r.etf == "XLK"
        assert diag["rows"] == len(rows) == diag["sue_usable"] == diag["return_usable"]

    def test_the_sue_is_the_one_eps_py_computes(self):
        pts = eps_points()
        rows, _ = self.build(self.releases_for(pts), pts)
        r = rows[-1]
        want = E.sue(pts, next(p for p in pts if p.period_end == r.period_end), splits=[])
        assert (r.sue_value, r.sue_label, r.sue_n_window) == (want.value, want.label, want.n_window)
        assert r.eps_filed == want.period_end + timedelta(days=25)

    def test_rows_before_since_are_dropped_by_release_date(self):
        pts = eps_points()
        rows, _ = self.build(self.releases_for(pts), pts, since=date(2020, 1, 1))
        assert all(r.release_published_at.astimezone(NY).date() >= date(2020, 1, 1) for r in rows)

    def test_a_quarter_with_two_releases_is_kept_but_not_usable(self):
        pts = eps_points()
        rels = self.releases_for(pts)
        extra = release("EXTRA", rels[-1].accepted_at + timedelta(days=3))
        rows, diag = self.build([*rels, extra], pts)
        r = rows[-1]
        assert r.n_releases == 2 and "multiple_releases" in r.flags
        assert not r.sue_usable and not r.return_usable
        assert r.release_accession == rels[-1].accession  # the earlier one is the one measured
        assert diag["multiple_releases"] == 1

    def test_early_quarters_have_no_sue_but_still_a_return(self):
        pts = eps_points()
        rows, _ = self.build(self.releases_for(pts), pts, since=date(2015, 4, 1))
        first = rows[0]
        assert first.sue_value is None and not first.sue_usable
        assert any(f.startswith("no_sue") for f in first.flags)
        assert first.return_usable

    def test_a_release_inside_the_session_is_flagged_intraday(self):
        pts = eps_points()
        rels = self.releases_for(pts)
        rels[-1] = release("MID", day_ny(pts[-1].period_end + timedelta(days=28), 11, 0))
        rows, diag = self.build(rels, pts)
        assert rows[-1].release_timing == "intraday" and "intraday" in rows[-1].flags and diag["intraday"] == 1

    def test_a_derived_q4_is_flagged(self):
        pts = eps_points()
        pts[-1] = E.EpsPoint(pts[-1].period_end, pts[-1].eps, pts[-1].filed, "DER", derived=True)
        rows, _ = self.build(self.releases_for(pts), pts)
        assert "eps_derived" in rows[-1].flags and rows[-1].eps_derived

    def test_a_window_that_has_not_closed_is_pending_not_missing(self):
        pts = eps_points()
        rels = self.releases_for(pts)
        stock, etf = pulls(end=pts[-1].period_end + timedelta(days=30))  # bars stop 2 days after the last release
        rows, diag = self.build(rels, pts, stock=stock, etf=etf)
        assert "return_pending" in rows[-1].flags and rows[-1].excess_return is None and not rows[-1].return_usable
        assert rows[-1].sue_usable  # the SUE label does not need prices
        assert diag["return_pending"] >= 1

    def test_an_etf_that_did_not_exist_yet_leaves_the_return_empty_with_a_reason(self):
        pts = eps_points()
        stock, etf = pulls(etf_start=date(2019, 6, 1))
        rows, _ = self.build(self.releases_for(pts), pts, stock=stock, etf=etf)
        early = [r for r in rows if r.release_published_at.date() < date(2019, 6, 1)]
        assert early and all("no_etf_coverage" in r.flags and not r.return_usable and r.sue_usable for r in early)
        assert all(r.return_usable for r in rows if r.release_published_at.date() > date(2019, 7, 1))

    def test_a_pull_taken_before_the_window_closed_is_refused_and_flagged(self):
        pts = eps_points()
        stock, etf = pulls()
        stale = PricePull(stock.ticker, datetime(2016, 1, 1, tzinfo=UTC), stock.bars, ())
        rows, _ = self.build(self.releases_for(pts), pts, stock=stale, etf=etf)
        assert all(any(f.startswith("price_error") for f in r.flags) and not r.return_usable for r in rows)

    def test_a_split_after_the_filing_changes_nothing_in_an_earlier_sue(self):
        pts = eps_points()
        later = E.Split(date(2024, 1, 2), 10.0)  # after every row
        a, _ = self.build(self.releases_for(pts), pts)
        b, _ = self.build(self.releases_for(pts), pts, splits=[later])
        assert [r.sue_value for r in a] == [r.sue_value for r in b]


class TestRowAndFiles:
    def row(self, **kw) -> Row:
        base = dict(
            ticker="MSFT", period_end=date(2020, 3, 31), release_accession="A",
            release_published_at=ny(2020, 4, 28), release_time_source="sec_acceptance", release_timing="amc",
            n_releases=1, etf="XLK", eps_accession="E", eps_filed=date(2020, 4, 30), eps_derived=False,
            sue_value=1.2, sue_label="up", sue_n_window=8, baseline_day=date(2020, 4, 28), end_day=date(2020, 5, 5),
            raw_return=0.05, excess_return=0.04, flags=(), sue_usable=True, return_usable=True,
        )  # fmt: skip
        return Row(**{**base, **kw})

    def test_prediction_time_is_just_before_the_release(self):
        r = self.row()
        assert r.prediction_time == r.release_published_at - timedelta(seconds=1)

    def test_a_label_is_known_only_after_it_could_have_been_checked(self):
        r = self.row()
        assert r.label_known_at("sue") == datetime(2020, 5, 1, tzinfo=NY).astimezone(UTC)  # end of the 10-Q's day
        assert r.label_known_at("return") == datetime(2020, 5, 5, 16, tzinfo=NY).astimezone(UTC)  # window's last close
        with pytest.raises(ValueError):
            self.row(end_day=None).label_known_at("return")
        with pytest.raises(ValueError):
            r.usable("nonsense")

    def test_round_trip_through_a_dict(self):
        r = self.row(flags=("intraday", "eps_derived"))
        assert Row.from_dict(json.loads(json.dumps(r.to_dict()))) == r

    def test_save_and_load_keep_rows_manifest_and_exclusions(self, tmp_path):
        from equity_agents.dataset import Dataset

        ds = Dataset(
            [self.row()], [{"ticker": "SPOT", "reason": "foreign"}], {"MSFT": {"rows": 1}}, ["X: boom"], {"since": "x"}
        )
        jpath, cpath = save_dataset(ds, tmp_path / "d")
        back = load_dataset(tmp_path / "d")
        assert back.rows == ds.rows and back.excluded == ds.excluded and back.problems == ds.problems
        assert back.manifest == ds.manifest and jpath.name == DATASET_FILE
        assert "MSFT" in cpath.read_text(encoding="utf-8").splitlines()[1]

    def test_loading_a_missing_dataset_says_how_to_build_it(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="dataset build"):
            load_dataset(tmp_path)


class FakeDatasetEdgar:
    """Just the three calls ``build_dataset`` makes."""

    def __init__(self, tickers, filings, facts, fail=()):
        self._tickers, self._filings, self._facts, self._fail = tickers, filings, facts, set(fail)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def ticker_map(self):
        return self._tickers

    def all_filings(self, cik, forms, *, since=None):
        if cik in self._fail:
            raise RuntimeError("SEC is down")
        return self._filings[cik], [{"cik": cik}]

    def company_facts(self, cik):
        pts = eps_points()
        return {
            "facts": {
                "us-gaap": {
                    "EarningsPerShareDiluted": {
                        "units": {
                            "USD/shares": [
                                {
                                    "start": (p.period_end - timedelta(days=89)).isoformat(),
                                    "end": p.period_end.isoformat(),
                                    "val": p.eps,
                                    "filed": p.filed.isoformat(),
                                    "accn": p.accession,
                                }
                                for p in pts
                            ]
                        }
                    }
                }
            }
        }


def fetcher(ticker, start, end):
    flat = ticker.startswith("XL") or ticker == "SMH"
    return weekday_bars(start, min(end, date(2021, 3, 31)), 0.0 if flat else 0.01, flat=flat), []


NOW = datetime(2021, 6, 1, tzinfo=UTC)


class TestBuildDataset:
    def edgar(self, **kw):
        pts = eps_points()
        rels = [release(f"R-{i:02d}", day_ny(p.period_end + timedelta(days=28))) for i, p in enumerate(pts)]
        return FakeDatasetEdgar({"MSFT": 10, "PRGS": 11, "SPOT": 12}, {10: rels, 11: rels, 12: rels}, None, **kw)

    def test_builds_rows_and_stores_every_raw_pull_with_its_hash(self, tmp_path):
        store = RawStore(tmp_path / "raw")
        ds = build_dataset(self.edgar(), store, ["MSFT"], since=date(2019, 1, 1), fetcher=fetcher, now=NOW)
        assert ds.rows and not ds.problems and not ds.excluded
        src = ds.manifest["sources"]["MSFT"]
        assert src["submissions"]["sha256"] and src["company_facts"]["sha256"]
        assert store.get("edgar_companyfacts", "MSFT") is not None and store.get("prices", "XLK") is not None
        assert ds.manifest["rules"]["sue_up_threshold"] == 0.5
        assert ds.rows == sorted(ds.rows, key=lambda r: (r.release_published_at, r.ticker))

    def test_names_that_cannot_be_built_are_listed_with_a_reason(self, tmp_path):
        ds = build_dataset(
            self.edgar(), RawStore(tmp_path), ["MSFT", "SPOT", "ANT", "ZZZZ", "COST"], since=date(2019, 1, 1),
            fetcher=fetcher, now=NOW,
        )  # fmt: skip
        why = {e["ticker"]: e["reason"] for e in ds.excluded}
        assert "foreign filer" in why["SPOT"] and "display_only" in why["ANT"]
        assert "phase_2" in why["COST"] and "not in the v1 universe" in why["ZZZZ"]
        assert {r.ticker for r in ds.rows} == {"MSFT"}

    def test_one_names_outage_does_not_take_the_others_down(self, tmp_path):
        store, since = RawStore(tmp_path), date(2019, 1, 1)
        ds = build_dataset(self.edgar(fail=[10]), store, ["MSFT", "PRGS"], since=since, fetcher=fetcher, now=NOW)
        assert {r.ticker for r in ds.rows} == {"PRGS"}
        assert len(ds.problems) == 1 and ds.problems[0].startswith("MSFT: RuntimeError: SEC is down")

    def test_a_ticker_the_sec_does_not_list_is_excluded(self, tmp_path):
        edgar = FakeDatasetEdgar({}, {}, None)
        ds = build_dataset(edgar, RawStore(tmp_path), ["MSFT"], since=date(2019, 1, 1), fetcher=fetcher, now=NOW)
        assert ds.excluded == [{"ticker": "MSFT", "reason": "not in the SEC ticker list"}] and not ds.rows

    def test_an_empty_price_pull_is_a_reported_problem_not_a_column_of_nothing(self, tmp_path):
        empty = lambda *a: ([], [])  # noqa: E731
        store = RawStore(tmp_path)
        ds = build_dataset(self.edgar(), store, ["MSFT"], since=date(2019, 1, 1), fetcher=empty, now=NOW)
        assert not ds.rows and "no price bars" in ds.problems[0]
