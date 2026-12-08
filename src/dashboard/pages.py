"""Page renderers for the dashboard.

Each page is a plain function so ``st.navigation`` can build the menu. Fragments
poll the store every couple of seconds; nothing reloads the whole page.

The layout follows the Atlas design language: a monospace eyebrow above every
heading, KPI cards, thin rules, and a pipeline strip that shows the capture →
detect → analyse → announce path.
"""

import asyncio
import csv
import html
import io
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any, Optional

import altair as alt
import streamlit as st

from src import health_checks, runtime_settings
from src.config import Config
from src.dashboard import data
from src.dashboard import live as live_preview
from src.dashboard.theme import (
    apply_theme,
    badge,
    event_table,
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


def _camera_options(store: Optional[EventStore]) -> list[str]:
    """Return the camera filter choices: stored names, else configured ones."""
    names: list[str] = []
    if store is not None:
        try:
            names = store.cameras()
        except sqlite3.Error:
            names = []
    if not names:
        try:
            names = [camera.name for camera in Config.camera_sources()]
        except ValueError:
            names = []
    return ["all"] + names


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
    try:
        cameras = Config.camera_sources()
    except ValueError:
        cameras = []
    if cameras:
        camera_note = (data.camera_summary() if len(cameras) == 1
                       else ", ".join(camera.name for camera in cameras))
    else:
        camera_note = "no cameras configured"
    target = Config.NOTIFICATION_TARGET
    muted = not runtime_settings.notifications_enabled()
    vision = (f"{Config.VISION_PROVIDER} · "
              f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}")
    return [
        {
            "index": "01",
            "name": "Camera",
            "state": "ok" if cameras else "error",
            "note": camera_note,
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
                      else "muted" if muted
                      else "ok" if notifications else "muted"),
            "note": ("muted in Settings" if muted
                     else f"{target} · {notifications:,} sent · {failures:,} failed"
                     if notifications or failures else f"{target} · none yet"),
        },
    ]


def _activity_chart(activity: list[dict[str, Any]]) -> alt.Chart:
    """24 hour event bars in the Atlas palette, with empty hours filled in."""
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    counts = {(row["bucket"], row.get("camera") or ""): row["total"]
              for row in activity}
    labels = sorted({row.get("camera") or "" for row in activity})
    rows = []
    for offset in range(23, -1, -1):
        hour = now - timedelta(hours=offset)
        bucket = hour.strftime("%Y-%m-%dT%H")
        for label in labels:
            rows.append({
                "hour": hour.isoformat(),
                "events": counts.get((bucket, label), 0),
                "camera": label or "unknown",
            })
    encoding: dict[str, Any] = {
        "x": alt.X("hour:T", title=None, axis=alt.Axis(
            format="%H:%M", labelColor=ATLAS_MUTED, labelFontSize=11,
            labelFont="Consolas, monospace", grid=False, tickSize=0,
            domainColor=ATLAS_GOLD)),
        "y": alt.Y("events:Q", title=None, axis=alt.Axis(
            labelColor=ATLAS_MUTED, labelFontSize=11,
            labelFont="Consolas, monospace", grid=True,
            gridColor="rgba(24, 86, 121, 0.12)", domain=False, ticks=False)),
        "tooltip": [
            alt.Tooltip("hour:T", title="Hour", format="%b %d, %H:00"),
            alt.Tooltip("camera:N", title="Camera"),
            alt.Tooltip("events:Q", title="Events"),
        ],
    }
    if len(labels) > 1:
        encoding["color"] = alt.Color(
            "camera:N", title=None,
            scale=alt.Scale(range=[ATLAS_BLUE, ATLAS_GOLD, "#185679", "#84b8cb"]))
    mark_options: dict[str, Any] = {
        "cornerRadiusTopLeft": 2, "cornerRadiusTopRight": 2}
    if len(labels) <= 1:
        mark_options["color"] = ATLAS_BLUE
    return (
        alt.Chart(alt.Data(values=rows))
        .mark_bar(**mark_options)
        .encode(**encoding)
        .properties(height=230)
        .configure_view(stroke=None)
        .configure(background="transparent")
    )


