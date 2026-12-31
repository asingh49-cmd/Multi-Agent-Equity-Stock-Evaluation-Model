"""Pieces both dashboard pages use: where the log is, and the status badges. No page logic lives here."""

from __future__ import annotations

import importlib.util
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if importlib.util.find_spec("equity_agents") is None:  # a hosted install may not install the package itself
    sys.path.insert(0, str(ROOT / "src"))

import streamlit as st  # noqa: E402

from equity_agents.dashboard_data import GLOSSARY, StreetView, data_age_text  # noqa: E402

REPO_URL = "https://github.com/asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model"


def log_dir() -> Path:
    """The folder the pages read. EQUITY_FORWARD_LOG_DIR exists so they can be tested against a scratch copy."""
    return Path(os.environ.get("EQUITY_FORWARD_LOG_DIR") or ROOT / "data" / "forward_log")


def spotlight_dir() -> Path:
    """The folder holding the spotlight news file. EQUITY_SPOTLIGHT_DIR exists so tests can use a scratch copy."""
    return Path(os.environ.get("EQUITY_SPOTLIGHT_DIR") or ROOT / "data" / "spotlight")


def performance_dir() -> Path:
    """The folder holding the committed results file. EQUITY_PERFORMANCE_DIR exists so tests can use a scratch copy."""
    return Path(os.environ.get("EQUITY_PERFORMANCE_DIR") or ROOT / "data" / "performance")


def fundamentals_dir() -> Path:
    """The folder holding the committed fundamentals file. EQUITY_FUNDAMENTALS_DIR exists so tests can use a copy."""
    return Path(os.environ.get("EQUITY_FUNDAMENTALS_DIR") or ROOT / "data" / "fundamentals")


def title_row(title: str, icon: str, view: StreetView | None, now: datetime) -> None:
    """The page title with the chain badge and the age of the newest entry beside it."""
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title(title, icon=icon, width="content", anchor=False)
        if view is None or not view.entries:
            return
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


def glossary_expander() -> None:
    """The terms the pages use, in plain words. Drawn once by the app, so it appears under every page."""
    with st.expander("Terms used on this dashboard", icon=":material/menu_book:"):
        # One row per term: a narrow column for the term and a wide one for its meaning. A table lets the browser size
        # the columns, and the meaning column came out narrow with the lines wrapping early. This keeps it wide.
        head_term, head_meaning = st.columns([1, 4])
        head_term.caption("Term")
        head_meaning.caption("Plain meaning")
        for term, meaning in GLOSSARY:
            c_term, c_meaning = st.columns([1, 4], vertical_alignment="top")
            c_term.markdown(f"**{term}**")
            c_meaning.markdown(meaning)
