"""Dashboard (SPEC.md section 8). Run from the repository root:
uv run --group dashboard streamlit run dashboard/app.py

Reads the committed forward-log files and nothing else. It never calls a vendor or a model and never writes. Every
decision about what a number means lives in ``equity_agents.dashboard_data`` and is tested there; colours live in
``.streamlit/config.toml``, not in this file.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if importlib.util.find_spec("equity_agents") is None:  # a hosted install may not install the package itself
    sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from equity_agents.dashboard_data import (  # noqa: E402
    BEAT_DEFINITION,
    NOT_ADVICE,
    STATE_AWAITING,
    STATE_GRADED,
    STATE_SKIPPED,
    STATES,
    WINDOWS,
    data_age_text,
    earlier_log_rows,
    evidence_progress,
    in_window,
    load_street,
    name_history,
    name_rows,
    next_release,
    release_calendar,
)
from equity_agents.forward import ForwardLogError  # noqa: E402

REPO_URL = "https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model"
# The folder the page reads. EQUITY_FORWARD_LOG_DIR exists so the page can be tested against a scratch copy.
DEFAULT_DIR = ROOT / "data" / "forward_log"
LOG_DIR = Path(os.environ.get("EQUITY_FORWARD_LOG_DIR") or DEFAULT_DIR)


def _pct(label: str, help: str | None = None):
    return st.column_config.NumberColumn(label, format="%.1f%%", help=help)


def _how_to_read(n_names: int) -> None:
    with st.expander("How to read this page", icon=":material/help:"):
        st.markdown(
            f"""
**What is here.** A fixed model scores {n_names} large US companies on one question: will the next earnings release
beat the analyst consensus? Each score is written to a log *before* the release. The log is a hash chain, so editing or
deleting an old entry breaks it and the badge above turns red. A release is graded only after it has happened.

**What a beat is.** {BEAT_DEFINITION}

**What each number is beside.** *Own beat rate, last 8* is how often that company beat in its last eight quarters. It is
the bar the model has to clear, along with the all-quarters rate and the pooled rate across all companies. A model
number only means something if it does better than these once releases have been graded.

**Why nothing is ranked.** The table is ordered by release date. A higher P(beat) is not a better pick: it is a
probability of beating consensus, not a forecast of the stock move, and no graded release backs it yet.

