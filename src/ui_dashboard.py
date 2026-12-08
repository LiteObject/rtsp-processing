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
        page_icon=":material/videocam:",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    brand = os.path.join(PROJECT_ROOT, "assets", "brand.svg")
    if os.path.exists(brand):
        st.logo(brand, size="large")

    if not pages.require_access_token():
        return

    navigation = st.navigation([
        st.Page(pages.overview, title="Overview", icon=":material/dashboard:",
                default=True),
        st.Page(pages.live, title="Live", icon=":material/live_tv:"),
        st.Page(pages.live_events, title="Live events",
                icon=":material/list_alt:"),
        st.Page(pages.detections, title="Detections",
                icon=":material/photo_library:"),
        st.Page(pages.health, title="Health", icon=":material/monitor_heart:"),
        st.Page(pages.logs, title="Logs", icon=":material/description:"),
        st.Page(pages.settings, title="Settings", icon=":material/settings:"),
    ])
    navigation.run()


if __name__ == "__main__":
    main()