def _capture_tile(entry: dict, store: Optional[EventStore], meta: str,
                  caption: Optional[str] = None) -> None:
    """One capture card; clicking anywhere on it opens the detail dialog."""
    with st.container(key=f"capture-tile-{entry['name']}"):
        st.image(entry["thumbnail"], caption=caption,
                 use_container_width=True)
        st.markdown(f'<p class="atlas-capture-meta">{meta}</p>',
                    unsafe_allow_html=True)
        if st.button(f"View details for {entry['name']}",
                     key=f"open-capture-{entry['name']}"):
            show_capture(entry, store)


def _recent_confirmed(store: Optional[EventStore]) -> None:
    """Render the newest confirmed captures as clickable tiles."""
    entries = data.recent_confirmed_entries(limit=3)
    if not entries:
        st.info("No confirmed captures yet. Frames appear here as soon as the "
                "vision model confirms a person.")
        return
    columns = st.columns(len(entries), gap="medium")
    for column, entry in zip(columns, entries, strict=True):
        with column:
            captured = data.format_datetime_friendly(
                entry["modified"], include_seconds=False)
            _capture_tile(entry, store, f"{captured}<br>✅ confirmed")
    st.caption("Click a capture to open the full frame with its metadata "
               "and analysis details.")


def overview() -> None:
    """Recent confirmed captures, KPIs, pipeline, and 24 h activity."""
    apply_theme()
    store, _error = _store()
    metrics = _metrics(store)
    page_header(
        "Overview",
        "MONITOR / LAST 24 HOURS",
        "Capture, analysis, and announcement state from the event store.",
    )

    section_header("Recent confirmed", "CAPTURES / LAST THREE")
    _recent_confirmed(store)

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
        activity = store.hourly_activity_by_camera(24)
        if activity:
            st.altair_chart(_activity_chart(activity),
                            use_container_width=True)
            camera_totals = store.camera_type_totals(
                datetime.now() - timedelta(hours=24))
            if camera_totals and (len(camera_totals) > 1
                                  or "unknown" not in camera_totals):
                summary = " · ".join(
                    f"{name}: {totals.get('image', 0)} captures, "
                    f"{totals.get('notification', 0)} announcements"
                    for name, totals in sorted(camera_totals.items()))
                st.caption(f"Per camera (24 h): {summary}")
        else:
            st.info("No events recorded yet. Start the worker with "
                    "`python -m src.app --with-ui` or `python -m src.app`.")
    else:
        st.info("The event database is not available yet, so charts are empty.")


def _preview_panel(name: str, reader: Any, src: str) -> None:
    """Render one camera's status and MJPEG image."""
    stats = reader.stats() if reader is not None else {}
    connected = bool(stats.get("connected"))
    if connected:
        state = "healthy"
    elif not stats.get("frames_read"):
        state = "connecting"
    else:
        state = "unhealthy"
    st.markdown(
        f'<p class="atlas-eyebrow">{html.escape(name)}</p>'
        f'{badge(state)}',
        unsafe_allow_html=True,
    )
    # Always embed the stream: the endpoint waits for frames, so the image
    # starts on its own when a camera connects or reconnects.
    st.markdown(
        f'<img class="rtsp-preview" alt="Live preview of {html.escape(name)}" '
        f'src="{html.escape(src, quote=True)}">',
        unsafe_allow_html=True,
    )
    state = ("Streaming; the image updates by itself."
             if connected else
             "Waiting for frames; the image starts when the camera responds.")
    st.caption(f"{state} {stats.get('frames_read', 0):,} frames received.")
    if stats.get("last_error"):
        st.caption(f"Last error: {stats['last_error']}")


