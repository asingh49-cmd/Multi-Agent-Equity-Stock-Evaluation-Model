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
from shared import fundamentals_dir, log_dir, spotlight_dir, title_row  # noqa: E402

from equity_agents.dashboard_data import (  # noqa: E402
    FUNDAMENTALS_NOTE,
    NEWS_FILE,
    SPOTLIGHT_DAYS,
    fundamentals_rows,
    load_fundamentals,
    load_news,
    load_street,
    md_escape,
    name_rows,
    news_for,
    safe_link,
    spotlight,
)
from equity_agents.forward import ForwardLogError  # noqa: E402

ICON = ":material/flare:"


def _names(n: int) -> str:
    return f"{n} name" if n == 1 else f"{n} names"


def _news(note: dict | None) -> None:
    """The verified news claims for one card, each with its link, date and quote. Nothing is drawn without any."""
    if not note or not note["claims"]:
        return
    st.markdown("**In the news**")
    for c in note["claims"]:
        day = c["published_at"][:10]
        flag = " :orange-badge[:material/flag: Flagged]" if c.get("needs_review") else ""
        st.markdown(f"{md_escape(c['claim'])} [{md_escape(c['domain'])}]({safe_link(c['url'])}), {day}.{flag}")
        with st.expander("Source quote", icon=":material/format_quote:"):
            st.caption(f"\u201c{md_escape(c['quote'])}\u201d")
            if c.get("needs_review"):
                st.caption(
                    "A second check thought this sentence may say more than the quote. "
                    + md_escape((c.get("faithfulness") or {}).get("reason", ""))
                )
            st.caption(f"{md_escape(c['title'])}. Gathered {note['gathered']}.")


def _fundamentals(rows: list[dict]) -> None:
    """The earnings-quality measures for one card, each with the quarter it describes and the day it was filed."""
    if not rows:
        return
    with st.expander("Earnings quality", icon=":material/account_balance:"):
        for r in rows:
            head, value = st.columns([3, 2], vertical_alignment="center")
            head.markdown(f"**{r['measure']}**", help=r["meaning"])
            value.markdown(f"**{r['value']}**")
            st.caption(f"Quarter ended {r['quarter']}, public {r['public']}.")
        st.caption(FUNDAMENTALS_NOTE)


def _card(c: dict, note: dict | None = None, fundamentals: list[dict] | None = None) -> None:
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
        _news(note)
        _fundamentals(fundamentals or [])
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
    news = load_news(spotlight_dir() / NEWS_FILE)
    fundamentals = load_fundamentals(fundamentals_dir() / "latest.json")
    per_row = 3
    for i in range(0, n, per_row):
        for col, card in zip(st.columns(per_row), spot["cards"][i : i + per_row], strict=False):
            with col:
                _card(card, news_for(news, card["ticker"], now), fundamentals_rows(fundamentals, card["ticker"]))
    st.caption(
        "Surprise is the percentage Yahoo reports for each quarter, capped at 50% in the log so a tiny estimate cannot "
        "dominate. In a quarter with a one-off item, Yahoo's reported figure can be the GAAP number while its estimate "
        "is an adjusted one, which makes a surprise look larger or smaller than it was. Release dates are expected "
        "dates and can move. Every figure is read from the log entry named on its card; the full table is on the "
        "Forward log page."
    )


spotlight_page()
