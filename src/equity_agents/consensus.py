"""Street surprise: analyst consensus from Yahoo, matched to the dataset (pre-registered in docs/eval_log.md,
2026-12-26, "street surprise").

This module is step 2 of that entry's order of work: fetch the table once and freeze it, match it to the dataset rows,
build the signals through the point-in-time guard, and run the leakage canary. It fits no real model and reads no
return. The validity check and the beat test come in later steps, each committed before it runs.

Rules fixed in the pre-registration, and where they live here:

* A Yahoo row matches a dataset row if its New York calendar date is within ``MATCH_DAYS`` of the release date; the
  nearest wins; a tie or no row excludes the dataset row (``match_rows``).
* A row where the larger of |estimate| and |reported| is under ``FLOOR`` is excluded: restated tiny values make a
  one-cent gap meaningless (``YRow.usable``).
* beat = reported minus estimate is at least one cent (``YRow.beat``).
* A past quarter becomes a signal input only from the end of the New York day after its Yahoo date (``YRow.known_at``),
  a deliberately late stamp, so the quarter's own row is never one of its own signals.

Three further rules are code detail the entry left open. They were decided and recorded before any result existed:
a dataset row flagged ``multiple_releases`` is excluded (its release time is the guard's reference and is ambiguous);
``est_growth`` is (estimate minus year-ago reported) over max(|year-ago reported|, 0.10), which equals "estimate over
year-ago, minus one" for positive year-ago figures; the year-ago quarter is the Yahoo row nearest 364 days earlier,
within 21 days. Probabilities are clipped to [0.001, 0.999] for scoring, for the model and every baseline alike,
as numerical safety only.

The Yahoo file is unofficial, personal-use data: it is stored under ``data/`` (ignored by git), never committed, and its
SHA-256 is what the log records.
"""

from __future__ import annotations

import json
import statistics
import time as clock
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from equity_agents.backtest import MIN_NAMES_FOR_IC, cluster_mean_ci, spearman
from equity_agents.dataset import Row
from equity_agents.features import Feature
from equity_agents.freeze import CANARY_MIN_ACCURACY, sha256_file
from equity_agents.model import LogisticModel
from equity_agents.prices import NY
from equity_agents.splits import MIN_TRAIN_ROWS, features_for, quarter_of, quarter_start

CONSENSUS_DIR = "consensus"
DATA_FILE = "yahoo_earnings.json"
MANIFEST_FILE = "yahoo_manifest.json"
SOURCE = "yahoo-finance:get_earnings_dates(limit=100)"
# The pull the experiment is run on (frozen 2026-12-27, docs/eval_log.md). A different file is refused.
FROZEN_YAHOO_SHA256 = "1c4cd5f34d4173750a591cbee6003bfbe13e3c0fe50e8c0bf31295e8ca43dc31"
LIMIT = 100
RETRIES = 3

MATCH_DAYS = 4
FLOOR = 0.10
BEAT_CENTS = 1
MIN_HISTORY = 4  # quarters of known street history a row needs before it is scored
BEAT_WINDOW = 8
SURPRISE_WINDOW = 4
SURPRISE_CLIP = 50.0
GROWTH_CLIP = 1.0
YEAR_AGO_DAYS, YEAR_AGO_TOLERANCE = 364, 21
PROB_CLIP = 0.001

PRIMARY_SIGNALS = ("beat_rate_8", "last_surprise_pct", "mean_surprise_4")
SECONDARY_SIGNALS = (*PRIMARY_SIGNALS, "est_growth")

Fetcher = Callable[[str], list[dict]]


class ConsensusError(RuntimeError):
    pass


