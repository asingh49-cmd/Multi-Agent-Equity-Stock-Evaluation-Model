"""The street-beat forward log (pre-registered in docs/eval_log.md, 2026-12-27, "the street-beat forward log").

A second hash chain next to the SUE and return log (same ``forward`` machinery, own files). Before a company's next
earnings release it records P(beat the consensus) from a fixed logistic model, the baselines the model must beat, and a
hash of the estimate on screen. After the release, a later command grades it against Yahoo's reported figure. The log
proves what was said and when; it proves nothing about the model until enough releases are graded, and the report
says so.

* The model is fitted once, on the pooled backtest rows, and saved (``street_model.json``). It is never refit.
* Signals are rebuilt at each logging from a fresh Yahoo pull, through the point-in-time guard
  (``features.point_in_time``).
* An entry is written only if something it contains changed since that name's previous entry.
* An entry counts for a release only if it was logged before the start of the release day (New York).
* Yahoo's estimates are not published: an entry carries a hash of the estimate, never the number.
"""

from __future__ import annotations

import hashlib
import json
import time as clock
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from equity_agents.backtest import cluster_mean_ci, verdict
from equity_agents.consensus import (
    MATCH_DAYS,
    PRIMARY_SIGNALS,
    RETRIES,
    YRow,
    history_signals,
    match_rows,
    signal_table,
)
from equity_agents.features import point_in_time
from equity_agents.forward import GENESIS, canonical, entry_hash, read_lines, verify_chain
from equity_agents.freeze import sha256_file
from equity_agents.model import LogisticModel, Scaler
from equity_agents.prices import NY
from equity_agents.streetbeat import MATERIAL_LOG_LOSS, _known_usable, log_loss, pooled_rate

STREET_LOG = "street_log.jsonl"
STREET_GRADES = "street_grades.jsonl"
MODEL_FILE = "street_model.json"
LIVE_DIR = "live"
KIND = "street_beat"
RECENT_QUARTERS = 8
MIN_QUARTERS = 4
GIVE_UP_DAYS = 60
MIN_GRADED_FOR_READING = 500
MIN_QUARTERS_FOR_READING = 2
MAX_EMPTY_SHARE = 0.05  # more names than this with no rows at all means the pull was blocked, not that data is missing
MAX_REVISED_SHARE = 0.02  # more names than this with revised history means Yahoo's past figures moved, not new releases
REVISED_KEY = "revised history: signals moved with no new quarter"
SAME_RUN_WINDOW = timedelta(hours=2)  # an earlier pull this recent counts as "the same run" for the repeatability check

__all__ = ["GENESIS", "canonical", "entry_hash", "read_lines", "verify_chain"]


class StreetForwardError(RuntimeError):
    pass


# --- the live pull ----------------------------------------------------------------------------------------------


def live_pull(
    directory: Path | str,
    tickers: Sequence[str],
    fetch: Callable[[str], list[dict]],
    now: datetime,
    sleep: Callable[[float], None] = clock.sleep,
) -> tuple[dict[str, list[YRow]], dict]:
    """One fresh pull, including upcoming rows, saved locally under a time-stamped name. A name that keeps failing is
    left out and recorded."""
    rows: dict[str, list[dict]] = {}
    failed: dict[str, str] = {}
    for t in sorted({t.upper() for t in tickers}):
        for attempt in range(1, RETRIES + 1):
            try:
                rows[t] = fetch(t)
                break
            except Exception as exc:  # noqa: BLE001 - a vendor failure is a recorded fact
                if attempt == RETRIES:
                    failed[t] = type(exc).__name__
                else:
                    sleep(2.0 * attempt)
    d = Path(directory) / LIVE_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"pull_{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    parsed = {
        t: sorted(
            (YRow(t, datetime.fromisoformat(r["at"]), r["estimate"], r["reported"], r["surprise_pct"]) for r in rs),
            key=lambda y: y.at,
        )
        for t, rs in rows.items()
    }
    meta = {"pull_sha256": sha256_file(path), "path": str(path), "failed": failed, "names": len(rows)}
    return parsed, {**meta, "pulled_at": now.isoformat()}


