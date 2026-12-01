"""Page renderers for the dashboard.

Each page is a plain function so ``st.navigation`` can build the menu. Fragments
poll the store every couple of seconds; nothing reloads the whole page.
"""

import asyncio
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Optional

import streamlit as st

from src import health_checks
from src.config import Config
from src.dashboard import data
from src.dashboard.theme import apply_theme, badge
from src.event_store import EventStore
from src.image_capture import cleanup_old_images
from src.notification_dispatcher import NotificationDispatcher

REFRESH_SECONDS = "2s"
DEFAULT_PAGE_SIZE = 50

EVENT_TYPES = ["all", "detection", "image", "analysis", "notification",
               "analysis_skipped"]


def require_access_token() -> bool:
    """Gate the dashboard behind ``DASHBOARD_ACCESS_TOKEN`` when it is set."""
    token = Config.DASHBOARD_ACCESS_TOKEN
    if not token:
        return True
    if st.session_state.get("authenticated"):
        return True

    entered = st.text_input("Access token", type="password")
    if entered:
        if secrets.compare_digest(entered, token):
            st.session_state.authenticated = True
            st.rerun()
        st.error("Invalid token")
    return False


def _store() -> tuple[Optional[EventStore], Optional[str]]:
    store, error = data.open_read_store()
    if error:
        st.warning(
            "The SQLite event store is not readable yet; showing events.json instead. "
            f"Details: {error}")
    return store, error


def _metrics(store: Optional[EventStore]) -> dict[str, Any]:
    if store is None:
        return {}
    day_ago = datetime.now() - timedelta(hours=24)
    tokens = store.token_totals(day_ago)
    return {
        "by_type": store.type_totals(),
        "confirmed": store.count(event_type="detection",
                                 status="person_confirmed"),
        "notifications": store.count(event_type="notification"),
        "notification_failures": store.count(event_type="notification",
                                             status="error"),
        "last_24h": store.count(since=day_ago),
        "errors": store.count(status="error"),
        "tokens": tokens,
        "cost_usd": data.estimate_cost_usd(
            tokens["input_tokens"], tokens["output_tokens"]),
    }


def overview() -> None:
    """KPI row, 24 h activity, latest capture, and provider strip."""
    apply_theme()
    st.title("Overview")
    store, _error = _store()
    metrics = _metrics(store)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Confirmed persons", metrics.get("confirmed", 0))
    col2.metric("Images captured", metrics.get("by_type", {}).get("image", 0))
    col3.metric("Notifications", metrics.get("notifications", 0))
    col4.metric("Events (24 h)", metrics.get("last_24h", 0))

    tokens = metrics.get("tokens") or {}
    token_total = tokens.get("input_tokens", 0) + tokens.get("output_tokens", 0)
    cost = metrics.get("cost_usd") or 0.0
    st.caption(
        f"Vision tokens (24 h): {token_total:,} "
        f"(input {tokens.get('input_tokens', 0):,}, "
        f"output {tokens.get('output_tokens', 0):,})"
        + (f" • estimated cost ${cost:.4f}" if cost else ""))

    if store is not None:
        activity = store.hourly_activity(24)
        st.subheader("Activity (last 24 hours)")
        if activity:
            st.bar_chart({row["bucket"]: row["total"] for row in activity})
        else:
            st.info("No events recorded yet. Start the worker with "
                    "`python -m src.app --with-ui` or `python -m src.app`.")
    else:
        st.info("The event database is not available yet, so charts are empty.")

    left, right = st.columns([2, 1])
    with left:
        st.subheader("Latest capture")
        latest = data.latest_capture_path()
        if latest:
            st.image(latest, caption=os.path.basename(latest),
                     use_container_width=True)
        else:
            st.info("No captures yet.")
    with right:
        st.subheader("Provider")
        st.write(
            f"**Vision:** {Config.VISION_PROVIDER} "
            f"({Config.vision_model_for(Config.VISION_PROVIDER)})")
        st.write(f"**Fallback:** {Config.VISION_FALLBACK_PROVIDER}")
        st.write(f"**Notifications:** {Config.NOTIFICATION_TARGET}")
        last_error = store.last_error() if store is not None else None
        if last_error:
            st.caption("Last problem")
            st.write(data.event_rows([last_error])[0]["Detail"])