# --- one Yahoo row ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class YRow:
    ticker: str
    at: datetime  # UTC
    estimate: float | None
    reported: float | None
    surprise_pct: float | None

    @property
    def day(self) -> date:
        return self.at.astimezone(NY).date()

    @property
    def known_at(self) -> datetime:
        """End of the New York day after the Yahoo date: late on purpose, as Yahoo's times are often nominal."""
        return datetime.combine(self.day + timedelta(days=2), time(0), tzinfo=NY).astimezone(UTC)

    @property
    def usable(self) -> bool:
        if self.estimate is None or self.reported is None:
            return False
        return max(abs(self.estimate), abs(self.reported)) >= FLOOR

    @property
    def beat(self) -> bool:
        if self.estimate is None or self.reported is None:
            raise ConsensusError("a row without an estimate or a reported figure has no beat flag")
        return round((self.reported - self.estimate) * 100) >= BEAT_CENTS

    @property
    def has_history_value(self) -> bool:
        return self.usable and self.surprise_pct is not None


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v  # NaN is "missing"


def yahoo_earnings(ticker: str, include_future: bool = False) -> list[dict]:
    """The real fetcher: yfinance's earnings table as plain dicts. Rows with no reported figure (future dates) are
    dropped, as pre-registered for the backtest; the forward log keeps them (``include_future``) because the next
    release's date and estimate are what it records."""
    import warnings

    import yfinance as yf

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = yf.Ticker(ticker).get_earnings_dates(limit=LIMIT)
    out: list[dict] = []
    if df is None or df.empty:
        return out
    for idx, r in df.iterrows():
        reported = _num(r.get("Reported EPS"))
        if reported is None and not include_future:
            continue
        out.append(
            {
                "at": idx.to_pydatetime().astimezone(UTC).isoformat(),
                "estimate": _num(r.get("EPS Estimate")),
                "reported": reported,
                "surprise_pct": _num(r.get("Surprise(%)")),
            }
        )
    return out


# --- fetch once, freeze -----------------------------------------------------------------------------------------


