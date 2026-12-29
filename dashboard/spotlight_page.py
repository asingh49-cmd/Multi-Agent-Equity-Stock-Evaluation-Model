"""Spotlight page (SPEC.md section 8): names reporting soon whose recent surprises against consensus were largest.

Every name, number and sentence here is chosen or written by code from the committed forward log. No model and no
vendor is called, and the page never writes.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st  # noqa: E402
from shared import log_dir, title_row  # noqa: E402

from equity_agents.dashboard_data import SPOTLIGHT_DAYS, load_street, name_rows, spotlight  # noqa: E402
from equity_agents.forward import ForwardLogError  # noqa: E402

ICON = ":material/flare:"


def _names(n: int) -> str:
    return f"{n} name" if n == 1 else f"{n} names"


def _card(c: dict) -> None:
    when = "today" if c["days_to_release"] == 0 else f"in {c['days_to_release']} days"
    with st.card(c["ticker"], icon=":material/trending_up:", caption=f"Reports {c['expected_day']}, {when}"):
        with st.container(horizontal=True):
            st.metric(
                "Average surprise, last 4",
                f"{c['mean_surprise_4']:+.1f}%",
                help="Mean of the last four quarters' surprise against the analyst estimate, each capped at 50%.",
            )
            st.metric(
                "Last quarter",
                f"{c['last_surprise_pct']:+.1f}%",
                help="Surprise against the analyst estimate in the most recent report.",
            )
        st.metric(
            f"Beat the estimate, last {c['of']}",
            f"{c['beats']} of {c['of']}",
            f"{c['pooled_rate']:.0%} pooled across all names",
            delta_color="off",
            delta_arrow="off",
        )
        st.markdown(c["why"])
        st.caption(f"Source: forward-log entry `{c['entry']}`. {c['known_quarters']} quarters of history.")


def spotlight_page() -> None:
    now = datetime.now(UTC)
    try:
        view = load_street(log_dir())
    except ForwardLogError as exc:
        title_row("Spotlight", ICON, None, now)
        st.error(f"The log could not be read: {exc}")
        return
    title_row("Spotlight", ICON, view, now)
    if not view.entries:
        st.info(f"Nothing has been logged yet. Looked in `{log_dir()}`.")
        return
    if view.problems:
        st.error(
            "The hash chain is broken, so the log may have been edited. Do not rely on anything below. "
            + "; ".join(view.problems[:3]),
            title="Log integrity",
        )
    st.markdown(
        "Companies reporting soon whose last few earnings surprises against the analyst estimate were the largest, "
        "in either direction. Past surprises only: the order is the size of the average surprise, not a forecast and "
        "not the model's P(beat)."
    )

    spot = spotlight(name_rows(view.entries, view.grades, now))
    if spot is None:
        st.info("No release is ahead of the log, so there is nothing to spotlight yet.", icon=":material/event_busy:")
        return
    n = len(spot["cards"])
    if spot["widened"]:
        st.info(
            f"Nothing is expected to report in the next {SPOTLIGHT_DAYS} days. This is the first week with releases, "
            f"{spot['first_day']} to {spot['last_day']}: {_names(spot['candidates'])}, showing {n}.",
            icon=":material/date_range:",
        )
    else:
        st.caption(
            f"{_names(spot['candidates'])} expected to report in the next {SPOTLIGHT_DAYS} days; "
            f"showing the {n} with the largest average surprise."
            if spot["candidates"] > n
            else f"{_names(spot['candidates'])} expected to report in the next {SPOTLIGHT_DAYS} days."
        )
    per_row = 3
    for i in range(0, n, per_row):
        for col, card in zip(st.columns(per_row), spot["cards"][i : i + per_row], strict=False):
            with col:
                _card(card)
    st.caption(
        "Surprise is the percentage Yahoo reports for each quarter, capped at 50% in the log so a tiny estimate cannot "
        "dominate. Release dates are expected dates and can move. Every figure is read from the log entry named on "
        "its card; the full table is on the Forward log page."
    )


spotlight_page()