def live_events() -> None:
    """Filterable, paged event table updated by a fragment."""
    apply_theme()
    st.title("Live events")
    store, _error = _store()

    with st.container():
        filter_col, search_col, pause_col = st.columns([2, 2, 1])
        with filter_col:
            event_type = st.segmented_control(
                "Type", EVENT_TYPES, default="all",
                format_func=lambda value: value.replace("_", " ").title())
        with search_col:
            search = st.text_input("Search payloads", "")
        with pause_col:
            paused = st.checkbox("Pause", value=False)

    if "event_page" not in st.session_state:
        st.session_state.event_page = 0
    page = st.session_state.event_page
    selected_type = None if event_type in (None, "all") else event_type

    @st.fragment(run_every=None if paused else REFRESH_SECONDS)
    def feed() -> None:
        start = page * DEFAULT_PAGE_SIZE
        if store is not None:
            events = store.recent(
                limit=DEFAULT_PAGE_SIZE, offset=start,
                event_type=selected_type, search=search or None)
        else:
            events = data.load_events(
                store, limit=DEFAULT_PAGE_SIZE,
                event_type=selected_type, search=search or None)
        if not events:
            st.info("No events match the current filters.")
            return
        st.dataframe(data.event_rows(events), hide_index=True,
                     use_container_width=True)
        st.caption(f"Page {page + 1} • showing {len(events)} events")

    feed()

    nav_left, nav_right = st.columns(2)
    with nav_left:
        if st.button("Previous page", disabled=page == 0):
            st.session_state.event_page = max(0, page - 1)
            st.rerun()
    with nav_right:
        if st.button("Next page"):
            st.session_state.event_page = page + 1
            st.rerun()


def detections() -> None:
    """Gallery with thumbnails and a detail dialog."""
    apply_theme()
    st.title("Detections")
    store, _error = _store()
    entries = data.image_entries()

    if not entries:
        st.info("No captures yet. The gallery fills as the worker detects people.")
        return

    only_detected = st.checkbox("Only confirmed detections", value=False)
    visible = [entry for entry in entries if entry["detected"] or not only_detected]

    columns = st.columns(3)
    for index, entry in enumerate(visible):
        with columns[index % 3]:
            st.image(entry["thumbnail"], caption=entry["name"],
                     use_container_width=True)
            st.caption(
                f"{data.format_datetime_friendly(entry['modified'])} • "
                f"{entry['size_kb']} KB"
                + (" • ✅ confirmed" if entry["detected"] else ""))
            if st.button("Details", key=f"details-{entry['name']}"):
                show_detection(entry, store, data.message_for_image(
                    store, entry["path"]))


@st.dialog("Detection")
def show_detection(entry: dict, _store: Optional[EventStore],
                   message: str | None) -> None:
    """Modal detail view for one capture."""
    st.image(entry["path"], use_container_width=True)
    st.write(f"**File:** {entry['name']}")
    st.write(
        f"**Captured:** {data.format_datetime_friendly(entry['modified'])}")
    st.write(f"**Size:** {entry['size_kb']} KB")
    if message:
        st.write(f"**Announcement:** {message}")
    else:
        st.caption("No notification recorded for this capture.")
    st.caption("Provider details are recorded on the analysis events.")


