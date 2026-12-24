"""The earnings-event dataset: one row per company-quarter, with both targets and everything needed to audit them
(SPEC.md sections 3, 6 and 7).

Code only, no model call. A row joins four things that each come from a different source:

* the earnings release: an 8-K carrying Item 2.02, and its SEC acceptance time (the point-in-time stamp);
* the quarter it reports on, matched by dates (see ``assign_releases``);
* the primary target: SUE from first-filed GAAP diluted EPS, split-adjusted (``eps.py``);
* the secondary target: the 5-trading-day excess return after the release (``prices.py``).

Every raw pull (submissions, company facts, prices) is written to the immutable store with its retrieval time, so a row
can be traced back to the bytes it came from. Nothing here is a feature: these are labels and the facts about when
they were known. Features come later and are checked against ``Row.prediction_time`` by ``splits.features_for``.

Two flags are set by code, never by hand, and are fixed here before any result is looked at:

* ``sue_usable``: SUE exists and the quarter had exactly one earnings release.
* ``return_usable``: the excess return exists and the quarter had exactly one earnings release.

A quarter with two Item 2.02 releases (a preliminary announcement and a full report, or a second 8-K that merely
furnishes the same results) is kept in the file but excluded from both, because the surprise was partly public before
the release we would measure. This is the rule SPEC section 3 states for Progress's December 2026 pre-announcement.
"""

from __future__ import annotations

import csv
import gzip
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from equity_agents import eps as eps_mod
from equity_agents.edgar import DOMESTIC_FORMS, Filing
from equity_agents.prices import (
    CLOSE,
    HORIZON,
    NY,
    EventReturn,
    Fetcher,
    PricePull,
    event_return,
    excess_event_return,
    fetch_pull,
    register_etfs,
    release_timing,
    save_pull,
    sector_etf,
    yahoo_fetch,
)
from equity_agents.selection import earnings_filings
from equity_agents.store import RawStore
from equity_agents.universe import EVALUATED, Name, lookup

# Matching a release to the quarter it reports on: the latest quarter-end at least MIN_GAP days before the release,
# and no more than MAX_GAP days before it. Fixed here, not tuned.
MIN_GAP_DAYS = 7
MAX_GAP_DAYS = 110

QUARTER_DAYS = 91  # nominal length, used only to project the quarter-end after the latest EPS point

PRICE_LEAD_DAYS = 45  # bars start this long before ``since`` so the first baseline day exists
PENDING_DAYS = 14  # a release this close to the last bar has a window that has not closed yet

SUE, RETURN = "sue", "return"
TARGETS = (SUE, RETURN)


