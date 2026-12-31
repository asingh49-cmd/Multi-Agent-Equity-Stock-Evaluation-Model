"""Dashboard shell (SPEC.md section 8). Run from the repository root:
uv run --group dashboard streamlit run dashboard/app.py

Registers the pages and draws the footer every page shares. Each page reads the committed forward-log files and nothing
else: it never calls a vendor or a model and never writes. Every decision about what a number means lives in
``equity_agents.dashboard_data`` and is tested there; colours live in ``.streamlit/config.toml``, not in the pages.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st  # noqa: E402
from shared import REPO_URL, glossary_expander  # noqa: E402

from equity_agents.dashboard_data import NOT_ADVICE  # noqa: E402


def main() -> None:
    st.set_page_config(
        page_title="Equity research prioritization",
        page_icon=":material/query_stats:",
        layout="wide",
    )
    page = st.navigation(
        [
            st.Page("spotlight_page.py", title="Spotlight", icon=":material/flare:", default=True),
            st.Page("performance_page.py", title="Performance", icon=":material/query_stats:", url_path="performance"),
            st.Page("forward_log_page.py", title="Forward log", icon=":material/monitoring:", url_path="forward-log"),
        ]
    )
    page.run()
    st.space("small")
    glossary_expander()
    st.caption(NOT_ADVICE)
    st.caption(
        "Consensus data: Yahoo Finance via yfinance, single source. "
        f"[Source code and evaluation log]({REPO_URL}). These pages only read committed files."
    )


main()