def _wait_for_frames(readers: dict[str, Any], timeout: float = 2.0) -> None:
    """Give new readers a moment so the first status render is accurate."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(reader.stats().get("connected")
               for reader in readers.values()):
            return
        time.sleep(0.1)


def live() -> None:
    """Live MJPEG previews for every configured camera."""
    apply_theme()
    page_header(
        "Live",
        "CAMERAS / LIVE PREVIEW",
        "The dashboard reads each camera directly and streams the newest "
        "frame to this page; the capture worker keeps its own readers.",
    )
    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        st.error(f"Camera configuration is invalid: {exc}")
        return
    if not cameras:
        st.info("No cameras configured. Set CAMERAS in .env and restart "
                "the dashboard.")
        return

    preview = live_preview.get_hub()
    st.session_state.setdefault("live_preview_enabled", True)
    enabled = st.toggle(
        "Live preview",
        key="live_preview_enabled",
        help="Turning this off releases the dashboard's camera connections.",
    )
    if not enabled:
        preview.stop()
        st.info("Preview is off. Turn the switch on to reconnect the cameras.")
        return

    readers = preview.ensure(cameras)
    _wait_for_frames(readers)
    origin = live_preview.origin_from_host(
        live_preview.request_host(), preview.port)
    columns = st.columns(min(2, len(cameras)), gap="medium")
    for index, camera in enumerate(cameras):
        with columns[index % len(columns)]:
            _preview_panel(camera.name, readers.get(camera.name),
                           preview.stream_url(origin, camera.name))

    st.caption(
        "Previews run in the dashboard process and release their connections "
        "shortly after the page is closed. With the capture worker running, "
        "each camera serves two connections: one for detection and one for "
        "this page.")
    st.button("Refresh stream status")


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
        event_type = st.segmented_control(
            "Type", EVENT_TYPES, default="all",
            format_func=lambda value: value.replace("_", " ").title())
        camera_col, search_col, pause_col, _spacer = st.columns(
            [1.6, 3, 1, 1], vertical_alignment="bottom")
        with camera_col:
            camera_choice = st.selectbox(
                "Camera", _camera_options(store),
                format_func=lambda value: value.replace("_", " ").title())
        with search_col:
            search = st.text_input("Search payloads", "")
        with pause_col:
            paused = st.checkbox("Pause", value=False)

    if "event_page" not in st.session_state:
        st.session_state.event_page = 0
    page = st.session_state.event_page
    selected_type = None if event_type in (None, "all") else event_type
    selected_camera = None if camera_choice in (None, "all") else camera_choice

    @st.fragment(run_every=None if paused else REFRESH_SECONDS)
    def feed() -> None:
        start = page * DEFAULT_PAGE_SIZE
        if store is not None:
            events = store.recent(
                limit=DEFAULT_PAGE_SIZE, offset=start,
                event_type=selected_type, search=search or None,
                camera=selected_camera)
        else:
            events = data.load_events(
                store, limit=DEFAULT_PAGE_SIZE,
                event_type=selected_type, search=search or None,
                camera=selected_camera)
        if not events:
            st.info("No events match the current filters.")
            return
        rows = data.event_table_rows(events)
        table: Any = st.dataframe(
            rows,
            key="live-event-table",
            hide_index=True,
            use_container_width=True,
            on_select="rerun",
            selection_mode="single-row",
            column_config={
                "Time": st.column_config.TextColumn("Time", width="medium"),
                "Type": st.column_config.TextColumn("Type", width="small"),
                "Icon": st.column_config.ImageColumn("", width="small"),
                "Status": st.column_config.TextColumn("Status", width="medium"),
                "Camera": st.column_config.TextColumn("Camera", width="small"),
                "Detail": st.column_config.TextColumn("Detail", width="large"),
                "Frame": st.column_config.TextColumn("Frame", width="medium"),
            },
        )
        selection = table.selection.rows
        if selection and selection[0] < len(events):
            event = events[selection[0]]
            signature = (page, event.get("id"))
            if st.session_state.get("live_event_opened") != signature:
                st.session_state.live_event_opened = signature
                show_event(event, store)
        else:
            st.session_state.live_event_opened = None
        st.caption(f"Page {page + 1} • showing {len(events)} events. "
                   "Select a row (leftmost checkbox) to open its full image "
                   "and details.")
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Time", "Type", "Status", "Camera", "Detail", "Frame"])
        for row in rows:
            writer.writerow([row["Time"], row["Type"], row["Status"],
                             row["Camera"], row["Detail"], row["Frame"]])
        st.download_button(
            "Download page (CSV)", buffer.getvalue(),
            file_name=f"events-page-{page + 1}.csv", mime="text/csv")

    feed()

    nav_left, nav_right, _spacer = st.columns([1, 1, 4], gap="small")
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
    camera_names = sorted(
        {entry["camera"] for entry in entries if entry["camera"]})
    if camera_names:
        camera_choice = st.selectbox(
            "Camera", ["all"] + camera_names,
            format_func=lambda value: value.replace("_", " ").title())
        if camera_choice != "all":
            visible = [entry for entry in visible
                       if entry["camera"] == camera_choice]

    st.caption("Click a capture to open the full frame with its metadata "
               "and analysis details.")

    columns = st.columns(3, gap="medium")
    for index, entry in enumerate(visible):
        with columns[index % 3]:
            camera_prefix = (f"{entry['camera']} • " if entry["camera"] else "")
            meta = (f"{camera_prefix}"
                    f"{data.format_datetime_friendly(entry['modified'])} • "
                    f"{entry['size_kb']} KB"
                    + (" • ✅ confirmed" if entry["detected"] else ""))
            _capture_tile(entry, store, meta, caption=entry["name"])


def _eyebrow(text: str) -> None:
    st.markdown(
        f'<p class="atlas-eyebrow atlas-eyebrow--spaced">{text}</p>',
        unsafe_allow_html=True)


def _analysis_section(details: dict[str, Any]) -> None:
    """Render provider telemetry recorded on the analysis event."""
    analysis = details.get("analysis") or {}
    telemetry = []
    if analysis.get("provider"):
        telemetry.append((
            "Provider",
            f"{analysis['provider']} · {analysis.get('model') or 'default'}"))
    if analysis.get("latency_ms") is not None:
        telemetry.append((
            "Latency", f"{float(analysis['latency_ms']):,.0f} ms"))
    if (analysis.get("input_tokens") is not None
            or analysis.get("output_tokens") is not None):
        telemetry.append((
            "Tokens",
            f"{int(analysis.get('input_tokens') or 0):,} in / "
            f"{int(analysis.get('output_tokens') or 0):,} out"))
    if telemetry:
        _eyebrow("ANALYSIS")
        facts(telemetry)


def _announcement_section(details: dict[str, Any]) -> None:
    """Render the announcement and its delivery outcome."""
    notification = details.get("notification") or {}
    announcement = notification.get("message") or details.get("detection")
    if announcement:
        _eyebrow("ANNOUNCEMENT")
        st.write(announcement)
        if notification:
            target = notification.get("target") or "unknown target"
            st.caption(
                f"{'✅ Sent' if notification.get('success') else '⚠️ Not sent'} "
                f"to {target}")
        else:
            st.caption("No notification was recorded for this capture.")
    else:
        st.caption("No notification recorded for this capture.")


def _payload_detail(payload: dict[str, Any]) -> str:
    """Return the human-readable part of an event payload, redacted."""
    detail = (payload.get("description") or payload.get("message")
              or payload.get("method") or payload.get("target")
              or payload.get("reason") or "")
    return data.redact_secrets(str(detail))


@st.dialog("Capture details", width="large")
def show_capture(entry: dict, store: Optional[EventStore]) -> None:
    """Modal with the full frame, capture metadata, and recorded details."""
    details = data.capture_details(store, entry["path"])
    analysis = details.get("analysis") or {}
    description = analysis.get("description")
    image_col, info_col = st.columns([3, 2], gap="large")
    with image_col:
        st.image(entry["path"], use_container_width=True)
        st.caption(entry["name"])
        if description:
            _eyebrow("DESCRIPTION")
            st.write(description)
    with info_col:
        facts([
            ("Captured", data.format_datetime_friendly(entry["modified"])),
            ("Camera", entry.get("camera") or "—"),
            ("Size", f"{entry['size_kb']} KB"),
            ("Confirmed", "✅ yes" if entry["detected"] else "not confirmed"),
            ("Frame", details.get("frame") or "not recorded"),
        ])
        _analysis_section(details)
        _announcement_section(details)


@st.dialog("Event details", width="large")
def show_event(event: dict, store: Optional[EventStore]) -> None:
    """Modal with the clicked event, its capture, and recorded details."""
    payload = event.get("data") or {}
    image_path = data.event_image_path(store, event)
    details = data.capture_details(store, image_path) if image_path else {}
    analysis = details.get("analysis") or {}
    description = analysis.get("description")
    row = data.event_rows([event])[0]
    detail = _payload_detail(payload)

    def event_facts() -> None:
        facts([
            ("Time", row["Time"]),
            ("Type", row["Type"]),
            ("Camera", row["Camera"]),
            ("Status", row["Status"] or "—"),
            ("Frame", row["Frame"] or "—"),
        ])

    def event_detail() -> None:
        known = {description, details.get("detection"),
                 (details.get("notification") or {}).get("message")}
        if detail and detail not in known:
            _eyebrow("EVENT")
            st.write(detail)
        with st.expander("Payload"):
            st.code(data.redact_secrets(json.dumps(
                payload, indent=2, default=str)), language="json")

    if image_path:
        image_col, info_col = st.columns([3, 2], gap="large")
        with image_col:
            st.image(image_path, use_container_width=True)
            st.caption(os.path.basename(image_path))
            if description:
                _eyebrow("DESCRIPTION")
                st.write(description)
        with info_col:
            event_facts()
            _analysis_section(details)
            _announcement_section(details)
            event_detail()
    else:
        event_facts()
        st.caption("No capture image is attached to this event.")
        event_detail()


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
            event_table(data.event_feed_rows([last_error]))

    section_header("Configuration", "EFFECTIVE")
    facts([
        ("Vision", f"{Config.VISION_PROVIDER} · "
                   f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}"),
        ("Fallback", Config.VISION_FALLBACK_PROVIDER),
        ("Thinking", Config.DEEPSEEK_THINKING),
        ("Image detail", Config.DEEPSEEK_IMAGE_DETAIL),
    ])

    st.divider()
    if runtime_settings.notifications_enabled():
        st.caption("Send a test announcement (opt-in, speaks on the real devices).")
    else:
        st.caption("Announcements are muted in Settings; this explicit test still speaks.")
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
    """Live notification switch, masked configuration, and data-handling notes."""
    apply_theme()
    page_header(
        "Settings",
        "CONFIG / LIVE SWITCH",
        "The notification switch and volume apply immediately; other values "
        "come from .env and apply after a worker restart.",
    )

    section_header("Notifications", "LIVE")
    enabled = runtime_settings.notifications_enabled()
    requested = st.toggle(
        "Enable person-detection announcements",
        value=enabled,
        help="Muting stops announcements on every target immediately. "
             "Capture and analysis keep running.")
    if requested != enabled:
        try:
            runtime_settings.set_notifications_enabled(requested)
        except OSError as exc:
            st.error(f"Could not save the notification switch: {exc}")
        else:
            st.rerun()

    motion_enabled = runtime_settings.motion_detection_enabled()
    requested_motion = st.toggle(
        "Announce direction of movement",
        value=motion_enabled,
        help="Adds a sub-second burst of YOLO frames at detection time so the "
             "announcement can say whether the person is approaching or moving "
             "away. Set MOTION_DOOR_ROI to announce movement toward the door. "
             "Off means the announcement keeps the vision model's wording only.")
    if requested_motion != motion_enabled:
        try:
            runtime_settings.set_motion_detection_enabled(requested_motion)
        except OSError as exc:
            st.error(f"Could not save the motion switch: {exc}")
        else:
            st.rerun()

    default_volume = Config.BROADCAST_VOLUME
    current_volume = runtime_settings.chromecast_volume(default_volume)
    volume_percent = st.slider(
        "Chromecast announcement volume",
        min_value=0, max_value=100,
        value=round(current_volume * 100), step=5,
        help="Set on the Google Home/Cast device before each announcement.")
    if volume_percent != round(current_volume * 100):
        try:
            runtime_settings.set_chromecast_volume(volume_percent / 100)
        except (OSError, ValueError) as exc:
            st.error(f"Could not save the volume: {exc}")
        else:
            st.rerun()

    st.caption(
        f"Target: `{Config.NOTIFICATION_TARGET}` · "
        + ("announcements are enabled." if enabled else "announcements are muted."))
    st.caption(
        "Direction of movement is "
        + ("announced after a short frame burst."
           if motion_enabled else "not announced."))
    st.caption(
        f"Volume {volume_percent}% overrides BROADCAST_VOLUME "
        f"({round(default_volume * 100)}%) for announcements.")

    section_header("Effective configuration", "READ ONLY")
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
            removed_files = sum(cleanup_old_images(directory)
                                for directory in data.capture_dirs())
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