def blocked_pull(live: Mapping[str, Sequence[YRow]], tickers: Sequence[str]) -> list[str]:
    """Names with no rows at all, if there are so many that the pull looks blocked (Yahoo can answer a blocked client
    with empty tables instead of an error). Empty list means the pull looks fine. Nothing may be written otherwise: a
    blocked pull would log bogus skips and, in grading, exclude releases that simply were not fetched."""
    empty = [t for t in sorted({t.upper() for t in tickers}) if not live.get(t)]
    return empty if len(empty) > MAX_EMPTY_SHARE * len(set(tickers)) else []


def previous_pull(
    directory: Path | str, now: datetime, window: timedelta = SAME_RUN_WINDOW, *, exclude: Path | str | None = None
) -> Path | None:
    """The most recent saved pull taken before ``now`` but within ``window`` of it, if there is one. ``exclude`` is the
    current pull's own file, which must never be compared with itself."""
    best: tuple[datetime, Path] | None = None
    skip = Path(exclude).resolve() if exclude else None
    for p in (Path(directory) / LIVE_DIR).glob("pull_*.json"):
        if skip is not None and p.resolve() == skip:
            continue
        try:
            at = datetime.strptime(p.stem.removeprefix("pull_"), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        if timedelta(0) < now - at <= window and (best is None or at > best[0]):
            best = (at, p)
    return best[1] if best else None


def compare_pulls(older: Path | str, newer: Path | str) -> dict:
    """Name by name, which saved rows differ between two pulls, and in which field. Rows match on their timestamp."""
    a = json.loads(Path(older).read_text(encoding="utf-8"))
    b = json.loads(Path(newer).read_text(encoding="utf-8"))
    differ: dict[str, list[str]] = {}
    for t in sorted(set(a) & set(b)):
        if a[t] == b[t]:
            continue
        ra, rb = {r["at"]: r for r in a[t]}, {r["at"]: r for r in b[t]}
        fields: set[str] = set()
        for at in set(ra) | set(rb):
            x, y = ra.get(at), rb.get(at)
            if x is None or y is None:
                fields.add("row set")
            else:
                fields |= {k for k in ("estimate", "reported", "surprise_pct") if x.get(k) != y.get(k)}
        differ[t] = sorted(fields) or ["row order"]
    return {"compared": len(set(a) & set(b)), "differ": differ, "only_in_one": sorted(set(a) ^ set(b))}


def format_same_run(cmp: dict, minutes: float) -> str:
    if not cmp["differ"] and not cmp["only_in_one"]:
        return f"same-run check: identical to the pull from {minutes:.0f} min earlier ({cmp['compared']} names)"
    shown = ", ".join(f"{t} ({'/'.join(f)})" for t, f in list(cmp["differ"].items())[:6])
    return (
        f"same-run check: WARNING, {len(cmp['differ'])} of {cmp['compared']} names differ from the pull "
        f"{minutes:.0f} min "
        f"earlier, and {len(cmp['only_in_one'])} appear in only one: {shown}. Yahoo's figures moved during this run."
    )


# --- the fixed model --------------------------------------------------------------------------------------------


def model_to_dict(m: LogisticModel, extra: dict) -> dict:
    return {
        "names": list(m.names),
        "mean": [float(x) for x in m.scaler.mean],
        "scale": [float(x) for x in m.scaler.scale],
        "weights": [float(x) for x in m.weights],
        "intercept": float(m.intercept),
        "n_train": m.n_train,
        "converged": m.converged,
        "id": m.id,
        **extra,
    }


def model_from_dict(d: dict) -> LogisticModel:
    return LogisticModel(
        tuple(d["names"]),
        Scaler(np.array(d["mean"]), np.array(d["scale"])),
        np.array(d["weights"]),
        float(d["intercept"]),
        int(d["n_train"]),
        bool(d["converged"]),
        d["id"],
    )


def fit_model(pooled_rows, yahoo_frozen: Mapping[str, Sequence[YRow]], retrieved_at: datetime, frozen_sha: str) -> dict:
    """Fit the logistic model on every scorable pooled backtest row. Returns the serialisable model."""
    srows = match_rows(pooled_rows, yahoo_frozen)[0]
    table, _ = signal_table(srows, yahoo_frozen, retrieved_at, PRIMARY_SIGNALS)
    train = [s for s in srows if s.row.release_accession in table]
    x = [table[s.row.release_accession] for s in train]
    m = LogisticModel.fit(x, [s.beat for s in train], PRIMARY_SIGNALS)
    return model_to_dict(
        m, {"trained_on_rows": len(train), "frozen_pull_sha256": frozen_sha, "regularisation": "L2 = 1.0"}
    )


def load_or_fit_model(directory: Path | str, fit: Callable[[], dict], *, write: bool) -> tuple[LogisticModel, dict]:
    path = Path(directory) / MODEL_FILE
    if path.is_file():
        d = json.loads(path.read_text(encoding="utf-8"))
    else:
        d = fit()
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(d, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return model_from_dict(d), d


# --- logging ----------------------------------------------------------------------------------------------------


def estimate_hash(ticker: str, expected_day: date, estimate: float) -> str:
    return hashlib.sha256(f"{ticker}|{expected_day.isoformat()}|{estimate:.4f}".encode()).hexdigest()


def _smoothed(known: Sequence[YRow]) -> float | None:
    if len(known) < MIN_QUARTERS:
        return None
    return (sum(y.beat for y in known) + 1) / (len(known) + 2)


def _fingerprint(parts: dict) -> str:
    return hashlib.sha256(canonical(parts).encode()).hexdigest()


def latest_fingerprints(entries: Sequence[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in entries:
        out[e["ticker"]] = e["fingerprint"]
    return out


def latest_entries(entries: Sequence[dict]) -> dict[str, dict]:
    return {e["ticker"]: e for e in entries}


def _why_changed(old: dict | None, expected_day: str, estimate_sha: str, signals: dict) -> list[str]:
    """What differs from the name's previous scored entry, for the run's tally. Never affects what is written."""
    if old is None or old.get("skipped"):
        return ["previous entry was a skip or absent"]
    out = []
    if old.get("expected_day") != expected_day:
        out.append("expected date")
    if old.get("estimate_sha256") != estimate_sha:
        out.append("estimate")
    if old.get("signals") != signals:
        out += [f"signal {k}" for k in signals if old.get("signals", {}).get(k) != signals[k]] or ["signals"]
    return out or ["expected time of day"]


def is_revised(old: dict | None, signals: dict, known_quarters: int) -> bool:
    """True if the name's signals moved although it has no new reported quarter: a past figure was revised."""
    if old is None or old.get("skipped") or old.get("signals") == signals:
        return False
    return old.get("baselines", {}).get("known_quarters") == known_quarters


def revision_check(
    tally: Mapping[str, int], last_entries: Mapping[str, dict], tickers: Sequence[str]
) -> tuple[int, int, bool]:
    """(names with revised history, names it could be judged for, whether that is more than the allowed share)."""
    base = sum(1 for t in {t.upper() for t in tickers} if last_entries.get(t) and not last_entries[t].get("skipped"))
    n = tally.get(REVISED_KEY, 0)
    return n, base, n > MAX_REVISED_SHARE * base


def make_bodies(
    now: datetime,
    live: Mapping[str, Sequence[YRow]],
    model: LogisticModel,
    model_info: dict,
    pull: dict,
    previous: Mapping[str, str],
    tickers: Sequence[str],
    last_entries: Mapping[str, dict] | None = None,
) -> tuple[list[dict], Counter]:
    """One entry body per name whose content changed since its previous entry. Also a count of what was left alone."""
    bodies: list[dict] = []
    tally: Counter[str] = Counter()
    pooled = pooled_rate(live, now)
    pulled_at = datetime.fromisoformat(pull["pulled_at"])
    base = {"kind": KIND, "logged_at": now.isoformat(), "pull_sha256": pull["pull_sha256"]}
    for t in sorted({t.upper() for t in tickers}):
        if t in pull.get("failed", {}):
            tally["left out: the pull failed for this name"] += 1
            continue
        hist = live.get(t) or []

        def skip(reason: str, t: str = t) -> None:
            fp = _fingerprint({"skipped": reason})
            if previous.get(t) == fp:
                tally["unchanged"] += 1
            else:
                bodies.append({**base, "ticker": t, "skipped": reason, "fingerprint": fp})
                tally["skipped: " + reason] += 1

        if not hist:
            # An empty table is more often a hiccup than a real absence; never replace a good entry with a skip for it.
            tally["left out: Yahoo returned an empty table"] += 1
            continue
        upcoming = sorted((y for y in hist if y.reported is None and y.at > now), key=lambda y: y.at)
        if not upcoming:
            skip("no upcoming earnings row")
            continue
        nxt = upcoming[0]
        if nxt.estimate is None:
            skip("the upcoming row has no estimate")
            continue
        feats = history_signals(
            t, hist, now, retrieved_at=pulled_at, reconstructed=False, data_version=pull["pull_sha256"]
        )
        if not feats:
            skip(f"fewer than {MIN_QUARTERS} known quarters")
            continue
        kept, rejected = point_in_time(feats, now)
        if rejected or len(kept) != len(PRIMARY_SIGNALS):
            skip("the point-in-time guard rejected a signal")
            continue
        vals = {f.name: float(f.value) for f in kept}
        p = float(model.predict_proba([vals])[0])
        known = _known_usable(hist, now)
        prev = last_outcome_from(known)
        signals = {k: round(v, 6) for k, v in vals.items()}
        b_recent, b_all = _smoothed(known[-RECENT_QUARTERS:]), _smoothed(known)
        baselines = {
            "own_rate_recent_8": b_recent,
            "own_rate_all": b_all,
            "pooled_rate": pooled,
            "last_quarter_beat": prev,
            "known_quarters": len(known),
        }
        ehash = estimate_hash(t, nxt.day, nxt.estimate)
        fp = _fingerprint({"expected": nxt.at.isoformat(), "estimate": ehash, "signals": signals})
        if previous.get(t) == fp:
            tally["unchanged"] += 1
            continue
        revised = False
        if previous.get(t) is not None and last_entries is not None:
            for why in _why_changed((last_entries or {}).get(t), nxt.day.isoformat(), ehash, signals):
                tally["changed: " + why] += 1
            revised = is_revised(last_entries.get(t), signals, len(known))
            if revised:
                tally[REVISED_KEY] += 1
        bodies.append(
            {
                **base,
                "ticker": t,
                "expected_release_at": nxt.at.isoformat(),
                "expected_day": nxt.day.isoformat(),
                "signals": signals,
                "p_beat": round(p, 6),
                "baselines": baselines,
                "estimate_sha256": ehash,
                "model": {"id": model_info["id"], "frozen_pull_sha256": model_info["frozen_pull_sha256"]},
                "fingerprint": fp,
                **({"revised_history": True} if revised else {}),
            }
        )
        tally["logged"] += 1
    return bodies, tally


def last_outcome_from(known: Sequence[YRow]) -> bool | None:
    return known[-1].beat if known else None


# --- grading ----------------------------------------------------------------------------------------------------


def _release_start(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=NY).astimezone(UTC)


def grade_entries(
    entries: Sequence[dict],
    live: Mapping[str, Sequence[YRow]],
    already: set[str],
    now: datetime,
    *,
    hold: Collection[str] = (),
    pull_sha256: str | None = None,
    replay: Mapping[str, bool] | None = None,
) -> list[dict]:
    """Grade every scored entry whose release has now happened (or is given up on). Graded ones are left alone.

    ``hold`` is a set of entry hashes to leave alone this time, neither graded nor excluded (the pull no longer
    reproduces what was logged). ``pull_sha256`` and ``replay`` are written into each record so a grade can be traced to
    the pull it used and whether that pull reproduced the entry."""
    out: list[dict] = []
    for e in entries:
        if e.get("skipped") or e["hash"] in already or e["hash"] in hold:
            continue
        expected = date.fromisoformat(e["expected_day"])
        done = [y for y in live.get(e["ticker"], []) if y.reported is not None]
        near = sorted(
            (abs((y.day - expected).days), y.at, y) for y in done if abs((y.day - expected).days) <= MATCH_DAYS
        )
        rec: dict = {
            "entry_hash": e["hash"],
            "ticker": e["ticker"],
            "logged_at": e["logged_at"],
            "graded_at": now.isoformat(),
            "expected_day": e["expected_day"],
            **({"pull_sha256": pull_sha256} if pull_sha256 else {}),
            **({"replay_matches": replay[e["hash"]]} if replay and e["hash"] in replay else {}),
        }
        if not near:
            if now.date() > expected + timedelta(days=GIVE_UP_DAYS):
                out.append(
                    {**rec, "status": "excluded", "reason": f"no release within {GIVE_UP_DAYS} days of the date"}
                )
            continue  # not released yet (or Yahoo has not caught up): wait
        if len(near) > 1 and near[1][0] == near[0][0]:
            out.append({**rec, "status": "excluded", "reason": "two Yahoo rows equally near the expected date"})
            continue
        y = near[0][2]
        rec["release_day"] = y.day.isoformat()
        if datetime.fromisoformat(e["logged_at"]) >= _release_start(y.day):
            out.append({**rec, "status": "excluded", "reason": "logged on or after the release day"})
            continue
        if not y.usable:
            out.append({**rec, "status": "excluded", "reason": "both figures under the $0.10 floor, or one is missing"})
            continue
        b = e["baselines"]
        out.append(
            {
                **rec,
                "status": "graded",
                "truth": bool(y.beat),
                "p_beat": e["p_beat"],
                "own_rate_recent_8": b["own_rate_recent_8"],
                "own_rate_all": b["own_rate_all"],
                "pooled_rate": b["pooled_rate"],
                "estimate_unchanged": estimate_hash(e["ticker"], expected, y.estimate) == e["estimate_sha256"],
            }
        )
    return out


def replay_check(entries: Sequence[dict], live: Mapping[str, Sequence[YRow]], already: set[str]) -> dict[str, bool]:
    """For each ungraded scored entry whose name is in the pull: does today's pull, read as of the moment the entry was
    logged, give the signals that were logged? False means a past figure has changed since (the pull is not the data
    the entry was built on), so grading against it would not be like for like. Entry hash -> reproduced."""
    out: dict[str, bool] = {}
    for e in entries:
        if e.get("skipped") or e["hash"] in already or not live.get(e["ticker"]):
            continue
        at = datetime.fromisoformat(e["logged_at"])
        feats = history_signals(e["ticker"], live[e["ticker"]], at, retrieved_at=at, reconstructed=True)
        out[e["hash"]] = {f.name: round(float(f.value), 6) for f in feats} == e["signals"]
    return out


# --- the report -------------------------------------------------------------------------------------------------


def _week(day: str) -> str:
    y, w, _ = date.fromisoformat(day).isocalendar()
    return f"{y}-W{w:02d}"


def _quarter(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def street_report(entries: Sequence[dict], grades: Sequence[dict]) -> dict:
    # One grade per (company, release): the last entry logged before it.
    latest: dict[tuple[str, str], dict] = {}
    for g in sorted(grades, key=lambda g: g["logged_at"]):
        if g["status"] == "graded":
            latest[(g["ticker"], g["release_day"])] = g
    graded = list(latest.values())
    scored = [e for e in entries if not e.get("skipped")]
    rep: dict = {
        "entries": len(entries),
        "entries_scored": len(scored),
        "entries_skipped": len(entries) - len(scored),
        "entries_graded_or_excluded": len(grades),
        "excluded_by_reason": dict(Counter(g["reason"] for g in grades if g["status"] == "excluded")),
        "releases_graded": len(graded),
        "quarters_spanned": len({_quarter(g["release_day"]) for g in graded}),
        "names_logged": len({e["ticker"] for e in scored}),
    }
    usable = [g for g in graded if g["own_rate_recent_8"] is not None and g["pooled_rate"] is not None]
    rep["releases_comparable"] = len(usable)
    if usable:
        keys = {
            "model": "p_beat",
            "own_rate_recent_8": "own_rate_recent_8",
            "own_rate_all": "own_rate_all",
            "pooled": "pooled_rate",
        }
        rep["mean_log_loss"] = {
            k: float(np.mean([log_loss(g[v], g["truth"]) for g in usable])) for k, v in keys.items()
        }
        rep["accuracy"] = {k: float(np.mean([(g[v] >= 0.5) == g["truth"] for g in usable])) for k, v in keys.items()}
        rep["beat_rate"] = float(np.mean([g["truth"] for g in usable]))
        rep["estimate_unchanged_share"] = float(np.mean([g["estimate_unchanged"] for g in graded]))
    enough = len(usable) >= MIN_GRADED_FOR_READING and rep["quarters_spanned"] >= MIN_QUARTERS_FOR_READING
    if not enough:
        rep["reading"] = (
            f"{len(usable)} release(s) graded over {rep['quarters_spanned']} quarter(s); a reading needs "
            f"{MIN_GRADED_FOR_READING} and {MIN_QUARTERS_FOR_READING} quarters, so these numbers support no conclusion"
        )
        return rep
    clusters: dict[str, list[float]] = {}
    for g in usable:
        clusters.setdefault(_week(g["release_day"]), []).append(
            log_loss(g["own_rate_recent_8"], g["truth"]) - log_loss(g["p_beat"], g["truth"])
        )
    ci = cluster_mean_ci(clusters)
    v = verdict(ci, "ci95")
    supports = v == "beats the baseline" and ci["value"] >= MATERIAL_LOG_LOSS
    rep["model_vs_recent_own_rate"] = {**ci, "verdict": v}
    rep["reading"] = (
        f"supports the backtest: the whole 95% interval is above zero and the gain is at least {MATERIAL_LOG_LOSS:.3f}"
        if supports
        else f"does not support the backtest ({v}, gain {ci['value']:+.4f})"
    )
    return rep


def format_street(rep: dict, problems: Sequence[str]) -> list[str]:
    lines = [
        f"street-beat forward log: {rep['entries']} entries ({rep['entries_scored']} scored, {rep['entries_skipped']} "
        f"skipped with a reason) for {rep['names_logged']} names; "
        f"{rep['entries_graded_or_excluded']} graded or excluded",
        "chain: intact" if not problems else "chain: BROKEN: " + "; ".join(problems),
        f"  {rep['reading']}",
    ]
    if rep["excluded_by_reason"]:
        lines.append("  excluded: " + "; ".join(f"{k} {v}" for k, v in rep["excluded_by_reason"].items()))
    if rep.get("mean_log_loss"):
        ll, acc = rep["mean_log_loss"], rep["accuracy"]
        lines += [
            f"  {rep['releases_comparable']} releases over {rep['quarters_spanned']} quarter(s); "
            f"beat rate {rep['beat_rate']:.1%}",
            f"    log loss: model {ll['model']:.4f}; own rate, last 8 (the bar) {ll['own_rate_recent_8']:.4f}; "
            f"own rate, all {ll['own_rate_all']:.4f}; pooled {ll['pooled']:.4f}",
            f"    accuracy: model {acc['model']:.1%}; the bar {acc['own_rate_recent_8']:.1%}",
            f"    the estimate shown after the release equalled the last one logged before it in "
            f"{rep['estimate_unchanged_share']:.1%} of releases",
        ]
    if rep.get("model_vs_recent_own_rate"):
        d = rep["model_vs_recent_own_rate"]
        lo, hi = d["ci95"]
        lines.append(f"    bar minus model: {d['value']:+.4f} (95% CI {lo:+.4f} to {hi:+.4f}): {d['verdict']}")
    return lines