def fetch_and_save(
    directory: Path | str,
    tickers: Sequence[str],
    fetch: Fetcher = yahoo_earnings,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = clock.sleep,
) -> dict:
    """One pull of every name. Refuses to run if the file already exists: the pull is frozen by the pre-registration.

    A name that errors is retried ``RETRIES`` times inside this run; one that still fails is recorded in the manifest
    and excluded later with that reason. It is never refetched afterwards.
    """
    d = Path(directory)
    path = d / DATA_FILE
    if path.exists():
        raise ConsensusError(f"{path} already exists; the consensus pull is fetched once and not refreshed")
    rows: dict[str, list[dict]] = {}
    failed: dict[str, str] = {}
    for t in sorted({t.upper() for t in tickers}):
        for attempt in range(1, RETRIES + 1):
            try:
                rows[t] = fetch(t)
                break
            except Exception as exc:  # noqa: BLE001 - any vendor failure is a recorded fact, not a crash
                if attempt == RETRIES:
                    failed[t] = f"{type(exc).__name__}"
                else:
                    sleep(2.0 * attempt)
    d.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    manifest = {
        "source": SOURCE,
        "retrieved_at": (now or datetime.now(UTC)).isoformat(),
        "sha256": sha256_file(path),
        "names_requested": len({t.upper() for t in tickers}),
        "names_with_rows": sum(1 for v in rows.values() if v),
        "names_empty": sorted(t for t, v in rows.items() if not v),
        "names_failed": failed,
        "rows": sum(len(v) for v in rows.values()),
    }
    (d / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def load_yahoo(directory: Path | str) -> tuple[dict[str, list[YRow]], dict]:
    d = Path(directory)
    path, mpath = d / DATA_FILE, d / MANIFEST_FILE
    if not path.is_file() or not mpath.is_file():
        raise ConsensusError(f"{path} is missing; run `consensus fetch` first")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    if sha256_file(path) != manifest["sha256"]:
        raise ConsensusError(f"{path} does not match the hash recorded when it was fetched; refusing to use it")
    raw = json.loads(path.read_text(encoding="utf-8"))
    out = {
        t: sorted(
            (
                YRow(t, datetime.fromisoformat(r["at"]), r["estimate"], r["reported"], r["surprise_pct"])
                for r in rs
            ),
            key=lambda y: y.at,
        )
        for t, rs in raw.items()
    }
    return out, manifest


# --- matching ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StreetRow:
    row: Row
    y: YRow
    beat: bool


def _release_day(row: Row) -> date:
    return row.release_published_at.astimezone(NY).date()


def match_rows(rows: Sequence[Row], yahoo: Mapping[str, Sequence[YRow]]) -> tuple[list[StreetRow], dict[str, int]]:
    """Each dataset row to its Yahoo row, or a counted reason it has none."""
    why: Counter[str] = Counter()
    found: list[tuple[Row, YRow]] = []
    for r in rows:
        if "multiple_releases" in r.flags:
            why["several earnings releases in the quarter"] += 1
            continue
        hist = yahoo.get(r.ticker)
        if not hist:
            why["no Yahoo rows for the name"] += 1
            continue
        rd = _release_day(r)
        dist = sorted((abs((y.day - rd).days), i) for i, y in enumerate(hist))
        if not dist or dist[0][0] > MATCH_DAYS:
            why[f"no Yahoo row within {MATCH_DAYS} days"] += 1
            continue
        if len(dist) > 1 and dist[1][0] == dist[0][0]:
            why["two Yahoo rows equally near"] += 1
            continue
        y = hist[dist[0][1]]
        if y.estimate is None or y.reported is None:
            why["Yahoo row has no estimate or no reported figure"] += 1
            continue
        if not y.usable:
            why[f"both figures under ${FLOOR:.2f}"] += 1
            continue
        found.append((r, y))
    used = Counter((y.ticker, y.at) for _, y in found)
    out: list[StreetRow] = []
    for r, y in found:
        if used[(y.ticker, y.at)] > 1:
            why["one Yahoo row claimed by two dataset rows"] += 1
        else:
            out.append(StreetRow(r, y, y.beat))
    return out, dict(why)


# --- signals ----------------------------------------------------------------------------------------------------


def _clip(x: float, bound: float) -> float:
    return max(-bound, min(bound, x))


def known_history(hist: Sequence[YRow], as_of: datetime) -> list[YRow]:
    return [y for y in sorted(hist, key=lambda y: y.at) if y.has_history_value and y.known_at <= as_of]


def history_signals(
    ticker: str,
    hist: Sequence[YRow],
    as_of: datetime,
    *,
    retrieved_at: datetime,
    reconstructed: bool = True,
    data_version: str | None = None,
) -> list[Feature]:
    """The three primary signals for ``ticker`` as of ``as_of``, from earlier quarters only. Empty if fewer than
    ``MIN_HISTORY`` quarters are known. Shared by the backtest and the forward log."""
    known = known_history(hist, as_of)
    if len(known) < MIN_HISTORY:
        return []
    last = known[-1]
    src = f"yahoo:{ticker}:{last.day.isoformat()}"
    values = {
        "beat_rate_8": sum(y.beat for y in known[-BEAT_WINDOW:]) / len(known[-BEAT_WINDOW:]),
        "last_surprise_pct": _clip(last.surprise_pct, SURPRISE_CLIP),
        "mean_surprise_4": statistics.fmean(_clip(y.surprise_pct, SURPRISE_CLIP) for y in known[-SURPRISE_WINDOW:]),
    }
    return [
        Feature(
            ticker=ticker,
            name=name,
            value=value,
            source_id=src,
            available_at=last.known_at,
            retrieved_at=retrieved_at,
            llm_derived=False,
            reconstructed=reconstructed,
            data_version=data_version,
        )
        for name, value in values.items()
    ]


def street_signals(
    sr: StreetRow,
    hist: Sequence[YRow],
    *,
    retrieved_at: datetime,
    with_estimate: bool = False,
) -> list[Feature]:
    """The pre-registered signals for one row, as of its prediction time. Missing ones are absent, never imputed."""
    row = sr.row
    out = history_signals(row.ticker, hist, row.prediction_time, retrieved_at=retrieved_at)
    if out and with_estimate:
        target = sr.y.day - timedelta(days=YEAR_AGO_DAYS)
        near = sorted(
            (abs((y.day - target).days), y.at, y)
            for y in hist
            if y.usable and y.at < sr.y.at and abs((y.day - target).days) <= YEAR_AGO_TOLERANCE
        )
        if near:
            ago = near[0][2]
            growth = (sr.y.estimate - ago.reported) / max(abs(ago.reported), FLOOR)
            # The estimate was public before the release, but nothing here can prove the pulled value is the one
            # published then. Stamped at the prediction time, so the guard passes it; this is an assertion, flagged.
            out.append(
                Feature(
                    ticker=row.ticker,
                    name="est_growth",
                    value=_clip(growth, GROWTH_CLIP),
                    source_id=f"yahoo:{row.ticker}:estimate",
                    available_at=row.prediction_time,
                    retrieved_at=retrieved_at,
                    llm_derived=False,
                    reconstructed=True,
                )
            )
    return out


def signal_table(
    srows: Sequence[StreetRow],
    yahoo: Mapping[str, Sequence[YRow]],
    retrieved_at: datetime,
    names: Sequence[str],
) -> tuple[dict[str, dict[str, float]], dict]:
    """Signal values per release accession for rows that have every signal in ``names``, through the guard."""
    table: dict[str, dict[str, float]] = {}
    missing: Counter[str] = Counter()
    rejects = 0
    with_estimate = "est_growth" in names
    for sr in srows:
        feats = street_signals(sr, yahoo[sr.row.ticker], retrieved_at=retrieved_at, with_estimate=with_estimate)
        kept, rejected = features_for(sr.row, feats)
        rejects += len(rejected)
        vals = {f.name: float(f.value) for f in kept if f.name in names}
        if all(n in vals for n in names):
            table[sr.row.release_accession] = vals
        else:
            missing.update(n for n in names if n not in vals)
    report = {"rows": len(srows), "complete": len(table), "missing_by_signal": dict(missing), "guard_rejects": rejects}
    return table, report


# --- folds ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StreetFold:
    test_quarter: str
    train: tuple[StreetRow, ...]
    test: tuple[StreetRow, ...]


def street_folds(srows: Sequence[StreetRow], *, min_train: int = MIN_TRAIN_ROWS) -> list[StreetFold]:
    """Walk-forward by release quarter. A training row needs its release before the quarter start and its label (the
    reported figure, public from ``known_at``) known by then."""
    ordered = sorted(srows, key=lambda s: s.row.release_published_at)
    folds: list[StreetFold] = []
    for q in sorted({quarter_of(s.row.release_published_at) for s in ordered}):
        start = quarter_start(q)
        train = tuple(s for s in ordered if s.row.release_published_at < start and s.y.known_at <= start)
        if len(train) < min_train:
            continue
        test = tuple(s for s in ordered if quarter_of(s.row.release_published_at) == q)
        folds.append(StreetFold(q, train, test))
    return folds


# --- the leakage canary -----------------------------------------------------------------------------------------


def _planted(sr: StreetRow) -> Feature:
    at = sr.row.release_published_at + timedelta(seconds=1)
    return Feature(
        ticker=sr.row.ticker,
        name="canary_beat",
        value=1.0 if sr.beat else 0.0,
        source_id="canary",
        available_at=at,
        retrieved_at=at,
        llm_derived=False,
        reconstructed=True,
    )


def canary_guard(srows: Sequence[StreetRow]) -> dict:
    kept = sum(1 for s in srows if features_for(s.row, [_planted(s)])[0])
    return {"rows": len(srows), "accepted_by_guard": kept}


def canary_teeth(srows: Sequence[StreetRow], *, min_train: int = MIN_TRAIN_ROWS) -> dict:
    """Walk-forward accuracy of a logistic model fed only the planted signal, guard bypassed."""
    hits = n = 0
    for fold in street_folds(srows, min_train=min_train):
        x = [{"canary_beat": 1.0 if s.beat else 0.0} for s in fold.train]
        model = LogisticModel.fit(x, [s.beat for s in fold.train], ("canary_beat",))
        preds = model.predict([{"canary_beat": 1.0 if s.beat else 0.0} for s in fold.test])
        hits += sum(p == s.beat for p, s in zip(preds, fold.test, strict=True))
        n += len(fold.test)
    return {"scored": n, "accuracy": (hits / n if n else None)}


def canary_passed(guard: dict, teeth: dict) -> bool:
    return (
        guard["accepted_by_guard"] == 0 and teeth["accuracy"] is not None and teeth["accuracy"] >= CANARY_MIN_ACCURACY
    )


# --- the audit printed at the freeze ----------------------------------------------------------------------------


def audit(rows: Sequence[Row], yahoo: Mapping[str, Sequence[YRow]], retrieved_at: datetime) -> dict:
    srows, why = match_rows(rows, yahoo)
    table, sig = signal_table(srows, yahoo, retrieved_at, PRIMARY_SIGNALS)
    _, sig_b = signal_table(srows, yahoo, retrieved_at, SECONDARY_SIGNALS)
    disagree = sum(1 for s in srows if s.y.surprise_pct is not None and s.beat != (s.y.surprise_pct > 0))
    by_q: Counter[str] = Counter(quarter_of(s.row.release_published_at) for s in srows)
    scored = [s for s in srows if s.row.release_accession in table]
    guard, teeth = canary_guard(srows), canary_teeth(srows)
    return {
        "dataset_rows": len(rows),
        "names": len({r.ticker for r in rows}),
        "matched": len(srows),
        "excluded_by_reason": why,
        "beats": sum(s.beat for s in srows),
        "beat_flag_disagrees_with_yahoo_surprise_sign": disagree,
        "quarters_matched": len(by_q),
        "primary_signals": sig,
        "secondary_signals": sig_b,
        "scorable_rows": len(scored),
        "scorable_beats": sum(s.beat for s in scored),
        "folds": len(street_folds(srows)),
        "canary_guard": guard,
        "canary_teeth": teeth,
        "canary_passed": canary_passed(guard, teeth),
    }


def format_audit(label: str, a: dict) -> list[str]:
    g, t = a["canary_guard"], a["canary_teeth"]
    acc = "n/a" if t["accuracy"] is None else f"{t['accuracy']:.1%}"
    sp = a["scorable_rows"]
    lines = [
        f"== {label}: {a['dataset_rows']} dataset rows from {a['names']} names ==",
        f"matched to a usable Yahoo row: {a['matched']} ({a['matched'] / max(a['dataset_rows'], 1):.1%}); "
        f"beats {a['beats']} ({a['beats'] / max(a['matched'], 1):.1%}); quarters {a['quarters_matched']}",
        "excluded: "
        + (", ".join(f"{k} {v}" for k, v in sorted(a["excluded_by_reason"].items(), key=lambda kv: -kv[1])) or "none"),
        "beat flag disagrees with the sign of Yahoo's own Surprise(%): "
        f"{a['beat_flag_disagrees_with_yahoo_surprise_sign']}",
        f"primary signals complete for {a['primary_signals']['complete']} rows "
        f"(missing: {a['primary_signals']['missing_by_signal'] or 'none'}); guard rejects "
        f"{a['primary_signals']['guard_rejects']} (must be 0)",
        f"secondary set (adds est_growth) complete for {a['secondary_signals']['complete']} rows "
        f"(missing: {a['secondary_signals']['missing_by_signal'] or 'none'})",
        f"scorable rows {sp}, beat rate {a['scorable_beats'] / max(sp, 1):.1%}; walk-forward folds {a['folds']}",
        f"canary, guard: accepted {g['accepted_by_guard']} of {g['rows']} planted leaks (must be 0)",
        f"canary, teeth: a model fed the planted leak scored {acc} over {t['scored']} rows "
        f"(must be at least {CANARY_MIN_ACCURACY:.0%})",
        "canary: " + ("PASSED" if a["canary_passed"] else "FAILED: stop and fix before any model runs"),
    ]
    return lines


def by_name(srows: Sequence[StreetRow]) -> dict[str, list[StreetRow]]:
    out: dict[str, list[StreetRow]] = defaultdict(list)
    for s in srows:
        out[s.row.ticker].append(s)
    return dict(out)


# --- step 4: the validity check ---------------------------------------------------------------------------------


def require_frozen(manifest: Mapping[str, str]) -> None:
    if manifest["sha256"] != FROZEN_YAHOO_SHA256:
        raise ConsensusError(
            f"the consensus file (sha256 {manifest['sha256'][:16]}...) is not the frozen pull; refusing to run"
        )


def _quarter_rhos(pairs: Sequence[tuple[str, float, float]]) -> dict[str, float]:
    per_q: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for q, a, b in pairs:
        per_q[q].append((a, b))
    out = {}
    for q, v in per_q.items():
        if len(v) >= MIN_NAMES_FOR_IC:
            rho = spearman([a for a, _ in v], [b for _, b in v])
            if rho is not None:
                out[q] = rho
    return out


def validity(srows: Sequence[StreetRow]) -> dict:
    """Per calendar quarter, the rank correlation across names between the street surprise and the 5-day excess
    return, averaged over quarters with the quarter-clustered interval. It uses the outcome: a data check, not a
    forecast. Passes if the whole 95% interval is above zero. GAAP SUE on the same rows is shown, and gates nothing."""
    base = [
        s for s in srows if s.row.return_usable and s.row.excess_return is not None and s.y.surprise_pct is not None
    ]
    street = [(quarter_of(s.row.release_published_at), s.y.surprise_pct, s.row.excess_return) for s in base]
    sue_rows = [s for s in base if s.row.sue_usable and s.row.sue_value is not None]
    gaap = [(quarter_of(s.row.release_published_at), s.row.sue_value, s.row.excess_return) for s in sue_rows]
    same = [(quarter_of(s.row.release_published_at), s.y.surprise_pct, s.row.excess_return) for s in sue_rows]
    out = {"rows": len(base), "rows_with_gaap_sue": len(sue_rows)}
    for key, pairs in (("street_surprise", street), ("street_surprise_on_the_gaap_rows", same), ("gaap_sue", gaap)):
        rhos = _quarter_rhos(pairs)
        out[key] = {**cluster_mean_ci({q: [v] for q, v in rhos.items()}), "quarters_with_a_cross_section": len(rhos)}
    ci = out["street_surprise"]["ci95"]
    out["passed"] = bool(ci is not None and ci[0] > 0)
    return out


def format_validity(label: str, v: dict) -> list[str]:
    def one(name: str, d: dict) -> str:
        if d["ci95"] is None:
            return f"  {name}: not enough data"
        lo, hi = d["ci95"]
        return (
            f"  {name}: mean quarterly rank correlation {d['value']:+.3f} (95% CI {lo:+.3f} to {hi:+.3f}; "
            f"{d['quarters_with_a_cross_section']} quarters)"
        )

    return [
        f"== validity check, {label}: {v['rows']} rows with a street surprise and a return ==",
        one("street surprise vs 5-day excess return", v["street_surprise"]),
        f"  on the {v['rows_with_gaap_sue']} rows that also have a GAAP SUE:",
        one("street surprise", v["street_surprise_on_the_gaap_rows"]),
        one("GAAP SUE", v["gaap_sue"]),
        "  verdict: "
        + ("PASSED (the whole 95% interval is above zero)" if v["passed"] else "NOT PASSED: data judged unusable"),
    ]