**Known limits.** The consensus figures come from one source (Yahoo Finance). A first spot check against a second source
agreed on 84% of estimates, on a deliberately skewed sample of 20 names, below the 90% bar set in advance, so the data
stays labelled single-source until a clean random draw is done. The backtest did not show the model beating the simple
baselines. Details and numbers are in the evaluation log in the [repository]({REPO_URL}).
"""
        )


def forward_log_page() -> None:
    now = datetime.now(UTC)
    try:
        view = load_street(LOG_DIR)
    except ForwardLogError as exc:
        st.title("Forward log", icon=":material/monitoring:")
        st.error(f"The log could not be read: {exc}")
        return
    if not view.entries:
        st.title("Forward log", icon=":material/monitoring:")
        st.info(f"Nothing has been logged yet. Looked in `{LOG_DIR}`.")
        return

    rep = view.report
    rows = name_rows(view.entries, view.grades, now)
    nxt = next_release(rows)
    prog = evidence_progress(rep)

    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Forward log", icon=":material/monitoring:", width="content", anchor=False)
        if view.problems:
            st.badge("Chain broken", icon=":material/error:", color="red", help="The log may have been edited.")
        else:
            st.badge(
                "Chain intact",
                icon=":material/verified:",
                color="green",
                help="Every entry's hash matches the one before it, so nothing has been edited or removed.",
            )
        st.badge(f"Logged {data_age_text(view.last_logged_at, now)}", icon=":material/schedule:", color="gray")
    st.markdown(
        "Earnings-beat scores, written before each release and graded only after it. "
        "Research prioritization, not investment advice."
    )
    if view.problems:
        st.error(
            "The hash chain is broken, so the log may have been edited. Do not rely on anything below. "
            + "; ".join(view.problems[:3]),
            title="Log integrity",
        )
    _how_to_read(rep["names_logged"])

    with st.container(horizontal=True):
        st.metric(
            "Names scored",
            rep["names_logged"],
            border=True,
            icon=":material/groups:",
            help=f"{rep['entries']} entries written in all; names the log could not score are listed below the table.",
        )
        st.metric(
            "Next release",
            nxt["day"] if nxt else "none ahead",
            f"in {nxt['days_to_release']} days" if nxt else None,
            delta_color="off",
            delta_arrow="off",
            border=True,
            icon=":material/event:",
            help=("Expected that day: " + ", ".join(nxt["tickers"])) if nxt else None,
        )
        st.metric(
            "Releases graded",
            rep["releases_graded"],
            border=True,
            icon=":material/fact_check:",
            help="Releases that have happened, been found in the data, and been scored against the logged entry.",
        )
        st.metric(
            "Names awaiting a grade",
            sum(r["state"] == STATE_AWAITING for r in rows),
            border=True,
            icon=":material/hourglass_top:",
            help="Release date has passed; the next grading run will pick them up.",
        )

    left, right = st.columns([2, 3])
    with left.card("Evidence so far", icon=":material/science:", caption="What a first reading needs"):
        st.progress(prog["graded_share"], text=f"{prog['graded']} of {prog['graded_needed']} graded releases")
        st.progress(prog["quarters_share"], text=f"{prog['quarters']} of {prog['quarters_needed']} quarters spanned")
        if prog["ready"]:
            st.info(rep["reading"], title="Forward-test reading", icon=":material/insights:")
        else:
            st.warning(rep["reading"], title="Too early to read", icon=":material/hourglass_empty:")
    calendar = pd.DataFrame(release_calendar(rows))
    with right.card(
        "Releases expected per week", icon=":material/calendar_month:", caption="When evidence will arrive"
    ):
        if calendar.empty:
            st.caption("No release is ahead of the log.")
        else:
            peak = calendar.loc[calendar["releases"].idxmax()]
            st.echarts_chart(
                {
                    "tooltip": {"trigger": "axis"},
                    "grid": {"left": 36, "right": 12, "top": 12, "bottom": 28},
                    "dataset": {"source": calendar},
                    "xAxis": {"type": "category", "axisLabel": {"hideOverlap": True}},
                    "yAxis": {"type": "value", "minInterval": 1},
                    "series": [{"type": "bar", "name": "Releases", "encode": {"x": "week_starting", "y": "releases"}}],
                },
                height=190,
                alt=(
                    f"Expected releases per week, from the week of {calendar['week_starting'].iloc[0]}; "
                    f"busiest is the week of {peak['week_starting']} with {int(peak['releases'])}"
                ),
            )
            st.caption("Each bar is a week, labelled by its Monday. The first grades come from the early bars.")

    df = pd.DataFrame(rows)
    with st.card(
        "Names",
        icon=":material/table_chart:",
        caption=(
            "Ordered by expected release date, not ranked. Sorting a column is your choice; "
            "the page does not treat a higher P(beat) as a better pick."
        ),
    ):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            window = st.segmented_control(
                "Release window", list(WINDOWS), default="All", required=True, key="window", size="medium"
            )
            picked = st.pills(
                "State",
                STATES,
                selection_mode="multi",
                default=[s for s in STATES if s != STATE_SKIPPED],
                key="states",
                help="Empty means every state.",
            )
            query = st.text_input(
                "Find a ticker",
                placeholder="Find a ticker",
                label_visibility="collapsed",
                key="ticker_query",
                width=180,
            )
        wanted = set(picked) if picked else set(STATES)
        kept = [r for r in in_window(rows, window) if r["state"] in wanted]
        if query.strip():
            kept = [r for r in kept if query.strip().upper() in r["ticker"]]
        table = pd.DataFrame(kept, columns=df.columns)
        for col in ("p_beat", "own_rate_recent_8", "own_rate_all", "pooled_rate"):
            if col in table:
                table[col] = table[col] * 100
        cols = [
            "ticker",
            "expected_day",
            "days_to_release",
            "state",
            "p_beat",
            "own_rate_recent_8",
            "own_rate_all",
            "pooled_rate",
            "last_quarter_beat",
            "known_quarters",
            "data_age_days",
            "revised_history",
            "skipped_reason",
        ]
        st.dataframe(
            table[[c for c in cols if c in table]],
            hide_index=True,
            width="stretch",
            height=460,
            alt=f"{len(table)} companies by expected earnings date, model P(beat) beside their own beat rates",
            column_config={
                "ticker": "Ticker",
                "expected_day": "Expected release",
                "days_to_release": "Days to release",
                "state": "State",
                "p_beat": _pct("Model P(beat)", "Fixed model. Read 'Evidence so far' for how much is behind it."),
                "own_rate_recent_8": _pct("Own beat rate, last 8", "The bar the model has to beat."),
                "own_rate_all": _pct("Own beat rate, all"),
                "pooled_rate": _pct("Pooled beat rate"),
                "last_quarter_beat": "Beat last quarter",
                "known_quarters": "Quarters known",
                "data_age_days": "Data age (days)",
                "revised_history": "After a history revision",
                "skipped_reason": "Why not scored",
            },
        )
        shown = f"Showing {len(table)} of {len(df)} names."
        n_skipped = int((df["state"] == STATE_SKIPPED).sum())
        if n_skipped:
            shown += (
                f" {n_skipped} not scored: "
                + "; ".join(f"{k} ({v})" for k, v in sorted(view.skipped_reasons.items()))
                + ". Pick 'not scored' under State to list them."
            )
        st.caption(shown)

    with st.card(
        "One name",
        icon=":material/search:",
        caption="Every entry logged for a company, and what moved between them",
    ):
        pick = st.selectbox("Company", sorted(df["ticker"]), index=None, placeholder="Choose a ticker", key="pick")
        if pick:
            hist = pd.DataFrame(name_history(view.entries, pick))
            for col in ("p_beat", "own_rate_recent_8"):
                if col in hist:
                    hist[col] = hist[col] * 100
            st.dataframe(
                hist,
                hide_index=True,
                width="stretch",
                alt=f"Entries logged for {pick} and what changed between them",
                column_config={
                    "logged_at": "Logged (UTC)",
                    "entry": "Entry hash",
                    "changed": "What moved since the entry before",
                    "revised_history": "After a history revision",
                    "skipped_reason": "Why not scored",
                    "expected_day": "Expected release",
                    "p_beat": _pct("Model P(beat)"),
                    "own_rate_recent_8": _pct("Own beat rate, last 8"),
                    "model": "Model id",
                },
            )
            row = df[df["ticker"] == pick].iloc[0]
            if row["state"] != STATE_SKIPPED:
                st.caption(
                    f"Signals in the latest entry: beat rate over the last 8 quarters {row['beat_rate_8']:.0%}; "
                    f"last surprise {row['last_surprise_pct']:+.1f}%; "
                    f"mean of the last 4 surprises {row['mean_surprise_4']:+.1f}%. "
                    "The analyst estimate for the coming release is not shown: the log keeps only its hash."
                )
            if row["state"] == STATE_GRADED:
                st.caption("This release has been graded; the result is in the grades file and counted above.")

    with st.expander("Earlier log: SUE-class model", icon=":material/history:"):
        try:
            early, problems = earlier_log_rows(LOG_DIR)
        except ForwardLogError as exc:
            st.error(f"The earlier log could not be read: {exc}")
        else:
            st.caption(
                f"The first forward log ({len(early)} names), from before the street-beat log. "
                "It predicts the SUE class (up, flat, down) of the 5-day excess return, not beats. "
                "Its backtest did not beat the 'same class as last quarter' "
                "baseline (docs/eval_log.md). Chain: " + ("intact." if not problems else "BROKEN.")
            )
            edf = pd.DataFrame(early)
            for col in ("p_up", "p_flat", "p_down"):
                if col in edf:
                    edf[col] = edf[col] * 100
            st.dataframe(
                edf,
                hide_index=True,
                width="stretch",
                alt=f"Latest entry for each of {len(early)} names in the earlier SUE-class log",
                column_config={
                    "p_up": _pct("P(up)"),
                    "p_flat": _pct("P(flat)"),
                    "p_down": _pct("P(down)"),
                },
            )


def main() -> None:
    st.set_page_config(
        page_title="Forward log | Equity research prioritization",
        page_icon=":material/monitoring:",
        layout="wide",
    )
    page = st.navigation([st.Page(forward_log_page, title="Forward log", icon=":material/monitoring:", default=True)])
    page.run()
    st.space("small")
    st.caption(NOT_ADVICE)
    st.caption(
        "Consensus data: Yahoo Finance via yfinance, single source. "
        f"[Source code and evaluation log]({REPO_URL}). This page only reads committed files."
    )


main()
