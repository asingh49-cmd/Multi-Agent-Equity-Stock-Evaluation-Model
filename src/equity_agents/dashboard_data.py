"""What the dashboard shows, as plain data (SPEC.md section 8).

Pure functions over the committed forward-log files. Nothing here calls a vendor or a model, and nothing writes. The
Streamlit page in ``dashboard/app.py`` only lays these results out, so everything that decides what a number means is
tested here without Streamlit.

The street-beat table is deliberately not ranked: rows are ordered by expected release date, and no function here
sorts or numbers names by P(beat). The upcoming analyst estimate is never shown (the log holds only its hash).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from equity_agents.forward import GRADES_NAME, LOG_NAME, read_lines, verify_chain
from equity_agents.fundamentals_file import load as load_fundamentals  # noqa: F401  (the page reads it through here)
from equity_agents.performance import load as load_performance  # noqa: F401  (the page reads it through here)
from equity_agents.streetforward import (
    MIN_GRADED_FOR_READING,
    MIN_QUARTERS_FOR_READING,
    STREET_GRADES,
    STREET_LOG,
    latest_entries,
    street_report,
)

STATE_UPCOMING = "upcoming"
STATE_AWAITING = "released, not yet graded"
STATE_GRADED = "graded"
STATE_EXCLUDED = "excluded from grading"
STATE_SKIPPED = "not scored"
STATES = (STATE_UPCOMING, STATE_AWAITING, STATE_GRADED, STATE_EXCLUDED, STATE_SKIPPED)

BEAT_DEFINITION = (
    "A beat means the reported EPS came in above the consensus estimate Yahoo showed before the release. "
    "P(beat) is the fixed model's probability of that."
)
NOT_ADVICE = "Research prioritization, not investment advice. Nothing on this page is a recommendation or a forecast."

# What each table column means, shown when a reader hovers over its header. Plain words, no forecast language.
COLUMN_HELP = {
    "ticker": "The company's stock ticker.",
    "expected_day": (
        "The day the company is expected to report earnings, from Yahoo's calendar. Companies can move it, and the log "
        "records the new date the next time it is updated."
    ),
    "days_to_release": "Calendar days from today to the expected release. Negative means the date has passed.",
    "state": (
        "Where the name is: upcoming (not reported yet); released, not yet graded (reported, the next grading run will "
        "score it); graded (compared with the actual result); excluded from grading (no clean result could be matched "
        "to it); not scored (the model could not score it)."
    ),
    "p_beat": (
        "The fixed model's probability that the company's reported EPS comes in above the analyst consensus Yahoo "
        "showed before the release. It is not a forecast of the stock price and not advice. It only means something if "
        "it beats the beat-rate columns beside it once releases are graded; 'Evidence so far' says how many are."
    ),
    "own_rate_recent_8": (
        "How often this company beat the analyst estimate over its last 8 quarters, nudged toward 50% so a short "
        "streak is not read as certainty: (beats + 1) / (quarters + 2). This is the bar the model has to beat."
    ),
    "own_rate_all": "The same beat rate over every earlier quarter the log knows for this company.",
    "pooled_rate": "How often all companies in the universe beat the estimate in earlier quarters. Same for all names.",
    "last_quarter_beat": "Whether the company beat the analyst estimate in its most recent report.",
    "known_quarters": "Quarters of earnings history the log had for this company when the entry was written.",
    "data_age_days": "Days since this entry was written. An older entry reflects older data.",
    "revised_history": (
        "Yes if Yahoo had changed this company's past EPS figures since the previous entry and that change was "
        "accepted. The company's signals may have moved for that reason alone."
    ),
    "skipped_reason": "Why the model could not score this name.",
    # one name's history
    "logged_at": "When the entry was written, in UTC.",
    "entry": "The first 12 characters of the entry's hash. The log file holds the full hash.",
    "changed": "What differs from the entry before it. The analyst estimate is not stored, only its fingerprint.",
    "model": "The id of the frozen model that produced the score.",
    # earlier SUE-class log
    "graded": "Whether the release this entry was written for has been graded.",
    "predicted_class": "The class the earlier model found most likely: up, flat or down.",
    "p_up": "The earlier model's probability for the 'up' class.",
    "p_flat": "The earlier model's probability for the 'flat' class.",
    "p_down": "The earlier model's probability for the 'down' class.",
    "baseline_last_class": "Baseline: guess the same class as the company's previous quarter.",
    "baseline_majority": "Baseline: always guess the most common class.",
}


@dataclass(frozen=True)
class StreetView:
    entries: list[dict]
    grades: list[dict]
    problems: list[str]
    report: dict
    last_logged_at: datetime | None
    skipped_reasons: dict[str, int] = field(default_factory=dict)


def _parse(ts: str) -> datetime:
    d = datetime.fromisoformat(ts)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def load_street(directory: Path | str) -> StreetView:
    """Read the street-beat chain and its grades. Raises ForwardLogError if a file is not valid JSON."""
    d = Path(directory)
    entries = read_lines(d / STREET_LOG)
    grades = read_lines(d / STREET_GRADES)
    problems = verify_chain(entries)
    last = max((_parse(e["logged_at"]) for e in entries), default=None)
    latest = latest_entries(entries).values()
    reasons = Counter(e["skipped"] for e in latest if e.get("skipped"))
    return StreetView(entries, grades, problems, street_report(entries, grades), last, dict(reasons))


def _grade_state(entry: dict, grades_by_entry: dict[str, dict], today: date) -> str:
    if entry.get("skipped"):
        return STATE_SKIPPED
    g = grades_by_entry.get(entry["hash"])
    if g is not None:
        return STATE_GRADED if g["status"] == "graded" else STATE_EXCLUDED
    return STATE_AWAITING if date.fromisoformat(entry["expected_day"]) < today else STATE_UPCOMING


def name_rows(entries: Sequence[dict], grades: Sequence[dict], now: datetime) -> list[dict]:
    """One row per company: its latest entry. Ordered by expected release date, then ticker; never by P(beat)."""
    by_entry = {g["entry_hash"]: g for g in grades}
    count = Counter(e["ticker"] for e in entries)
    revised = {e["ticker"] for e in entries if e.get("revised_history")}
    rows = []
    for t, e in latest_entries(entries).items():
        logged = _parse(e["logged_at"])
        row = {
            "ticker": t,
            "entry_hash": e["hash"],
            "state": _grade_state(e, by_entry, now.date()),
            "skipped_reason": e.get("skipped"),
            "entries_logged": count[t],
            "logged_at": logged,
            "data_age_days": round((now - logged).total_seconds() / 86400, 1),
            "revised_history": t in revised,
        }
        if not e.get("skipped"):
            b, s = e["baselines"], e["signals"]
            row |= {
                "expected_day": e["expected_day"],
                "days_to_release": (date.fromisoformat(e["expected_day"]) - now.date()).days,
                "p_beat": e["p_beat"],
                "own_rate_recent_8": b["own_rate_recent_8"],
                "own_rate_all": b["own_rate_all"],
                "pooled_rate": b["pooled_rate"],
                "last_quarter_beat": b["last_quarter_beat"],
                "known_quarters": b["known_quarters"],
                "beat_rate_8": s["beat_rate_8"],
                "last_surprise_pct": s["last_surprise_pct"],
                "mean_surprise_4": s["mean_surprise_4"],
            }
        rows.append(row)
    rows.sort(key=lambda r: (r["state"] == STATE_SKIPPED, r.get("expected_day", ""), r["ticker"]))
    return rows


def _what_changed(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return ["first entry"]
    if old.get("skipped") or new.get("skipped"):
        return ["scored status changed"] if bool(old.get("skipped")) != bool(new.get("skipped")) else []
    out = []
    if old["expected_day"] != new["expected_day"]:
        out.append("expected date")
    if old["estimate_sha256"] != new["estimate_sha256"]:
        out.append("estimate (value not stored)")
    out += [f"signal {k}" for k in new["signals"] if old["signals"].get(k) != new["signals"][k]]
    return out


def name_history(entries: Sequence[dict], ticker: str) -> list[dict]:
    """Every entry logged for one company, oldest first, with what moved since the one before it."""
    rows, prev = [], None
    for e in (e for e in entries if e["ticker"] == ticker):
        row = {
            "logged_at": _parse(e["logged_at"]),
            "entry": e["hash"][:12],
            "changed": ", ".join(_what_changed(prev, e)) or "nothing that is scored",
            "revised_history": bool(e.get("revised_history")),
        }
        if e.get("skipped"):
            row["skipped_reason"] = e["skipped"]
        else:
            row |= {
                "expected_day": e["expected_day"],
                "p_beat": e["p_beat"],
                "own_rate_recent_8": e["baselines"]["own_rate_recent_8"],
                "model": e["model"]["id"],
            }
        rows.append(row)
        prev = e
    return rows


def earlier_log_rows(directory: Path | str) -> tuple[list[dict], list[str]]:
    """The first, SUE-class log (`log.jsonl`), latest entry per name, with no rank. Returns rows and chain problems."""
    d = Path(directory)
    entries = read_lines(d / LOG_NAME)
    graded = {g["entry_hash"] for g in read_lines(d / GRADES_NAME)}
    rows = []
    for t, e in latest_entries(entries).items():
        row = {"ticker": t, "logged_at": _parse(e["logged_at"]), "graded": e["hash"] in graded}
        if e.get("skipped"):
            row["skipped_reason"] = e["skipped"]
        else:
            p = e["proba"]
            row |= {
                "predicted_class": e["pred_class"],
                "p_up": p["up"],
                "p_flat": p["flat"],
                "p_down": p["down"],
                "baseline_last_class": e["baselines"]["last_class"],
                "baseline_majority": e["baselines"]["majority"],
            }
        rows.append(row)
    rows.sort(key=lambda r: r["ticker"])
    return rows, verify_chain(entries)


# The terms the pages use, in plain words. One list: the dashboard shows it on every page and the README's table is
# generated from it (a test fails if they differ), so a term is defined once.
GLOSSARY = (
    (
        "Beat",
        "Reported earnings per share (EPS) above the consensus estimate by at least one cent, using Yahoo's figures "
        "from before the release.",
    ),
    (
        "P(beat)",
        "The fixed model's probability of a beat at the company's next release. It is not a forecast of the stock "
        "move and not a pick.",
    ),
    (
        "Consensus estimate",
        "The analysts' consensus EPS forecast, as Yahoo shows it before the release. One source, and Yahoo does not "
        "publish its definition.",
    ),
    (
        "Reported EPS",
        "Earnings per share as Yahoo records it for a release. For some companies and quarters it is the GAAP figure "
        "and for others an adjusted one.",
    ),
    (
        "GAAP and adjusted EPS",
        "GAAP follows accounting rules and includes one-off items. Adjusted EPS leaves some of them out, and companies "
        "and analysts define it differently.",
    ),
    (
        "Surprise %",
        "The percentage Yahoo reports for a release: roughly reported minus estimate, as a share of the estimate. "
        "Capped at 50% in the log so a tiny estimate cannot dominate.",
    ),
    ("Own beat rate (last 8)", "How often that company beat in its last eight quarters."),
    ("Pooled rate", "How often all companies' releases beat, taken together."),
    ("Baseline", "A simple rule the model has to do better than, scored on the same releases."),
    (
        "Log loss",
        "A score for probabilities. Lower is better, and a confident wrong answer costs the most.",
    ),
    (
        "Interval (95% or 99%)",
        "The range the true difference plausibly lies in, found by resampling whole calendar quarters. A range that "
        "includes zero means no distinguishable difference.",
    ),
    (
        "SUE",
        "Standardized unexpected earnings: the change in GAAP EPS from the same quarter a year earlier, in units of "
        "the company's own recent variability.",
    ),
    (
        "5-day excess return",
        "The stock's return over the five trading days after the release, minus a sector fund's return over the same "
        "days.",
    ),
    (
        "Rank correlation",
        "How closely two orderings of companies agree: +1 is identical, 0 is unrelated, -1 is reversed.",
    ),
    (
        "Earnings-quality measures",
        "Five ratios computed from a company's own SEC filings: cash flow against profit, accruals, and the change in "
        "margins and in working capital. Shown beside a name for context. They are not part of P(beat).",
    ),
    (
        "Backtest and forward test",
        "A backtest replays a model on past data (here fetched after the events). The forward test records each "
        "score before the release exists and grades it afterwards.",
    ),
)


def glossary_markdown() -> str:
    """The glossary as a markdown table: what the README carries between its glossary markers."""
    lines = ["| Term | Plain meaning |", "|---|---|"]
    lines += [f"| **{term}** | {meaning} |" for term, meaning in GLOSSARY]
    return "\n".join(lines)


PERFORMANCE_FILE = "results.json"

VERDICT_TEXT = {
    "beats the baseline": "Beats the baseline",
    "worse than the baseline": "Worse than the baseline",
    "not distinguishable from the baseline": "Not distinguishable",
}

PERFORMANCE_HELP = {
    "comparison": "What is being compared. The baseline is a simple rule the model has to do better than.",
    "estimate": (
        "The size of the difference between the model and the baseline (or, for a correlation, its value). "
        "For differences, a positive number means the model did better."
    ),
    "interval": (
        "The range the true difference plausibly lies in, found by resampling whole calendar quarters, because rows in "
        "one quarter share market conditions. A range that includes zero means the difference is not distinguishable "
        "from no difference."
    ),
    "n": "How many releases (or quarters, for a correlation) the comparison is based on.",
    "quarters": (
        "How many calendar quarters those releases span. The interval resamples these, so this is the effective sample."
    ),
    "result": (
        "Beats: the whole interval is above zero. Worse: it is entirely below. Not distinguishable: it includes zero. "
        "The rule was fixed before any result was seen."
    ),
    "what": "What the number measures, and which direction is better.",
}


def performance_rows(section: dict) -> list[dict]:
    """One table row per comparison in a results section, formatted for display. No number is changed."""
    out = []
    for r in section["rows"]:
        corr = r["kind"] == "correlation"
        places = 3 if corr else 4
        lo, hi = r["ci"]
        out.append(
            {
                "comparison": r["label"],
                "estimate": f"{r['estimate']:+.{places}f}",
                "interval": f"{lo:+.{places}f} to {hi:+.{places}f} ({r['ci_level']}%)",
                "n": f"{r['n']:,} {r['n_unit']}",
                "quarters": r["quarters"],
                "result": "Reference, no baseline" if r["verdict"] is None else VERDICT_TEXT[r["verdict"]],
                "what": r["what"],
            }
        )
    return out


FUNDAMENTALS_MEASURES = (
    (
        "ocf_to_net_income",
        "Cash flow vs profit",
        "Operating cash flow divided by net income for the quarter. Above 1.0 means the profit arrived as cash. "
        "Left out when net income is not positive.",
    ),
    (
        "accruals_to_assets",
        "Accruals",
        "Net income minus operating cash flow, as a share of average total assets. Higher means more of the profit "
        "had not yet arrived as cash.",
    ),
    (
        "gross_margin_change",
        "Gross margin, change",
        "Gross profit as a share of revenue, minus the same quarter a year earlier, in percentage points.",
    ),
    (
        "operating_margin_change",
        "Operating margin, change",
        "Operating income as a share of revenue, minus the same quarter a year earlier, in percentage points.",
    ),
    (
        "working_capital_change",
        "Working capital, change",
        "Current assets minus current liabilities, against a year earlier, as a share of the last four quarters' "
        "revenue.",
    ),
)
FUNDAMENTALS_NOTE = (
    "GAAP figures from the company's own 10-Q and 10-K, as first filed, so a one-off item moves them. Context only: "
    "not part of P(beat), and nothing here has been shown to predict anything."
)


def _fundamental_text(key: str, value: float) -> str:
    if key == "ocf_to_net_income":
        return f"{value:.2f}x"
    if key in ("gross_margin_change", "operating_margin_change"):
        return f"{100 * value:+.1f} pts"
    return f"{100 * value:+.1f}%"


def fundamentals_rows(doc: dict | None, ticker: str) -> list[dict]:
    """The rows for one name's panel, formatted for display. Empty when the file has nothing for the name.

    A measure the filings could not give is omitted, never shown as zero. Each row says which quarter it describes and
    the day it became public."""
    if not doc:
        return []
    entries = (doc.get("names") or {}).get(ticker) or {}
    rows = []
    for key, label, meaning in FUNDAMENTALS_MEASURES:
        e = entries.get(key)
        if e is None:
            continue
        rows.append(
            {
                "key": key,
                "measure": label,
                "value": _fundamental_text(key, e["value"]),
                "quarter": e["quarter_end"],
                "public": e["available_at"],
                "meaning": meaning,
                "accessions": list(e["accessions"]),
            }
        )
    return rows


def data_age_text(last: datetime | None, now: datetime) -> str:
    if last is None:
        return "nothing logged yet"
    hours = (now - last).total_seconds() / 3600
    return f"{hours:.0f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"


def evidence_progress(report: dict) -> dict:
    """How far the forward test is from a first reading, with the same thresholds the report itself applies."""
    graded = report.get("releases_comparable", 0)
    quarters = report.get("quarters_spanned", 0)
    return {
        "graded": graded,
        "graded_needed": MIN_GRADED_FOR_READING,
        "graded_share": min(graded / MIN_GRADED_FOR_READING, 1.0),
        "quarters": quarters,
        "quarters_needed": MIN_QUARTERS_FOR_READING,
        "quarters_share": min(quarters / MIN_QUARTERS_FOR_READING, 1.0),
        "ready": graded >= MIN_GRADED_FOR_READING and quarters >= MIN_QUARTERS_FOR_READING,
    }


def release_calendar(rows: Sequence[dict]) -> list[dict]:
    """Scored names whose release is still ahead, counted per week (the Monday that starts it), oldest week first."""
    weeks: Counter[date] = Counter()
    for r in rows:
        if r["state"] == STATE_UPCOMING:
            d = date.fromisoformat(r["expected_day"])
            weeks[d - timedelta(days=d.weekday())] += 1
    return [{"week_starting": w.isoformat(), "releases": n} for w, n in sorted(weeks.items())]


def next_release(rows: Sequence[dict]) -> dict | None:
    """The earliest upcoming release day and every name expected that day."""
    ahead = [r for r in rows if r["state"] == STATE_UPCOMING]
    if not ahead:
        return None
    first = min(r["expected_day"] for r in ahead)
    on_day = sorted(r["ticker"] for r in ahead if r["expected_day"] == first)
    return {
        "day": first,
        "days_to_release": next(r["days_to_release"] for r in ahead if r["expected_day"] == first),
        "tickers": on_day,
    }


WINDOWS = {"Next 7 days": 7, "Next 30 days": 30, "Next 60 days": 60, "All": None}


def in_window(rows: Sequence[dict], window: str) -> list[dict]:
    """Rows whose release is within the window. 'All' keeps every row, including names with no release date."""
    days = WINDOWS[window]
    if days is None:
        return list(rows)
    return [r for r in rows if r.get("days_to_release") is not None and r["days_to_release"] <= days]


SPOTLIGHT_DAYS = 7
SPOTLIGHT_MAX = 6
BEAT_WINDOW = 8  # the signal's own window (consensus.BEAT_WINDOW); the card says how many reports it really covers


def _spotlight_sentence(r: dict) -> str:
    """Why a name is on the page, from its logged signals only. Describes past surprises; never says what comes next."""
    mean, last = r["mean_surprise_4"], r["last_surprise_pct"]
    n = min(BEAT_WINDOW, r["known_quarters"])
    beats = round(r["beat_rate_8"] * n)
    side = "above" if mean >= 0 else "below"
    return (
        f"Over its last four reports it came in {abs(mean):.1f}% {side} the analyst estimate on average "
        f"(last quarter {last:+.1f}%). It beat the estimate in {beats} of its last {n} reports; "
        f"the pooled rate across all names is {r['pooled_rate']:.0%}."
    )


def spotlight(rows: Sequence[dict], days: int = SPOTLIGHT_DAYS, limit: int = SPOTLIGHT_MAX) -> dict | None:
    """The names reporting soon whose recent surprises against the analyst estimate were largest.

    Chosen from the logged signals by size of the 4-quarter average surprise, either direction, then ticker. The model's
    P(beat) is never read here, so this is not a list of picks. If nothing reports within ``days`` of today, the window
    moves to start at the first release that is ahead (``widened`` says so). None if no release is ahead at all.
    """
    ahead = [r for r in rows if r["state"] == STATE_UPCOMING]
    if not ahead:
        return None
    inside = [r for r in ahead if r["days_to_release"] <= days]
    widened = not inside
    if widened:
        start = min(r["days_to_release"] for r in ahead)
        inside = [r for r in ahead if r["days_to_release"] <= start + days]
    inside.sort(key=lambda r: (-abs(r["mean_surprise_4"]), r["ticker"]))
    cards = []
    for r in inside[:limit]:
        n = min(BEAT_WINDOW, r["known_quarters"])
        cards.append(
            {
                "ticker": r["ticker"],
                "expected_day": r["expected_day"],
                "days_to_release": r["days_to_release"],
                "mean_surprise_4": r["mean_surprise_4"],
                "last_surprise_pct": r["last_surprise_pct"],
                "beats": round(r["beat_rate_8"] * n),
                "of": n,
                "beat_rate_8": r["beat_rate_8"],
                "pooled_rate": r["pooled_rate"],
                "known_quarters": r["known_quarters"],
                "entry": r["entry_hash"][:12],
                "entry_hash": r["entry_hash"],
                "why": _spotlight_sentence(r),
            }
        )
    return {
        "cards": cards,
        "widened": widened,
        "candidates": len(inside),
        "first_day": min(r["expected_day"] for r in inside),
        "last_day": max(r["expected_day"] for r in inside),
        "days": days,
    }


NEWS_FILE = "news.json"
NEWS_MAX_AGE_DAYS = 14  # older notes are not shown: a week-old search says little about a release that is near


def load_news(path: Path | str) -> dict | None:
    """The spotlight news file, or None if it is missing or unreadable. The page shows nothing rather than guess."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("entries"), dict) else None


