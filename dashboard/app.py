"""Dashboard (SPEC.md section 8). Run: uv run --group dashboard streamlit run dashboard/app.py

Reads the committed forward-log files and nothing else. It never calls a vendor or a model and never writes. Every
decision about what a number means lives in ``equity_agents.dashboard_data`` and is tested there.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from equity_agents.dashboard_data import (
    BEAT_DEFINITION,
    NOT_ADVICE,
    STATE_AWAITING,
    STATE_GRADED,
    STATE_SKIPPED,
    STATES,
    data_age_text,
    earlier_log_rows,
    load_street,
    name_history,
    name_rows,
)
from equity_agents.forward import ForwardLogError

# The folder the page reads. EQUITY_FORWARD_LOG_DIR exists so the page can be tested against a scratch copy.
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "forward_log"
LOG_DIR = Path(os.environ.get("EQUITY_FORWARD_LOG_DIR") or DEFAULT_DIR)

PERCENT = st.column_config.NumberColumn  # shorthand for the percent columns below


def _pct(label: str, help: str | None = None):
    return PERCENT(label, format="%.1f%%", help=help)


def forward_log_page() -> None:
    st.title("Forward log")
    st.caption(
        "Scores written before earnings releases, in a hash-chained file that cannot be edited without being detected. "
        "Graded only after the release has happened."
    )
    now = datetime.now(UTC)
    try:
        view = load_street(LOG_DIR)
    except ForwardLogError as exc:
        st.error(f"The log could not be read: {exc}")
        return
    if not view.entries:
        st.info(f"Nothing has been logged yet. Looked in `{LOG_DIR}`.")
        return

    rep = view.report
    c1, c2, c3, c4 = st.columns(4)
    if view.problems:
        c1.metric("Chain", "BROKEN")
    else:
        c1.metric("Chain", "intact")
    c2.metric("Names scored", rep["names_logged"], help=f"{rep['entries']} entries written in all")
    c3.metric("Releases graded", rep["releases_graded"])
    c4.metric("Last logged", data_age_text(view.last_logged_at, now))
    if view.problems:
        st.error(
            "The hash chain is broken, so the log may have been edited. Do not rely on anything below. "
            + "; ".join(view.problems[:3])
        )
    st.warning(rep["reading"])
    st.caption(BEAT_DEFINITION)

    rows = name_rows(view.entries, view.grades, now)
    df = pd.DataFrame(rows)

    st.subheader("Names")
    st.caption(
        "Ordered by expected release date. Not ranked: click a column header to sort if you want to, but the page "
        "does not treat a higher P(beat) as a better pick."
    )
    shown = st.multiselect("States", STATES, default=[s for s in STATES if s != STATE_SKIPPED])
    table = df[df["state"].isin(shown)].copy()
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
        column_config={
            "ticker": "Ticker",
            "expected_day": "Expected release",
            "days_to_release": "Days to release",
            "state": "State",
            "p_beat": _pct(
                "Model P(beat)", "Fixed model. Read 'Releases graded' above for how much evidence is behind it."
            ),
            "own_rate_recent_8": _pct("Own beat rate, last 8", "The bar the model has to beat."),
            "own_rate_all": _pct("Own beat rate, all"),
            "pooled_rate": _pct("Pooled beat rate"),
            "last_quarter_beat": "Beat last quarter",
            "known_quarters": "Quarters known",
            "data_age_days": "Data age (days)",
            "revised_history": "Written after a history revision",
            "skipped_reason": "Why not scored",
        },
    )
    n_skipped = int((df["state"] == STATE_SKIPPED).sum())
    if n_skipped:
        st.caption(
            f"{n_skipped} name(s) not scored: "
            + "; ".join(f"{k} ({v})" for k, v in sorted(view.skipped_reasons.items()))
            + ". Tick 'not scored' above to list them."
        )
    waiting = int((df["state"] == STATE_AWAITING).sum())
    if waiting:
        st.caption(f"{waiting} release(s) have happened and are waiting for the next grading run.")

    st.subheader("One name")
    tickers = sorted(df["ticker"])
    pick = st.selectbox("Company", tickers, index=None, placeholder="Choose a ticker")
    if pick:
        hist = pd.DataFrame(name_history(view.entries, pick))
        for col in ("p_beat", "own_rate_recent_8"):
            if col in hist:
                hist[col] = hist[col] * 100
        st.dataframe(
            hist,
            hide_index=True,
            width="stretch",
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
            st.caption("This release has been graded; the result is in the grades file and counted in the header.")

    with st.expander("Earlier log: SUE-class model"):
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
                column_config={
                    "p_up": _pct("P(up)"),
                    "p_flat": _pct("P(flat)"),
                    "p_down": _pct("P(down)"),
                },
            )


def main() -> None:
    st.set_page_config(page_title="Equity research prioritization", layout="wide")
    page = st.navigation([st.Page(forward_log_page, title="Forward log", default=True)])
    page.run()
    st.divider()
    st.caption(NOT_ADVICE)


main()
