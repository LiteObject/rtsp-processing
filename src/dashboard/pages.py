"""Page renderers for the dashboard.

Each page is a plain function so ``st.navigation`` can build the menu. Fragments
poll the store every couple of seconds; nothing reloads the whole page.

The layout follows the Atlas design language: a monospace eyebrow above every
heading, KPI cards, thin rules, and a pipeline strip that shows the capture →
detect → analyse → announce path.
"""

import asyncio
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Optional

import altair as alt
import streamlit as st

from src import health_checks
from src.config import Config
from src.dashboard import data
from src.dashboard.theme import (
    apply_theme,
    badge,
    facts,
    kpi_row,
    page_header,
    pipeline_strip,
    section_header,
)
from src.event_store import EventStore
from src.image_capture import cleanup_old_images
from src.notification_dispatcher import NotificationDispatcher

REFRESH_SECONDS = "2s"
DEFAULT_PAGE_SIZE = 50

EVENT_TYPES = ["all", "detection", "image", "analysis", "notification",
               "analysis_skipped"]

ATLAS_BLUE = "#2588ae"
ATLAS_MUTED = "#326b89"
ATLAS_GOLD = "#84b8cb"

EVENT_COLUMNS = {
    "Time": st.column_config.TextColumn("Time", width="medium"),
    "Type": st.column_config.TextColumn("Type", width="small"),
    "Status": st.column_config.TextColumn("Status", width="medium"),
    "Detail": st.column_config.TextColumn("Detail", width="large"),
    "Frame": st.column_config.TextColumn("Frame", width="small"),
}


def require_access_token() -> bool:
    """Gate the dashboard behind ``DASHBOARD_ACCESS_TOKEN`` when it is set."""
    apply_theme()
    token = Config.DASHBOARD_ACCESS_TOKEN
    if not token:
        return True
    if st.session_state.get("authenticated"):
        return True

    st.markdown('<p class="atlas-eyebrow">ACCESS / DASHBOARD</p>',
                unsafe_allow_html=True)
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


def _pipeline_stages(metrics: dict[str, Any]) -> list[dict[str, str]]:
    """Describe capture → detect → analyse → announce from stored signals."""
    by_type = metrics.get("by_type", {})
    images = by_type.get("image", 0)
    notifications = metrics.get("notifications", 0)
    failures = metrics.get("notification_failures", 0)
    rtsp = Config.RTSP_URL
    target = Config.NOTIFICATION_TARGET
    vision = (f"{Config.VISION_PROVIDER} · "
              f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}")
    return [
        {
            "index": "01",
            "name": "Camera",
            "state": "ok" if rtsp else "error",
            "note": data.mask_value("RTSP_URL", rtsp) if rtsp else "RTSP_URL not set",
        },
        {
            "index": "02",
            "name": "Detector",
            "state": "ok" if images else "muted",
            "note": f"YOLO · {images:,} captures" if images else "YOLO · no captures yet",
        },
        {
            "index": "03",
            "name": "Vision",
            "state": "ok" if Config.VISION_PROVIDER else "error",
            "note": vision,
        },
        {
            "index": "04",
            "name": "Announce",
            "state": ("warn" if failures
                      else "ok" if notifications else "muted"),
            "note": (f"{target} · {notifications:,} sent · {failures:,} failed"
                     if notifications or failures else f"{target} · none yet"),
        },
    ]


