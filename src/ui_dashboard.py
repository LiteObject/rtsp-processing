"""Streamlit entry point for the RTSP monitoring dashboard.

Run from the project root with ``python -m src.app --ui`` or
``streamlit run src/ui_dashboard.py``. Pages live in :mod:`src.dashboard`.
"""

import os
import sys

import streamlit as st

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.dashboard import pages  # noqa: E402  (path setup must run first)


def main() -> None:
    """Render the multi-page dashboard."""
    st.set_page_config(
        page_title="RTSP Security Monitor",
        page_icon="\U0001F512",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    if not pages.require_access_token():
        return

    navigation = st.navigation([
        st.Page(pages.overview, title="Overview", icon="\U0001F4CA", default=True),
        st.Page(pages.live_events, title="Live events", icon="\U0001F4CB"),
        st.Page(pages.detections, title="Detections", icon="\U0001F5BC"),
        st.Page(pages.health, title="Health", icon="\U0001FA7A"),
        st.Page(pages.logs, title="Logs", icon="\U0001F9FE"),
        st.Page(pages.settings, title="Settings", icon="\u2699"),
    ])
    navigation.run()


if __name__ == "__main__":
    main()
