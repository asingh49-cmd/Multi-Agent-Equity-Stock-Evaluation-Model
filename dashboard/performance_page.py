"""Performance page (SPEC.md section 8): what the backtests show, with n, a baseline and an interval on every row, and
how far the forward test is from a first reading.

Reads the committed forward log and ``data/performance/results.json`` (copied from the saved experiment reports by
``python -m equity_agents performance build``) and nothing else. It never calls a vendor or a model and never writes.
What each number means is decided in ``equity_agents.dashboard_data`` and tested there.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402
from shared import REPO_URL, log_dir, performance_dir, title_row  # noqa: E402

from equity_agents.dashboard_data import (  # noqa: E402
    PERFORMANCE_FILE,
    PERFORMANCE_HELP,
    evidence_progress,
    load_performance,
    load_street,
    performance_rows,
)
from equity_agents.forward import ForwardLogError  # noqa: E402

COLUMNS = {
    "comparison": "Comparison",
    "estimate": "Difference",
    "interval": "Interval",
    "n": "Based on",
    "quarters": "Quarters",
    "result": "Result",
    "what": "What it measures",
}


def _how_to_read() -> None:
    with st.expander("How to read this page", icon=":material/help:"):
        st.markdown(
            f"""
**What a row is.** One comparison between a model and a simple baseline it has to do better than, scored on the same
releases. Every row shows how many releases it rests on, how many calendar quarters those span, and an interval.

**How a result is decided.** The interval comes from resampling whole calendar quarters, because releases in the same
quarter share market conditions. "Beats the baseline" means the whole interval is above zero, "worse" means it is
entirely below, and anything else is "not distinguishable". The rule and every setting were fixed before any result was
seen, and the number of things tried is stated in the evaluation log.

**These are backtests.** The consensus history was fetched after the events and comes from one source (Yahoo Finance),
so a backtest is weaker evidence than the forward test below, which records each score before the release exists.
Nothing on this page is a forecast or a recommendation.

Every experiment, its design and its limits are in the evaluation log in the [repository]({REPO_URL}).
"""
        )


def _forward_test(view) -> None:
    st.subheader("Forward test", anchor=False)
    if view is None or not view.entries:
        st.caption("Nothing has been logged yet.")
        return
    rep = view.report
    prog = evidence_progress(rep)
    left, right = st.columns([2, 3])
    with left.card("Evidence so far", icon=":material/science:", caption="What a first reading needs"):
        st.progress(prog["graded_share"], text=f"{prog['graded']} of {prog['graded_needed']} graded releases")
        st.progress(prog["quarters_share"], text=f"{prog['quarters']} of {prog['quarters_needed']} quarters spanned")
    with right:
        st.markdown(
            f"{rep['names_logged']} names have been scored in the log, each before its release. "
            "Results will be added here as releases are graded."
        )
        if prog["ready"]:
            st.info(rep["reading"], title="Forward-test reading", icon=":material/insights:")
        else:
            st.warning(rep["reading"], title="Too early to read", icon=":material/hourglass_empty:")


def _section(section: dict) -> None:
    st.markdown(f"**{section['title']}**")
    st.caption(section["scope"])
    cc = st.column_config
    config = {key: cc.TextColumn(label, help=PERFORMANCE_HELP[key]) for key, label in COLUMNS.items()}
    config["quarters"] = cc.NumberColumn(COLUMNS["quarters"], help=PERFORMANCE_HELP["quarters"])
    st.dataframe(
        pd.DataFrame(performance_rows(section)),
        hide_index=True,
        column_config=config,
        width="stretch",
    )
    for note in section["notes"]:
        st.caption(note)


def performance_page() -> None:
    now = datetime.now(UTC)
    try:
        view = load_street(log_dir())
    except ForwardLogError:
        view = None
    title_row("Performance", ":material/query_stats:", view, now)
    st.markdown("What the backtests show, with the size of the sample and a baseline on every row.")
    _how_to_read()
    _forward_test(view)

    results = load_performance(performance_dir() / PERFORMANCE_FILE)
    if results is None:
        st.info(
            "The results file is missing or unreadable, so no backtest results are shown. "
            "It is built by `python -m equity_agents performance build`.",
            icon=":material/draft:",
        )
        return
    st.subheader("Backtests", anchor=False)
    st.info(
        "Reconstructed from data fetched after the events, so weaker evidence than the forward test above.",
        icon=":material/history:",
    )
    for group in results["groups"]:
        if group["id"] == "earlier":
            with st.expander(group["title"], icon=":material/archive:"):
                for section in group["sections"]:
                    _section(section)
        else:
            st.markdown(f"#### {group['title']}")
            for section in group["sections"]:
                _section(section)
    st.caption(
        f"Copied from the saved experiment reports on {results['built_at'][:10]}; nothing was recomputed. "
        "The reports' SHA-256 hashes are in `data/performance/results.json`."
    )


performance_page()