def _activity_chart(activity: list[dict[str, Any]]) -> alt.Chart:
    """24 hour event bars in the Atlas palette, with empty hours filled in."""
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    counts = {row["bucket"]: row["total"] for row in activity}
    rows = []
    for offset in range(23, -1, -1):
        hour = now - timedelta(hours=offset)
        rows.append({
            "hour": hour.isoformat(),
            "events": counts.get(hour.strftime("%Y-%m-%dT%H"), 0),
        })
    return (
        alt.Chart(alt.Data(values=rows))
        .mark_bar(color=ATLAS_BLUE, cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
        .encode(
            x=alt.X("hour:T", title=None, axis=alt.Axis(
                format="%H:%M", labelColor=ATLAS_MUTED, labelFontSize=11,
                labelFont="Consolas, monospace", grid=False, tickSize=0,
                domainColor=ATLAS_GOLD)),
            y=alt.Y("events:Q", title=None, axis=alt.Axis(
                labelColor=ATLAS_MUTED, labelFontSize=11,
                labelFont="Consolas, monospace", grid=True,
                gridColor="rgba(24, 86, 121, 0.12)", domain=False, ticks=False)),
            tooltip=[
                alt.Tooltip("hour:T", title="Hour", format="%b %d, %H:00"),
                alt.Tooltip("events:Q", title="Events"),
            ],
        )
        .properties(height=230)
        .configure_view(stroke=None)
        .configure(background="transparent")
    )


def overview() -> None:
    """KPI row, pipeline strip, 24 h activity, latest capture, and provider."""
    apply_theme()
    store, _error = _store()
    metrics = _metrics(store)
    page_header(
        "Overview",
        "MONITOR / LAST 24 HOURS",
        "Capture, analysis, and announcement state from the event store.",
    )

    by_type = metrics.get("by_type", {})
    notifications = metrics.get("notifications", 0)
    failures = metrics.get("notification_failures", 0)
    kpi_row([
        ("Confirmed persons", f"{metrics.get('confirmed', 0):,}", "all time"),
        ("Images captured", f"{by_type.get('image', 0):,}", "all time"),
        ("Notifications", f"{notifications:,}",
         f"all time · {failures:,} failed" if failures else "all time"),
        ("Events", f"{metrics.get('last_24h', 0):,}", "last 24 h"),
    ])

    tokens = metrics.get("tokens") or {}
    token_total = tokens.get("input_tokens", 0) + tokens.get("output_tokens", 0)
    cost = metrics.get("cost_usd") or 0.0
    st.caption(
        f"Vision tokens (24 h): {token_total:,} "
        f"(input {tokens.get('input_tokens', 0):,}, "
        f"output {tokens.get('output_tokens', 0):,})"
        + (f" • estimated cost ${cost:.4f}" if cost else ""))

    section_header("Pipeline", "LAST KNOWN STATE")
    pipeline_strip(_pipeline_stages(metrics))
    st.caption(
        "Signals come from configuration and stored event counts, not live "
        "probes. Run Health for checks.")

    section_header("Activity", "LAST 24 HOURS")
    if store is not None:
        activity = store.hourly_activity(24)
        if activity:
            st.altair_chart(_activity_chart(activity),
                            use_container_width=True)
        else:
            st.info("No events recorded yet. Start the worker with "
                    "`python -m src.app --with-ui` or `python -m src.app`.")
    else:
        st.info("The event database is not available yet, so charts are empty.")

    last_error = store.last_error() if store is not None else None
    left, right = st.columns([2, 1], gap="large")
    with left:
        section_header("Latest capture", "NEWEST")
        latest = data.latest_capture_path()
        if latest:
            st.image(latest, caption=os.path.basename(latest),
                     use_container_width=True)
        else:
            st.info("No captures yet.")
    with right:
        section_header("Provider", "EFFECTIVE CONFIG")
        facts([
            ("Vision", f"{Config.VISION_PROVIDER} · "
                       f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}"),
            ("Fallback", Config.VISION_FALLBACK_PROVIDER),
            ("Notify", Config.NOTIFICATION_TARGET),
            ("Audio", Config.CAST_AUDIO_SOURCE),
        ])
        if last_error:
            detail = data.redact_secrets(
                data.event_rows([last_error])[0]["Detail"] or "No detail recorded")
            st.markdown(
                '<p class="atlas-eyebrow atlas-eyebrow--spaced">LAST PROBLEM</p>',
                unsafe_allow_html=True)
            st.caption(detail[:180] + ("…" if len(detail) > 180 else ""))
            with st.expander("Full error"):
                st.code(data.redact_secrets(json.dumps(
                    last_error.get("data", {}), indent=2, default=str)),
                    language="text")


def live_events() -> None:
    """Filterable, paged event table updated by a fragment."""
    apply_theme()
    page_header(
        "Live events",
        "AUTO-REFRESH 2 S / SQLITE",
        "Filters, search, and paging run against the SQLite event store.",
    )
    store, _error = _store()

    with st.container(border=True):
        filter_col, search_col, pause_col = st.columns(
            [2, 2, 1], vertical_alignment="bottom")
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
                     use_container_width=True, column_config=EVENT_COLUMNS)
        st.caption(f"Page {page + 1} • showing {len(events)} events")

    feed()

    nav_left, nav_right, _spacer = st.columns([1, 1, 4], gap="small")
    with nav_left:
        if st.button("Previous page", disabled=page == 0,
                     use_container_width=True):
            st.session_state.event_page = max(0, page - 1)
            st.rerun()
    with nav_right:
        if st.button("Next page", use_container_width=True):
            st.session_state.event_page = page + 1
            st.rerun()