@dataclass(frozen=True)
class Row:
    ticker: str
    period_end: date
    release_accession: str
    release_published_at: datetime  # when the release was public; today the SEC acceptance time (UTC)
    release_time_source: str  # "sec_acceptance"; a home-market parser would add another value
    release_timing: str  # bmo, amc or intraday
    n_releases: int  # Item 2.02 8-Ks matched to this quarter
    etf: str
    eps_accession: str
    eps_filed: date  # first time the EPS was public in a periodic filing: the SUE label's own timestamp
    eps_derived: bool  # Q4 computed as the fiscal year minus Q1 to Q3
    sue_value: float | None
    sue_label: str | None
    sue_n_window: int | None
    baseline_day: date | None
    end_day: date | None
    raw_return: float | None
    excess_return: float | None
    flags: tuple[str, ...] = ()
    sue_usable: bool = False
    return_usable: bool = False

    @property
    def prediction_time(self) -> datetime:
        """Features must be public by this time. One second before the release, so a feature stamped at the release
        itself is not counted as known beforehand."""
        return self.release_published_at - timedelta(seconds=1)

    def usable(self, target: str) -> bool:
        if target not in TARGETS:
            raise ValueError(f"unknown target {target!r}")
        return self.sue_usable if target == SUE else self.return_usable

    def label_known_at(self, target: str) -> datetime:
        """When the label could first have been checked. Training on a row before this time would leak the future."""
        if target == SUE:
            return datetime.combine(self.eps_filed + timedelta(days=1), time(0), tzinfo=NY).astimezone(UTC)
        if self.end_day is None:
            raise ValueError("a row with no return has no label time")
        return datetime.combine(self.end_day, CLOSE, tzinfo=NY).astimezone(UTC)

    def label(self, target: str) -> str | float | None:
        return self.sue_label if target == SUE else self.excess_return

    def to_dict(self) -> dict:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, (date, datetime)):
                d[k] = v.isoformat()
        d["flags"] = list(self.flags)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Row:
        def day(k: str) -> date | None:
            return date.fromisoformat(d[k]) if d.get(k) else None

        return cls(
            ticker=d["ticker"],
            period_end=date.fromisoformat(d["period_end"]),
            release_accession=d["release_accession"],
            release_published_at=datetime.fromisoformat(d["release_published_at"]),
            release_time_source=d["release_time_source"],
            release_timing=d["release_timing"],
            n_releases=d["n_releases"],
            etf=d["etf"],
            eps_accession=d["eps_accession"],
            eps_filed=date.fromisoformat(d["eps_filed"]),
            eps_derived=d["eps_derived"],
            sue_value=d["sue_value"],
            sue_label=d["sue_label"],
            sue_n_window=d["sue_n_window"],
            baseline_day=day("baseline_day"),
            end_day=day("end_day"),
            raw_return=d["raw_return"],
            excess_return=d["excess_return"],
            flags=tuple(d["flags"]),
            sue_usable=d["sue_usable"],
            return_usable=d["return_usable"],
        )


@dataclass
class Dataset:
    rows: list[Row]
    excluded: list[dict]  # {"ticker", "reason"}: names asked for that produced no rows, and why
    diagnostics: dict[str, dict]  # per ticker: counts that explain where rows were lost
    problems: list[str]  # a name whose fetch failed; the others still build
    manifest: dict = field(default_factory=dict)


# --- matching releases to quarters --------------------------------------------------------------------------


def release_day(f: Filing) -> date:
    return f.accepted_at.astimezone(NY).date()


def assign_releases(
    releases: Sequence[Filing], points: Sequence[eps_mod.EpsPoint]
) -> tuple[dict[date, list[Filing]], list[Filing]]:
    """Give each release to the latest quarter that ended at least ``MIN_GAP_DAYS`` before it.

    Returns ``{period_end: [releases, earliest first]}`` and the releases that matched no quarter: more than
    ``MAX_GAP_DAYS`` after the nearest quarter-end, before any, or belonging to a quarter whose EPS is not filed yet.

    That last case needs a projected quarter-end one nominal quarter after the latest EPS point. Without it, a
    preliminary release for the unfiled quarter (Progress's 2026-12-17 8-K) would be attached to the previous
    quarter and wrongly mark it as having two releases.
    """
    ends = sorted(p.period_end for p in points)
    projected = ends[-1] + timedelta(days=QUARTER_DAYS) if ends else None
    by_quarter: dict[date, list[Filing]] = defaultdict(list)
    unmatched: list[Filing] = []
    for r in sorted(releases, key=lambda f: f.accepted_at):
        day = release_day(r)
        earlier = [e for e in [*ends, *([projected] if projected else [])] if e <= day - timedelta(days=MIN_GAP_DAYS)]
        if not earlier or earlier[-1] == projected or (day - earlier[-1]).days > MAX_GAP_DAYS:
            unmatched.append(r)
            continue
        by_quarter[earlier[-1]].append(r)
    return dict(by_quarter), unmatched