def news_for(news: dict | None, ticker: str, now: datetime, max_age_days: int = NEWS_MAX_AGE_DAYS) -> dict | None:
    """The verified news claims for one name, or None when there is nothing fresh to show.

    Returns the claims (each with its link, date and verbatim quote), the day they were gathered, and whether the
    search itself ran. An old file, a name that was not looked up, or a search that failed gives None."""
    if not news:
        return None
    entry = news["entries"].get(ticker)
    try:
        gathered = _parse(news["generated_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if not entry or not entry.get("searched") or (now - gathered) > timedelta(days=max_age_days):
        return None
    claims = [
        c
        for c in entry.get("claims", [])
        if c.get("claim") and c.get("url", "").startswith("https://") and c.get("quote")
    ]
    return {"claims": claims, "gathered": gathered.date().isoformat()}


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+!|~$:@])")


def md_escape(text: str) -> str:
    """Third-party or model-written text made safe to put inside Streamlit markdown: no links, no HTML, no colour or
    emoji directives, and no `$...$` formulas (a pair of dollar amounts would otherwise render as maths)."""
    return _MD_SPECIAL.sub(r"\\\1", " ".join(str(text).split()))


def safe_link(url: str) -> str:
    """A URL that cannot close a markdown link early."""
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29").replace("[", "%5B").replace("]", "%5D")