def detections() -> None:
    """Gallery with thumbnails and a detail dialog."""
    apply_theme()
    store, _error = _store()
    entries = data.image_entries()
    confirmed = sum(1 for entry in entries if entry["detected"])
    page_header(
        "Detections",
        "CAPTURES / LAST 60",
        f"{len(entries)} captures · {confirmed} confirmed by the vision model.",
    )

    if not entries:
        st.info("No captures yet. The gallery fills as the worker detects people.")
        return

    only_detected = st.checkbox("Only confirmed detections", value=False)
    visible = [entry for entry in entries if entry["detected"] or not only_detected]

    columns = st.columns(3, gap="medium")
    for index, entry in enumerate(visible):
        with columns[index % 3]:
            st.image(entry["thumbnail"], caption=entry["name"],
                     use_container_width=True)
            st.caption(
                f"{data.format_datetime_friendly(entry['modified'])} • "
                f"{entry['size_kb']} KB"
                + (" • ✅ confirmed" if entry["detected"] else ""))
            if st.button("Details", key=f"details-{entry['name']}",
                         use_container_width=True):
                show_detection(entry, store, data.message_for_image(
                    store, entry["path"]))


@st.dialog("Detection")
def show_detection(entry: dict, _store: Optional[EventStore],
                   message: str | None) -> None:
    """Modal detail view for one capture."""
    st.image(entry["path"], use_container_width=True)
    facts([
        ("File", entry["name"]),
        ("Captured", data.format_datetime_friendly(entry["modified"])),
        ("Size", f"{entry['size_kb']} KB"),
    ])
    if message:
        st.markdown('<p class="atlas-eyebrow atlas-eyebrow--spaced">ANNOUNCEMENT</p>',
                    unsafe_allow_html=True)
        st.write(message)
    else:
        st.caption("No notification recorded for this capture.")
    st.caption("Provider details are recorded on the analysis events.")


def health() -> None:
    """Dependency health with an explicit run button (no auto probing)."""
    apply_theme()
    page_header(
        "Health",
        "SYSTEM / DEPENDENCIES",
        "Checks are opt-in so the page does not probe the network on every rerun.",
    )

    if st.button("Run health checks"):
        st.session_state.health_results = asyncio.run(
            health_checks.run_health_checks())
    results = st.session_state.get("health_results") or {}
    if results:
        for name, healthy in results.items():
            st.markdown(
                f"{badge('healthy' if healthy else 'unhealthy')} "
                f"**{name.replace('_', ' ').title()}**",
                unsafe_allow_html=True)
    else:
        st.info("No checks have run in this session.")

    store, error = data.open_read_store()
    section_header("Event store", "SQLITE WAL")
    if store is None:
        st.error(error or "The event store is unavailable.")
    else:
        st.success(f"SQLite store readable: {Config.EVENT_STORE_PATH}")
        last_error = store.last_error()
        if last_error:
            st.markdown(
                '<p class="atlas-eyebrow atlas-eyebrow--spaced">LAST PROBLEM</p>',
                unsafe_allow_html=True)
            st.dataframe(data.event_rows([last_error]), hide_index=True,
                         use_container_width=True, column_config=EVENT_COLUMNS)

    section_header("Configuration", "EFFECTIVE")
    facts([
        ("Vision", f"{Config.VISION_PROVIDER} · "
                   f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}"),
        ("Fallback", Config.VISION_FALLBACK_PROVIDER),
        ("Thinking", Config.DEEPSEEK_THINKING),
        ("Image detail", Config.DEEPSEEK_IMAGE_DETAIL),
    ])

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
    page_header(
        "Logs",
        "DIAGNOSTICS / LAST 400 LINES",
        "Last 400 matching lines from logs/rtsp_processing.log.",
    )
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
    page_header(
        "Settings",
        "CONFIG / READ ONLY",
        "Change values in .env and restart the worker.",
    )
    st.dataframe(data.config_rows(), hide_index=True,
                 use_container_width=True)

    section_header("Data handling", "PRIVACY")
    st.markdown(
        "- Frames are sent only to the configured vision provider and its "
        "explicit fallback (`VISION_FALLBACK_PROVIDER`); the default is `none`.\n"
        "- `CAST_AUDIO_SOURCE=local` keeps speech on your network; the default "
        "`google_tts` sends the announcement text to Google Translate TTS.\n"
        "- Local-only setups use `VISION_PROVIDER=ollama` and "
        "`NOTIFICATION_TARGET=local_speaker`.\n"
        "- Set `DASHBOARD_ACCESS_TOKEN` before exposing the dashboard beyond "
        "localhost.")

    section_header("Retention", "LIMITS")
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