def share_count_splits(splits: Sequence[eps_mod.Split]) -> tuple[list[eps_mod.Split], list[eps_mod.Split]]:
    """Split the price source's "splits" into real share-count changes and the rest.

    Yahoo lists spin-off and similar price adjustments as splits (Comcast's Versant spin-off is 16/15, Verizon has
    several such ratios). They move the price series, not the share count, so applying them to EPS would invent a
    year-over-year change. A real split is a simple ratio (2-for-1, 3-for-2, 10-for-1, 1-for-10); anything that is not
    within 1e-6 of a fraction with denominator 10 or less is set aside and reported.
    """
    real, ignored = [], []
    for sp in splits:
        simple = Fraction(sp.ratio).limit_denominator(10)
        (real if abs(float(simple) - sp.ratio) < 1e-6 else ignored).append(sp)
    return real, ignored


# --- one company --------------------------------------------------------------------------------------------


def _return_fields(
    stock: PricePull, etf: PricePull | None, release: Filing, flags: list[str]
) -> tuple[EventReturn | None, EventReturn | None]:
    """(stock return, excess return), or None for each that cannot be computed, with the reason added to ``flags``."""
    try:
        raw = event_return(stock, release.accepted_at)
        if raw is None:
            last = stock.bars[-1].day if stock.bars else None
            day = release_day(release)
            if last is not None and day >= stock.bars[0].day and (last - day).days < PENDING_DAYS:
                flags.append("return_pending")
            else:
                flags.append("no_price_coverage")
            return None, None
        excess = excess_event_return(stock, etf, release.accepted_at) if etf is not None else None
    except ValueError as exc:
        flags.append(f"price_error: {exc}")
        return None, None
    if excess is None:
        flags.append("no_etf_coverage")
    return raw, excess


def build_rows(
    ticker: str,
    releases: Sequence[Filing],
    points: Sequence[eps_mod.EpsPoint],
    splits: Sequence[eps_mod.Split],
    stock: PricePull,
    etf: PricePull | None,
    *,
    since: date,
) -> tuple[list[Row], dict]:
    """Every row for one company, plus counts that say where candidates were lost."""
    by_quarter, unmatched = assign_releases(releases, points)
    point_by_end = {p.period_end: p for p in points}
    etf_name = sector_etf(ticker)
    rows: list[Row] = []
    for end in sorted(by_quarter):
        rels = by_quarter[end]
        first = rels[0]
        if release_day(first) < since:
            continue
        point = point_by_end[end]
        flags: list[str] = []
        timing, _ = release_timing(first.accepted_at)
        if timing == "intraday":
            flags.append("intraday")
        if point.derived:
            flags.append("eps_derived")
        if len(rels) > 1:
            flags.append("multiple_releases")

        s = eps_mod.sue(list(points), point, splits=splits)
        if s is None:
            flags.append("no_sue: fewer than 8 prior year-over-year changes, no year-ago quarter or no variability")
        raw, excess = _return_fields(stock, etf, first, flags)

        single = len(rels) == 1
        rows.append(
            Row(
                ticker=ticker,
                period_end=end,
                release_accession=first.accession,
                release_published_at=first.accepted_at,
                release_time_source="sec_acceptance",
                release_timing=timing,
                n_releases=len(rels),
                etf=etf_name,
                eps_accession=point.accession,
                eps_filed=point.filed,
                eps_derived=point.derived,
                sue_value=s.value if s else None,
                sue_label=s.label if s else None,
                sue_n_window=s.n_window if s else None,
                baseline_day=excess.baseline_day if excess else (raw.baseline_day if raw else None),
                end_day=excess.end_day if excess else (raw.end_day if raw else None),
                raw_return=raw.value if raw else None,
                excess_return=excess.value if excess else None,
                flags=tuple(flags),
                sue_usable=s is not None and single,
                return_usable=excess is not None and single,
            )
        )
    diag = {
        "eps_quarters": len(points),
        "releases_found": len(releases),
        "releases_unmatched_since": [release_day(r).isoformat() for r in unmatched if release_day(r) >= since],
        "quarters_with_eps_but_no_release_since": [
            p.period_end.isoformat() for p in points if p.period_end not in by_quarter and p.period_end >= since
        ],
        "rows": len(rows),
        "sue_usable": sum(r.sue_usable for r in rows),
        "return_usable": sum(r.return_usable for r in rows),
        "multiple_releases": sum(r.n_releases > 1 for r in rows),
        "intraday": sum(r.release_timing == "intraday" for r in rows),
        "eps_derived": sum(r.eps_derived for r in rows),
        "return_pending": sum("return_pending" in r.flags for r in rows),
    }
    return rows, diag