def health() -> None:
    """Dependency health with an explicit run button (no auto probing)."""
    apply_theme()
    st.title("Health")
    st.caption(
        "Checks are opt-in so the page does not probe the network on every rerun.")

    if st.button("Run health checks"):
        st.session_state.health_results = asyncio.run(
            health_checks.run_health_checks())
    results = st.session_state.get("health_results") or {}
    if results:
        for name, healthy in results.items():
            st.markdown(
                f"{badge('detected' if healthy else 'error')} "
                f"**{name.replace('_', ' ').title()}**",
                unsafe_allow_html=True)
    else:
        st.info("No checks have run in this session.")

    store, error = data.open_read_store()
    st.subheader("Event store")
    if store is None:
        st.error(error or "The event store is unavailable.")
    else:
        st.success(f"SQLite store readable: {Config.EVENT_STORE_PATH}")
        last_error = store.last_error()
        if last_error:
            st.write("Last problem:")
            st.dataframe(data.event_rows([last_error]), hide_index=True,
                         use_container_width=True)

    st.subheader("Configuration")
    st.write(f"**Vision provider:** {Config.VISION_PROVIDER} "
             f"({Config.vision_model_for(Config.VISION_PROVIDER)})")
    st.write(f"**Fallback provider:** {Config.VISION_FALLBACK_PROVIDER}")
    st.write(f"**DeepSeek thinking:** {Config.DEEPSEEK_THINKING}")
    st.write(f"**Image detail:** {Config.DEEPSEEK_IMAGE_DETAIL}")

    st.divider()
    st.caption("Send a test announcement (opt-in, speaks on the real devices).")
    if st.checkbox("I want to send a test notification"):
        if st.button("Send test notification"):
            dispatcher = NotificationDispatcher(
                google_device_ip=Config.GOOGLE_DEVICE_IP or "",
                google_device_name=Config.GOOGLE_DEVICE_NAME)
            try:
                ok = asyncio.run(dispatcher.notify(
                    "Dashboard test notification"))
            finally:
                dispatcher.cleanup()
            st.success("Sent" if ok else "Failed — check the logs")


def logs() -> None:
    """Log tail with level filter and download."""
    apply_theme()
    st.title("Logs")
    path = str(data.PROJECT_ROOT / "logs" / "rtsp_processing.log")
    level = st.selectbox("Level", ["all", "INFO", "WARNING", "ERROR"],
                         index=0)
    lines = data.tail_log(
        path, lines=400, level=None if level == "all" else level)
    if not lines:
        st.info(f"No log lines matched ({path}).")
        return
    st.code("\n".join(lines), language="text")
    st.download_button("Download tail", "\n".join(lines),
                       file_name="rtsp_processing_tail.log")


def settings() -> None:
    """Masked configuration and data-handling notes."""
    apply_theme()
    st.title("Settings")
    st.caption(
        "Read-only view. Change values in `.env` and restart the worker.")
    st.dataframe(data.config_rows(), hide_index=True,
                 use_container_width=True)

    st.subheader("Data handling")
    st.markdown(
        "- Frames are sent only to the configured vision provider and its "
        "explicit fallback (`VISION_FALLBACK_PROVIDER`); the default is `none`.\n"
        "- `CAST_AUDIO_SOURCE=local` keeps speech on your network; the default "
        "`google_tts` sends the announcement text to Google Translate TTS.\n"
        "- Local-only setups use `VISION_PROVIDER=ollama` and "
        "`NOTIFICATION_TARGET=local_speaker`.\n"
        "- Set `DASHBOARD_ACCESS_TOKEN` before exposing the dashboard beyond "
        "localhost.")

    st.subheader("Retention")
    st.write(
        f"Events: {Config.EVENTS_RETENTION_DAYS} days / "
        f"{Config.EVENTS_MAX_ROWS:,} rows; images: {Config.MAX_IMAGES} files / "
        f"{Config.MAX_IMAGE_BYTES // (1024 * 1024)} MB.")

    if st.checkbox("I understand this permanently deletes old events and captures"):
        if st.button("Prune now"):
            removed_events = _prune_events()
            removed_files = cleanup_old_images()
            st.success(
                f"Removed {removed_events} events and {removed_files} captures.")


def _prune_events() -> int:
    """Apply event retention once, returning the deleted row count."""
    try:
        store = EventStore(
            Config.EVENT_STORE_PATH,
            retention_days=Config.EVENTS_RETENTION_DAYS,
            max_rows=Config.EVENTS_MAX_ROWS,
        )
    except (sqlite3.Error, OSError):
        return 0
    try:
        return store.prune()
    finally:
        store.close()