# --- the whole dataset --------------------------------------------------------------------------------------


def _gz(obj: Any) -> bytes:
    return gzip.compress(json.dumps(obj, separators=(",", ":")).encode("utf-8"), mtime=0)


def _stash(store: RawStore, kind: str, key: str, content: bytes, url: str, at: datetime) -> dict:
    rec = store.put(kind, key, content, url=url, published_at=at, retrieved_at=at)
    return {"retrieved_at": rec.retrieved_at.isoformat(), "sha256": rec.sha256}


def build_dataset(
    edgar: Any,
    store: RawStore,
    tickers: Sequence[str],
    *,
    since: date,
    fetcher: Fetcher = yahoo_fetch,
    now: datetime | None = None,
    etfs: Mapping[str, str] | None = None,
    keep_first: int | None = None,
    min_sue_rows: int = 0,
) -> Dataset:
    """Build rows for ``tickers``. A name that cannot be built is reported, and the others still are.

    ``etfs`` names outside the original universe (the larger-universe sample), as ticker to sector ETF; they are built
    as domestic filers. With ``keep_first`` the tickers are walked in the order given and the build stops once that many
    names have passed, a name passing if it built without error and has at least ``min_sue_rows`` SUE-usable rows. A
    name that does not pass is listed with its reason and contributes no rows.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)
    if etfs:
        register_etfs(dict(etfs))
    passed = 0
    ciks = edgar.ticker_map()
    price_start, price_end = since - timedelta(days=PRICE_LEAD_DAYS), now.date() + timedelta(days=1)
    pulls: dict[str, PricePull] = {}

    def pull(sym: str) -> PricePull:
        if sym not in pulls:
            p = fetch_pull(sym, price_start, price_end, fetcher=fetcher, now=now)
            if not p.bars:
                raise RuntimeError(f"no price bars returned for {sym}")
            save_pull(store, p)
            pulls[sym] = p
        return pulls[sym]

    rows: list[Row] = []
    excluded: list[dict] = []
    diagnostics: dict[str, dict] = {}
    problems: list[str] = []
    sources: dict[str, dict] = {}

    for raw_ticker in tickers:
        ticker = raw_ticker.strip().upper()
        try:
            sampled = bool(etfs) and ticker in etfs  # Costco is a phase-2 name in UNIVERSE but a normal sample name
            name = Name(ticker, ticker, "domestic") if sampled else lookup(ticker)
        except KeyError as exc:
            excluded.append({"ticker": ticker, "reason": str(exc)})
            continue
        if name.role != EVALUATED:
            excluded.append({"ticker": ticker, "reason": f"role is {name.role}, not evaluated in v1"})
            continue
        if name.family != "domestic":
            excluded.append(
                {
                    "ticker": ticker,
                    "reason": "foreign filer: 6-K has no Item 2.02 marker, so no automatic release selector yet "
                    "(SPEC section 3: secondary target only, once a quarterly history and release times are sourced)",
                }
            )
            continue
        cik = ciks.get(ticker)
        if cik is None:
            excluded.append({"ticker": ticker, "reason": "not in the SEC ticker list"})
            continue
        try:
            filings, pages = edgar.all_filings(cik, DOMESTIC_FORMS, since=(since - timedelta(days=120)).isoformat())
            facts = edgar.company_facts(cik)
            stock = pull(ticker)
            etf = pull(sector_etf(ticker))
            sources[ticker] = {
                "submissions": _stash(
                    store, "edgar_submissions", ticker, _gz(pages), f"edgar:submissions:{cik}", now
                ),
                "company_facts": _stash(store, "edgar_companyfacts", ticker, _gz(facts), f"edgar:facts:{cik}", now),
                "prices": {"retrieved_at": stock.retrieved_at.isoformat(), "bars": len(stock.bars)},
                "etf": {"ticker": etf.ticker, "retrieved_at": etf.retrieved_at.isoformat(), "bars": len(etf.bars)},
            }
            real, ignored = share_count_splits(stock.splits)
            points = eps_mod.quarterly_eps(facts, splits=real)
            rs, diag = build_rows(ticker, earnings_filings(filings), points, real, stock, etf, since=since)
        except Exception as exc:  # one name's outage must not take the others down; it is reported
            problems.append(f"{ticker}: {type(exc).__name__}: {exc}")
            continue
        usable = sum(1 for r in rs if r.sue_usable)
        if keep_first is not None and usable < min_sue_rows:
            why = f"only {usable} SUE-usable rows; the sample needs {min_sue_rows}"
            excluded.append({"ticker": ticker, "reason": why})
            continue
        diag["splits_applied"] = [[s.effective.isoformat(), s.ratio] for s in real]
        diag["adjustments_ignored_as_not_splits"] = [[s.effective.isoformat(), round(s.ratio, 4)] for s in ignored]
        rows.extend(rs)
        diagnostics[ticker] = diag
        passed += 1
        if keep_first is not None and passed >= keep_first:
            break

    rows.sort(key=lambda r: (r.release_published_at, r.ticker))
    manifest = {
        "built_at": now.isoformat(),
        "since": since.isoformat(),
        "tickers_requested": [t.strip().upper() for t in tickers],
        "sample": {"keep_first": keep_first, "min_sue_rows": min_sue_rows, "passed": passed} if keep_first else None,
        "rules": {
            "sue_up_threshold": eps_mod.UP_THRESHOLD,
            "sue_down_threshold": eps_mod.DOWN_THRESHOLD,
            "sue_window": eps_mod.WINDOW,
            "return_horizon_trading_days": HORIZON,
            "release_match_min_gap_days": MIN_GAP_DAYS,
            "release_match_max_gap_days": MAX_GAP_DAYS,
            "usable": "one earnings release in the quarter, and the label exists",
            "release_time": "SEC acceptance time; home-market release times are not parsed",
        },
        "sources": sources,
    }
    return Dataset(rows, excluded, diagnostics, problems, manifest)


# --- files --------------------------------------------------------------------------------------------------

DATASET_FILE = "earnings_events.json"


def save_dataset(ds: Dataset, directory: Path | str) -> tuple[Path, Path]:
    """Write the JSON (rows, manifest, exclusions, diagnostics) and a CSV of the rows for reading by eye."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    jpath = d / DATASET_FILE
    jpath.write_text(
        json.dumps(
            {
                "manifest": ds.manifest,
                "excluded": ds.excluded,
                "diagnostics": ds.diagnostics,
                "problems": ds.problems,
                "rows": [r.to_dict() for r in ds.rows],
            },
            indent=1,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cpath = d / "earnings_events.csv"
    with cpath.open("w", newline="", encoding="utf-8") as fh:
        if ds.rows:
            cols = list(ds.rows[0].to_dict())
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            for r in ds.rows:
                row = r.to_dict()
                row["flags"] = "; ".join(row["flags"])
                w.writerow(row)
    return jpath, cpath


def load_dataset(path: Path | str) -> Dataset:
    p = Path(path)
    if p.is_dir():
        p = p / DATASET_FILE
    if not p.is_file():
        raise FileNotFoundError(f"{p} does not exist; run `python -m equity_agents dataset build` first")
    d = json.loads(p.read_text(encoding="utf-8"))
    return Dataset(
        rows=[Row.from_dict(r) for r in d["rows"]],
        excluded=d["excluded"],
        diagnostics=d["diagnostics"],
        problems=d["problems"],
        manifest=d["manifest"],
    )
