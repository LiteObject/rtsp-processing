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
from datetime import datetime, time as dtime, timedelta
from typing import Any, Optional

import altair as alt
import streamlit as st
import streamlit.components.v1 as components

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
    status_icon,
)
from src.event_schema import (
    ANIMAL_ALERT_STATUSES,
    NOTIFICATION_MUTED,
    NOTIFICATION_OUTSIDE_SCHEDULE,
    PERSON_ALERT_STATUSES,
)
from src.event_store import EventStore
from src.image_capture import cleanup_old_images
from src.notification_dispatcher import NotificationDispatcher

REFRESH_SECONDS = "2s"
DEFAULT_PAGE_SIZE = 50

LIVE_COLUMNS_KEY = "live_columns_per_row"
LIVE_COLUMNS_STORAGE_KEY = "rtsp-live-columns-per-row"
LIVE_COLUMNS_OPTIONS = (1, 2, 3)
LIVE_COLUMNS_DEFAULT = 3
# How long the flashing alert dot stays on after the last gate-accepted
# (vision-confirmed) person detection for a camera.
LIVE_ALERT_HOLD_SECONDS = 15.0


def parse_stored_columns(value: Any) -> int:
    """Return a valid stored column count, falling back to the default (3)."""
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return LIVE_COLUMNS_DEFAULT
    return parsed if parsed in LIVE_COLUMNS_OPTIONS else LIVE_COLUMNS_DEFAULT


def live_columns_script(current: int) -> str:
    """JS bridge keeping the radio and localStorage in sync.

    The component runs in an iframe whose parent is the Streamlit app, so
    localStorage must be touched via ``window.parent``. On load it restores
    the stored value into the radio (clicking the matching option only when
    it differs, guarded so it fires once per page load); whenever the radio
    selection changes it writes the new value back. Invalid stored values
    fall back to 3.
    """
    options_js = ", ".join(str(option) for option in LIVE_COLUMNS_OPTIONS)
    return f"""
    <script>
    (function () {{
      const KEY = {json.dumps(LIVE_COLUMNS_STORAGE_KEY)};
      const VALID = new Set([{options_js}]);
      const FALLBACK = {LIVE_COLUMNS_DEFAULT};
      const CURRENT = {int(current)};
      const parentDoc = window.parent.document;
      function parseStored(raw) {{
        const n = parseInt(raw, 10);
        return VALID.has(n) ? n : FALLBACK;
      }}
      function radioInputs() {{
        return Array.from(parentDoc.querySelectorAll(
          'input[name="Live per row"], input[type="radio"]'));
      }}
      function selectOption(value) {{
        const inputs = radioInputs().filter(
          (el) => !el.disabled && VALID.has(parseInt(el.value, 10)));
        if (!inputs.length) return false;
        const target = inputs.find((el) => parseInt(el.value, 10) === value)
          || inputs.find((el) => parseInt(el.value, 10) === FALLBACK)
          || inputs[inputs.length - 1];
        if (parseInt(target.value, 10) !== value && !target.checked) {{
          target.click();
        }}
        return true;
      }}
      try {{
        const stored = parseStored(window.parent.localStorage.getItem(KEY));
        window.parent.localStorage.setItem(KEY, String(stored));
        if (stored !== CURRENT) {{
          selectOption(stored);
        }}
      }} catch (e) {{}}
      if (!window.parent.__rtspLiveColumnsBound) {{
        window.parent.__rtspLiveColumnsBound = true;
        parentDoc.addEventListener("change", (event) => {{
          const el = event.target;
          if (!el || el.type !== "radio") return;
          const n = parseInt(el.value, 10);
          if (!VALID.has(n)) return;
          try {{
            window.parent.localStorage.setItem(KEY, String(n));
          }} catch (e) {{}}
        }}, true);
      }}
    }})();
    </script>
    """

EVENT_TYPES = [
    "all",
    "detection",
    "image",
    "analysis",
    "notification",
    "analysis_skipped",
]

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

    st.markdown(
        '<p class="atlas-eyebrow">ACCESS / DASHBOARD</p>', unsafe_allow_html=True
    )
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
            f"Details: {error}"
        )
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
    muted_notifications = store.count(
        event_type="notification", status=NOTIFICATION_MUTED
    )
    return {
        "by_type": store.type_totals(),
        "confirmed": store.count(event_type="detection", status="person_confirmed"),
        # Muted skips are recorded but never dispatched, so keep them out of "sent".
        "notifications": (store.count(event_type="notification") - muted_notifications),
        "notification_failures": store.count(event_type="notification", status="error"),
        "last_24h": store.count(since=day_ago),
        "errors": store.count(status="error"),
        "tokens": tokens,
        "cost_usd": data.estimate_cost_usd(
            tokens["input_tokens"], tokens["output_tokens"]
        ),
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
        camera_note = (
            data.camera_summary()
            if len(cameras) == 1
            else ", ".join(camera.name for camera in cameras)
        )
    else:
        camera_note = "no cameras configured"
    target = Config.NOTIFICATION_TARGET
    muted = not runtime_settings.notifications_enabled()
    vision = (
        f"{Config.VISION_PROVIDER} · "
        f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}"
    )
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
            "note": (
                f"YOLO · {images:,} captures" if images else "YOLO · no captures yet"
            ),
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
            "state": (
                "warn"
                if failures
                else "muted" if muted else "ok" if notifications else "muted"
            ),
            "note": (
                "muted in Settings"
                if muted
                else (
                    f"{target} · {notifications:,} sent · {failures:,} failed"
                    if notifications or failures
                    else f"{target} · none yet"
                )
            ),
        },
    ]


def _activity_chart(activity: list[dict[str, Any]]) -> alt.Chart:
    """24 hour event bars in the Atlas palette, with empty hours filled in."""
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    counts = {
        (row["bucket"], row.get("camera") or ""): row["total"] for row in activity
    }
    labels = sorted({row.get("camera") or "" for row in activity})
    rows = []
    for offset in range(23, -1, -1):
        hour = now - timedelta(hours=offset)
        bucket = hour.strftime("%Y-%m-%dT%H")
        for label in labels:
            rows.append(
                {
                    "hour": hour.isoformat(),
                    "events": counts.get((bucket, label), 0),
                    "camera": label or "unknown",
                }
            )
    encoding: dict[str, Any] = {
        "x": alt.X(
            "hour:T",
            title=None,
            axis=alt.Axis(
                format="%H:%M",
                labelColor=ATLAS_MUTED,
                labelFontSize=11,
                labelFont="Consolas, monospace",
                grid=False,
                tickSize=0,
                domainColor=ATLAS_GOLD,
            ),
        ),
        "y": alt.Y(
            "events:Q",
            title=None,
            axis=alt.Axis(
                labelColor=ATLAS_MUTED,
                labelFontSize=11,
                labelFont="Consolas, monospace",
                grid=True,
                gridColor="rgba(24, 86, 121, 0.12)",
                domain=False,
                ticks=False,
            ),
        ),
        "tooltip": [
            alt.Tooltip("hour:T", title="Hour", format="%b %d, %H:00"),
            alt.Tooltip("camera:N", title="Camera"),
            alt.Tooltip("events:Q", title="Events"),
        ],
    }
    if len(labels) > 1:
        encoding["color"] = alt.Color(
            "camera:N",
            title=None,
            scale=alt.Scale(range=[ATLAS_BLUE, ATLAS_GOLD, "#185679", "#84b8cb"]),
        )
    mark_options: dict[str, Any] = {"cornerRadiusTopLeft": 2, "cornerRadiusTopRight": 2}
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


def _capture_tile(
    entry: dict, store: Optional[EventStore], meta: str, caption: Optional[str] = None
) -> None:
    """One capture card; clicking anywhere on it opens the detail dialog."""
    with st.container(key=f"capture-tile-{entry['name']}"):
        st.image(entry["thumbnail"], caption=caption, use_container_width=True)
        st.markdown(f'<p class="atlas-capture-meta">{meta}</p>', unsafe_allow_html=True)
        if st.button(
            f"View details for {entry['name']}", key=f"open-capture-{entry['name']}"
        ):
            show_capture(entry, store)


def _recent_confirmed(store: Optional[EventStore]) -> None:
    """Render the newest confirmed captures as clickable tiles."""
    entries = data.recent_confirmed_entries(limit=3)
    if not entries:
        st.info(
            "No confirmed captures yet. Frames appear here as soon as the "
            "vision model confirms a person."
        )
        return
    columns = st.columns(len(entries), gap="medium")
    for column, entry in zip(columns, entries, strict=True):
        with column:
            captured = data.format_datetime_friendly(
                entry["modified"], include_seconds=False
            )
            _capture_tile(entry, store, f"{captured}<br>✅ confirmed")
    st.caption(
        "Click a capture to open the full frame with its metadata "
        "and analysis details."
    )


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
    kpi_row(
        [
            ("Confirmed persons", f"{metrics.get('confirmed', 0):,}", "all time"),
            ("Images captured", f"{by_type.get('image', 0):,}", "all time"),
            (
                "Notifications",
                f"{notifications:,}",
                f"all time · {failures:,} failed" if failures else "all time",
            ),
            ("Events", f"{metrics.get('last_24h', 0):,}", "last 24 h"),
        ]
    )

    tokens = metrics.get("tokens") or {}
    token_total = tokens.get("input_tokens", 0) + tokens.get("output_tokens", 0)
    cost = metrics.get("cost_usd") or 0.0
    st.caption(
        f"Vision tokens (24 h): {token_total:,} "
        f"(input {tokens.get('input_tokens', 0):,}, "
        f"output {tokens.get('output_tokens', 0):,})"
        + (f" • estimated cost ${cost:.4f}" if cost else "")
    )

    section_header("Pipeline", "LAST KNOWN STATE")
    pipeline_strip(_pipeline_stages(metrics))
    st.caption(
        "Signals come from configuration and stored event counts, not live "
        "probes. Run Health for checks."
    )

    section_header("Activity", "LAST 24 HOURS")
    if store is not None:
        activity = store.hourly_activity_by_camera(24)
        if activity:
            st.altair_chart(_activity_chart(activity), use_container_width=True)
            camera_totals = store.camera_type_totals(
                datetime.now() - timedelta(hours=24)
            )
            if camera_totals and (
                len(camera_totals) > 1 or "unknown" not in camera_totals
            ):
                summary = " · ".join(
                    f"{name}: {totals.get('image', 0)} captures, "
                    f"{totals.get('notification', 0)} announcements"
                    for name, totals in sorted(camera_totals.items())
                )
                st.caption(f"Per camera (24 h): {summary}")
        else:
            st.info(
                "No events recorded yet. Start the worker with "
                "`python -m src.app --with-ui` or `python -m src.app`."
            )
    else:
        st.info("The event database is not available yet, so charts are empty.")


def _preview_head(name: str, reader: Any) -> str:
    """Return one camera's status caption (name, icon, frame count).

    The caption sits in a small line above the feed, outside the image,
    so the camera's own timestamp overlay stays readable. It is rendered
    by a polling fragment (see ``live``) so it tracks reconnects and the
    frame count without ever touching the stream itself.
    """
    stats = reader.stats() if reader is not None else {}
    connected = bool(stats.get("connected"))
    if connected:
        state = "healthy"
    elif not stats.get("frames_read"):
        state = "connecting"
    else:
        state = "unhealthy"
    meta = "Streaming" if connected else "Waiting for frames"
    meta += f" · {stats.get('frames_read', 0):,} frames"
    if stats.get("last_error"):
        meta += f" · {stats['last_error']}"
    return (
        '<figcaption class="atlas-live-head">'
        f'<span class="atlas-live-name">{html.escape(name)}</span>'
        f"{status_icon(state)}"
        f'<span class="atlas-live-meta">{html.escape(meta)}</span>'
        "</figcaption>"
    )


def _preview_image(name: str, src: str) -> str:
    """Return one camera's MJPEG image tag.

    The stream is always embedded: the endpoint waits for frames, so the
    image starts on its own when a camera connects or reconnects. It is
    rendered once, outside the polling fragments, so updating the status
    caption or the alert dot never restarts the stream.
    """
    return (
        f'<img class="rtsp-preview" alt="Live preview of {html.escape(name)}" '
        f'src="{html.escape(src, quote=True)}">'
    )


def person_alert_active(
    latest: Optional[dict[str, Any]],
    *,
    now: Optional[datetime] = None,
    hold_seconds: float = LIVE_ALERT_HOLD_SECONDS,
) -> bool:
    """True while the newest gate-accepted detection is within the hold window.

    ``latest`` is one event dict from ``EventStore.latest_person_alert``
    (or ``None``). Each newer detection refreshes the window because the
    store always returns the newest one.
    """
    if not latest:
        return False
    stamp = latest.get("timestamp")
    if not isinstance(stamp, datetime):
        return False
    current = now or datetime.now()
    try:
        age = (current - stamp).total_seconds()
    except TypeError:
        return False
    return 0 <= age < hold_seconds


def _live_alert_store() -> Optional[EventStore]:
    """Open the read store for alert polling without warning on the Live page."""
    store, _error = data.open_read_store()
    return store


def _alert_text(latest: Optional[dict[str, Any]]) -> str:
    """Dot text for a subject alert ("Person detected" / "Animal detected").

    Animal species are deliberately collapsed: YOLO frequently mislabels
    the species, so the dot only ever claims a generic animal.
    """
    subject = str((latest or {}).get("subject_label") or "").strip()
    if not subject or subject.casefold() == "person":
        return "Person detected"
    return "Animal detected"


def _alert_dot_html(camera_name: str) -> str:
    """Return the flashing alert dot for one camera, or an empty string.

    Rendered in its own polling fragment, separate from the MJPEG image,
    so updating the dot never re-renders or reloads the stream. A fresh
    person alert takes precedence over an animal one; otherwise the
    newest qualifying subject within the hold window lights the dot.
    """
    store = _live_alert_store()
    if store is None:
        return ""
    try:
        person = store.latest_person_alert(
            camera=camera_name, statuses=PERSON_ALERT_STATUSES)
        if person_alert_active(person):
            latest: Optional[dict[str, Any]] = dict(person)
            latest["subject_label"] = "person"
        else:
            latest = store.latest_subject_alert(
                camera=camera_name,
                person_statuses=PERSON_ALERT_STATUSES,
                animal_statuses=ANIMAL_ALERT_STATUSES,
            )
    except Exception:  # store unavailable mid-poll: no dot, never break Live
        return ""
    if not person_alert_active(latest):
        return ""
    text = _alert_text(latest)
    escaped = html.escape(text, quote=True)
    return (
        f'<span class="atlas-alert-dot" role="status" '
        f'aria-label="{escaped}">'
        f'<span class="atlas-alert-text">{escaped}</span></span>'
    )


def _wait_for_frames(readers: dict[str, Any], timeout: float = 2.0) -> None:
    """Give new readers a moment so the first status render is accurate."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(reader.stats().get("connected") for reader in readers.values()):
            return
        time.sleep(0.1)


def live() -> None:
    """Live MJPEG previews for every configured camera."""
    apply_theme()
    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        st.error(f"Camera configuration is invalid: {exc}")
        return
    if not cameras:
        st.info(
            "No cameras configured. Set CAMERAS in .env and restart " "the dashboard."
        )
        return

    preview = live_preview.get_hub()
    st.session_state.setdefault(LIVE_COLUMNS_KEY, LIVE_COLUMNS_DEFAULT)
    # The "Live" title and the "N in a row" options stack in the left
    # column (the radio's own label is collapsed; its tooltip carries the
    # meaning), with the refresh button on the same row at the right edge
    # at its natural width. The theme lets this row wrap on very narrow
    # windows instead of squeezing — Streamlit columns never wrap alone.
    # There is no on/off switch: leaving the page releases the streams
    # via the hub's idle reaper. The keyed container gives the theme a
    # stable hook for the header-row rules.
    with st.container(key="live-header"):
        title_col, refresh_col = st.columns([3, 1], vertical_alignment="bottom")
        with title_col:
            st.title("Live")
            columns_per_row = st.radio(
                "Live per row",
                options=[1, 2, 3],
                key="live_columns_per_row",
                horizontal=True,
                label_visibility="collapsed",
                format_func=lambda value: f"{value} in a row",
                help="How many camera feeds to show side by side.",
            )
        with refresh_col:
            restart = st.button(
                "Refresh",
                help="Restart the preview streams and reconnect the cameras.",
            )

    # Refresh restarts every preview reader (and bumps the stream
    # generation so browsers reconnect); otherwise reuse the live pool.
    readers = preview.restart(cameras) if restart else preview.ensure(cameras)
    _wait_for_frames(readers)
    origin = live_preview.origin_from_host(live_preview.request_host(), preview.port)
    # One responsive grid for every feed: the chosen column count is the
    # desktop layout, and the theme's media queries collapse it to fewer
    # columns (never below one) as the window narrows. Streamlit columns
    # cannot do this — they keep their count and just squeeze. Each cell
    # is a keyed container so its caption and alert dot can poll in
    # fragments while the image stays put; the column count rides on the
    # wrapper as a data attribute for the theme's selectors.
    with st.container(key="live-grid"):
        st.markdown(
            f'<div class="atlas-live-grid" data-columns="{columns_per_row}"></div>',
            unsafe_allow_html=True,
        )
        for camera in cameras:
            with st.container(key=f"live-cell-{camera.name}"):
                reader = readers.get(camera.name)

                @st.fragment(run_every=REFRESH_SECONDS)
                def _head(name: str = camera.name, current: Any = reader) -> None:
                    st.markdown(_preview_head(name, current), unsafe_allow_html=True)

                _head()
                st.markdown(
                    _preview_image(
                        camera.name, preview.stream_url(origin, camera.name)
                    ),
                    unsafe_allow_html=True,
                )

                @st.fragment(run_every=REFRESH_SECONDS)
                def _alert(name: str = camera.name) -> None:
                    dot = _alert_dot_html(name)
                    st.markdown(
                        f'<div class="atlas-alert-slot" '
                        f'data-alert-camera="{html.escape(name, quote=True)}">'
                        f"{dot}</div>",
                        unsafe_allow_html=True,
                    )

                _alert()
    components.html(
        live_columns_script(columns_per_row),
        height=0,
        width=0,
    )

    st.markdown(
        '<div class="atlas-info-card">'
        '<span class="atlas-icon" aria-hidden="true">info</span>'
        "<p>Previews run in the dashboard process and release their "
        "connections shortly after the page is closed. With the capture "
        "worker running, each camera serves two connections: one for "
        "detection and one for this page.</p></div>",
        unsafe_allow_html=True,
    )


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
            "Type",
            EVENT_TYPES,
            default="all",
            format_func=lambda value: value.replace("_", " ").title(),
        )
        camera_col, search_col, pause_col, _spacer = st.columns(
            [1.6, 3, 1, 1], vertical_alignment="bottom"
        )
        with camera_col:
            camera_choice = st.selectbox(
                "Camera",
                _camera_options(store),
                format_func=lambda value: value.replace("_", " ").title(),
            )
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
                limit=DEFAULT_PAGE_SIZE,
                offset=start,
                event_type=selected_type,
                search=search or None,
                camera=selected_camera,
            )
        else:
            events = data.load_events(
                store,
                limit=DEFAULT_PAGE_SIZE,
                event_type=selected_type,
                search=search or None,
                camera=selected_camera,
            )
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
        st.caption(
            f"Page {page + 1} • showing {len(events)} events. "
            "Select a row (leftmost checkbox) to open its full image "
            "and details."
        )
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Time", "Type", "Status", "Camera", "Detail", "Frame"])
        for row in rows:
            writer.writerow(
                [
                    row["Time"],
                    row["Type"],
                    row["Status"],
                    row["Camera"],
                    row["Detail"],
                    row["Frame"],
                ]
            )
        st.download_button(
            "Download page (CSV)",
            buffer.getvalue(),
            file_name=f"events-page-{page + 1}.csv",
            mime="text/csv",
        )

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
    camera_names = sorted({entry["camera"] for entry in entries if entry["camera"]})
    if camera_names:
        camera_choice = st.selectbox(
            "Camera",
            ["all"] + camera_names,
            format_func=lambda value: value.replace("_", " ").title(),
        )
        if camera_choice != "all":
            visible = [entry for entry in visible if entry["camera"] == camera_choice]

    st.caption(
        "Click a capture to open the full frame with its metadata "
        "and analysis details."
    )

    columns = st.columns(3, gap="medium")
    for index, entry in enumerate(visible):
        with columns[index % 3]:
            camera_prefix = f"{entry['camera']} • " if entry["camera"] else ""
            meta = (
                f"{camera_prefix}"
                f"{data.format_datetime_friendly(entry['modified'])} • "
                f"{entry['size_kb']} KB"
                + (" • ✅ confirmed" if entry["detected"] else "")
            )
            _capture_tile(entry, store, meta, caption=entry["name"])


def _eyebrow(text: str) -> None:
    st.markdown(
        f'<p class="atlas-eyebrow atlas-eyebrow--spaced">{text}</p>',
        unsafe_allow_html=True,
    )


def _analysis_section(details: dict[str, Any]) -> None:
    """Render provider telemetry recorded on the analysis event."""
    analysis = details.get("analysis") or {}
    telemetry = []
    if analysis.get("provider"):
        telemetry.append(
            (
                "Provider",
                f"{analysis['provider']} · {analysis.get('model') or 'default'}",
            )
        )
    if analysis.get("latency_ms") is not None:
        telemetry.append(("Latency", f"{float(analysis['latency_ms']):,.0f} ms"))
    if (
        analysis.get("input_tokens") is not None
        or analysis.get("output_tokens") is not None
    ):
        telemetry.append(
            (
                "Tokens",
                f"{int(analysis.get('input_tokens') or 0):,} in / "
                f"{int(analysis.get('output_tokens') or 0):,} out",
            )
        )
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
            if notification.get("status") == NOTIFICATION_MUTED:
                st.caption(
                    "🔇 Announcements are muted in Settings; nothing was spoken."
                )
            elif notification.get("status") == NOTIFICATION_OUTSIDE_SCHEDULE:
                st.caption(
                    "🕒 Outside this camera's broadcast schedule; nothing was "
                    "spoken."
                )
            else:
                st.caption(
                    f"{'✅ Sent' if notification.get('success') else '⚠️ Not sent'} "
                    f"to {target}"
                )
        else:
            st.caption("No notification was recorded for this capture.")
    else:
        st.caption("No notification recorded for this capture.")


def _payload_detail(payload: dict[str, Any]) -> str:
    """Return the human-readable part of an event payload, redacted."""
    return data.event_detail(payload)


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
        facts(
            [
                ("Captured", data.format_datetime_friendly(entry["modified"])),
                ("Camera", entry.get("camera") or "—"),
                ("Size", f"{entry['size_kb']} KB"),
                ("Confirmed", "✅ yes" if entry["detected"] else "not confirmed"),
                ("Frame", details.get("frame") or "not recorded"),
            ]
        )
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
        facts(
            [
                ("Time", row["Time"]),
                ("Type", row["Type"]),
                ("Camera", row["Camera"]),
                ("Status", row["Status"] or "—"),
                ("Frame", row["Frame"] or "—"),
            ]
        )

    def event_detail() -> None:
        known = {
            description,
            details.get("detection"),
            (details.get("notification") or {}).get("message"),
        }
        if detail and detail not in known:
            _eyebrow("EVENT")
            st.write(detail)
        with st.expander("Payload"):
            st.code(
                data.redact_secrets(json.dumps(payload, indent=2, default=str)),
                language="json",
            )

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
        st.session_state.health_results = asyncio.run(health_checks.run_health_checks())
    results = st.session_state.get("health_results") or {}
    if results:
        for name, healthy in results.items():
            st.markdown(
                f"{badge('healthy' if healthy else 'unhealthy')} "
                f"**{name.replace('_', ' ').title()}**",
                unsafe_allow_html=True,
            )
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
                unsafe_allow_html=True,
            )
            event_table(data.event_feed_rows([last_error]))

    section_header("Configuration", "EFFECTIVE")
    facts(
        [
            (
                "Vision",
                f"{Config.VISION_PROVIDER} · "
                f"{Config.vision_model_for(Config.VISION_PROVIDER) or 'default'}",
            ),
            ("Fallback", Config.VISION_FALLBACK_PROVIDER),
            ("Thinking", Config.DEEPSEEK_THINKING),
            ("Image detail", Config.MUSE_IMAGE_DETAIL
             if Config.VISION_PROVIDER == "muse"
             else Config.DEEPSEEK_IMAGE_DETAIL),
        ]
    )

    st.divider()
    if runtime_settings.notifications_enabled():
        st.caption("Send a test announcement (opt-in, speaks on the real devices).")
    else:
        st.caption(
            "Announcements are muted in Settings; this explicit test still speaks."
        )
    if st.checkbox("I want to send a test notification"):
        if st.button("Send test notification"):
            dispatcher = NotificationDispatcher(
                google_device_ip=Config.GOOGLE_DEVICE_IP or "",
                google_device_name=Config.GOOGLE_DEVICE_NAME,
            )
            try:
                ok = asyncio.run(dispatcher.notify("Dashboard test notification"))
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
    level = st.selectbox("Level", ["all", "INFO", "WARNING", "ERROR"], index=0)
    lines = data.tail_log(path, lines=400, level=None if level == "all" else level)
    if not lines:
        st.info(f"No log lines matched ({path}).")
        return
    st.code("\n".join(lines), language="text")
    st.download_button(
        "Download tail", "\n".join(lines), file_name="rtsp_processing_tail.log"
    )


def _scope_suffix(camera: Optional[str]) -> str:
    return f" ({camera})" if camera else ""


def _notifications_toggle(camera: Optional[str]) -> bool:
    """Render the mute switch for one scope and save changes immediately."""
    enabled = runtime_settings.notifications_enabled(camera)
    requested = st.toggle(
        "Enable person-detection announcements" + _scope_suffix(camera),
        value=enabled,
        key=f"notifications_{camera or 'all'}",
        help="Muting stops announcements on every target immediately. "
        "Capture and analysis keep running.",
    )
    if requested != enabled:
        try:
            runtime_settings.set_notifications_enabled(requested, camera)
        except OSError as exc:
            st.error(f"Could not save the notification switch: {exc}")
        else:
            st.rerun()
    return enabled


def _motion_toggle(camera: Optional[str]) -> bool:
    """Render the direction-of-movement switch for one scope."""
    enabled = runtime_settings.motion_detection_enabled(camera)
    requested = st.toggle(
        "Announce direction of movement" + _scope_suffix(camera),
        value=enabled,
        key=f"motion_{camera or 'all'}",
        help="Adds a sub-second burst of YOLO frames at detection time so the "
        "announcement can say whether the person is approaching or moving "
        "away. Set MOTION_DOOR_ROI to announce movement toward the door.",
    )
    if requested != enabled:
        try:
            runtime_settings.set_motion_detection_enabled(requested, camera)
        except OSError as exc:
            st.error(f"Could not save the motion switch: {exc}")
        else:
            st.rerun()
    return enabled


def _announce_only_toggle(camera: Optional[str]) -> bool:
    """Render the announce-only-ROI switch for one scope."""
    enabled = runtime_settings.announce_roi_only(Config.YOLO_ROI_ANNOUNCE_ONLY, camera)
    requested = st.toggle(
        "Announce only inside ROI" + _scope_suffix(camera),
        value=enabled,
        key=f"announce_roi_only_{camera or 'all'}",
        help="On: everyone is still captured and analysed, but only people "
        "whose feet are inside the ROI are announced. Off: the ROI also "
        "gates capture, so people outside it are ignored entirely.",
    )
    if requested != enabled:
        try:
            runtime_settings.set_announce_roi_only(requested, camera)
        except OSError as exc:
            st.error(f"Could not save the ROI switch: {exc}")
        else:
            st.rerun()
    return enabled


def _volume_slider(camera: Optional[str]) -> int:
    """Render the announcement volume slider for one scope."""
    default_volume = Config.BROADCAST_VOLUME
    current = runtime_settings.chromecast_volume(default_volume, camera)
    percent = st.slider(
        "Chromecast announcement volume" + _scope_suffix(camera),
        min_value=0,
        max_value=100,
        value=round(current * 100),
        step=5,
        key=f"volume_{camera or 'all'}",
        help="Set on the Google Home/Cast device before each announcement. "
        f"Falls back to BROADCAST_VOLUME ({round(default_volume * 100)}%).",
    )
    if percent != round(current * 100):
        try:
            runtime_settings.set_chromecast_volume(percent / 100, camera)
        except (OSError, ValueError) as exc:
            st.error(f"Could not save the volume: {exc}")
        else:
            st.rerun()
    return percent


def _template_error(template: str) -> Optional[str]:
    """Return a message when a template uses unsupported placeholders."""
    import string

    allowed = {"desc", "announcement", "camera"}
    try:
        fields = [
            field
            for _literal, field, _spec, _conv in string.Formatter().parse(template)
            if field
        ]
    except ValueError as exc:
        return f"Invalid template: {exc}"
    unknown = sorted({field.split(".")[0].split("[")[0] for field in fields} - allowed)
    if unknown:
        names = ", ".join("{" + name + "}" for name in unknown)
        return f"Unknown placeholder(s): {names}"
    return None


def _template_editor(camera: Optional[str]) -> str:
    """Render the announcement-template form for one scope."""
    fallback = Config.message_template()
    effective = runtime_settings.message_template(fallback, camera)
    with st.form(f"template_form_{camera or 'all'}"):
        text = st.text_input(
            "Announcement template" + _scope_suffix(camera),
            value=effective,
            help="Placeholders: {desc} and {announcement} hold the detected "
            "person's text; {camera} is the camera name.",
        )
        save_col, reset_col, _spacer = st.columns([1, 1, 3])
        save = save_col.form_submit_button("Save template")
        reset = reset_col.form_submit_button("Reset to default")
    if save:
        error = _template_error(text)
        if error:
            st.error(error)
        else:
            try:
                runtime_settings.set_message_template(text, camera)
            except OSError as exc:
                st.error(f"Could not save the template: {exc}")
            else:
                st.rerun()
    if reset:
        try:
            runtime_settings.set_message_template("", camera)
        except OSError as exc:
            st.error(f"Could not reset the template: {exc}")
        else:
            st.rerun()
    st.caption(f"Effective: `{effective}`")
    return effective


_SCHEDULE_DAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _schedule_clock(value: str) -> dtime:
    """Convert a stored ``HH:MM`` value into a time widget default."""
    hours, minutes = value.split(":")
    return dtime(int(hours), int(minutes))


def _schedule_summary(schedule: dict[str, Any]) -> str:
    """Describe an effective broadcast schedule in one line."""
    if not schedule["enabled"]:
        return "off — announcements are not time-restricted"
    days = schedule["days"]
    if not days:
        return "on — no days selected, so announcements stay silent"
    if len(days) == len(runtime_settings.WEEKDAY_NAMES):
        day_text = "every day"
    else:
        day_text = ", ".join(day.title() for day in days)
    overnight = " (overnight)" if schedule["end"] <= schedule["start"] else ""
    return (
        f"on — {day_text}, {schedule['start']}–{schedule['end']} "
        f"worker local time{overnight}"
    )


def _schedule_editor(camera: Optional[str]) -> None:
    """Render the broadcast-schedule form for one scope."""
    schedule = runtime_settings.notification_schedule(camera)
    selected = [day.title() for day in schedule["days"]]
    with st.form(f"schedule_form_{camera or 'all'}"):
        enabled = st.toggle(
            "Broadcast only during a schedule" + _scope_suffix(camera),
            value=schedule["enabled"],
            key=f"schedule_enabled_{camera or 'all'}",
            help="On: announcements go out only inside the scheduled days and "
            "times, in the worker's local time. Capture and analysis keep "
            "running outside it.",
        )
        days = st.multiselect(
            "Scheduled days" + _scope_suffix(camera),
            options=_SCHEDULE_DAY_LABELS,
            default=selected,
            key=f"schedule_days_{camera or 'all'}",
            help="Leave empty to keep announcements silent every day.",
        )
        start_col, end_col = st.columns(2)
        start = start_col.time_input(
            "Broadcast starts" + _scope_suffix(camera),
            value=_schedule_clock(schedule["start"]),
            step=timedelta(minutes=5),
            key=f"schedule_start_{camera or 'all'}",
        )
        end = end_col.time_input(
            "Broadcast ends" + _scope_suffix(camera),
            value=_schedule_clock(schedule["end"]),
            step=timedelta(minutes=5),
            key=f"schedule_end_{camera or 'all'}",
            help="An end time not after the start crosses midnight into the "
            "next day.",
        )
        save_col, reset_col, _spacer = st.columns([1, 1, 3])
        save = save_col.form_submit_button("Save schedule")
        reset = reset_col.form_submit_button("Reset schedule")
    if save:
        try:
            runtime_settings.set_notification_schedule(
                {
                    "enabled": enabled,
                    "days": [day.lower() for day in days],
                    "start": start.strftime("%H:%M"),
                    "end": end.strftime("%H:%M"),
                },
                camera,
            )
        except (OSError, ValueError) as exc:
            st.error(f"Could not save the schedule: {exc}")
        else:
            st.rerun()
    if reset:
        try:
            runtime_settings.clear_notification_schedule(camera)
        except OSError as exc:
            st.error(f"Could not reset the schedule: {exc}")
        else:
            st.rerun()
    st.caption(f"Schedule: {_schedule_summary(schedule)}")


def _roi_line_value(spec: str) -> float:
    """Recover the property-line fraction from a rectangle ROI, else 0.57."""
    from src.person_gate import parse_roi

    try:
        points = parse_roi(spec)
    except ValueError:
        return 0.57
    if len(points) == 4:
        xs = {round(point[0], 2) for point in points}
        ys = {round(point[1], 2) for point in points}
        if len(xs) == 2 and len(ys) == 2:
            return min(point[1] for point in points)
    return 0.57


def _capture_snapshot(url: str) -> Optional[bytes]:
    """Grab one JPEG from the detection stream for ROI editing."""
    import cv2

    from src.stream_reader import open_rtsp_capture

    capture = None
    try:
        capture = open_rtsp_capture(url, Config.RTSP_TIMEOUT)
        ok, frame = capture.read()
    except (cv2.error, OSError) as exc:
        st.error(f"Snapshot failed: {exc}")
        return None
    finally:
        if capture is not None:
            capture.release()
    if not ok or frame is None:
        return None
    ok, buffer = cv2.imencode(".jpg", frame)
    return buffer.tobytes() if ok else None


def _overlay_polygon(jpeg_bytes: bytes, roi) -> bytes:
    """Draw the ROI polygon on a copy of the snapshot."""
    import cv2
    import numpy as np

    frame = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None or len(roi) < 3:
        return jpeg_bytes
    height, width = frame.shape[:2]
    points = np.array(
        [[int(x * width), int(y * height)] for x, y in roi], dtype=np.int32
    )
    shaded = frame.copy()
    cv2.fillPoly(shaded, [points], (40, 30, 200))
    frame = cv2.addWeighted(shaded, 0.25, frame, 0.75, 0)
    cv2.polylines(frame, [points], isClosed=True, color=(40, 30, 200), thickness=3)
    ok, buffer = cv2.imencode(".jpg", frame)
    return buffer.tobytes() if ok else jpeg_bytes


def _roi_editor(camera) -> None:
    """Per-camera property-line editor with a live snapshot preview."""
    from src.person_gate import parse_roi

    section_header("Detection ROI", "PER CAMERA")
    st.caption(
        "The gate tests the bottom-centre of each box (the feet). The "
        "ROI decides which people count, or in announce-only mode only "
        "who gets announced."
    )
    override = runtime_settings.roi(camera.name)
    effective_spec = override or Config.YOLO_ROI
    source = "camera override" if override else "YOLO_ROI / whole frame"
    st.code(effective_spec or "(whole frame)", language="text")
    st.caption(f"Effective ROI source: {source}")

    line = st.slider(
        f"Property line for {camera.name}",
        min_value=0.0,
        max_value=1.0,
        value=_roi_line_value(effective_spec),
        step=0.01,
        key=f"roi_line_{camera.name}",
        help="Everything below this fraction of the frame height is inside " "the ROI.",
    )
    spec = f"0.0,{line:.2f};1.0,{line:.2f};1.0,1.0;0.0,1.0"

    snapshot_key = f"roi_snapshot_{camera.name}"
    snap_col, clear_col, _spacer = st.columns([1, 1, 3])
    if snap_col.button("Load snapshot", key=f"roi_snapshot_btn_{camera.name}"):
        with st.spinner("Capturing from the detection stream..."):
            snapshot = _capture_snapshot(camera.url)
        if snapshot is None:
            st.error("Could not read a frame from this camera.")
        else:
            st.session_state[snapshot_key] = snapshot
    if clear_col.button("Clear ROI override", key=f"roi_clear_{camera.name}"):
        try:
            runtime_settings.clear_camera_roi(camera.name)
        except OSError as exc:
            st.error(f"Could not clear the ROI: {exc}")
        else:
            st.rerun()

    snapshot = st.session_state.get(snapshot_key)
    if snapshot:
        st.image(
            _overlay_polygon(snapshot, parse_roi(spec)),
            caption=f"{camera.name}: ROI preview (line at {line:.0%})",
            use_container_width=True,
        )
    else:
        st.caption("Load a snapshot to preview the ROI on a live frame.")

    if st.button(f"Save ROI for {camera.name}", key=f"roi_save_{camera.name}"):
        try:
            runtime_settings.set_camera_roi(camera.name, spec)
        except (OSError, ValueError) as exc:
            st.error(f"Could not save the ROI: {exc}")
        else:
            st.success(f"ROI saved for {camera.name}.")
            st.rerun()


def _camera_scope(camera) -> None:
    """Announcement controls and ROI editor for one camera."""
    section_header(f"{camera.name}", "PER CAMERA")
    enabled = _notifications_toggle(camera.name)
    motion_enabled = _motion_toggle(camera.name)
    announce_only = _announce_only_toggle(camera.name)
    volume = _volume_slider(camera.name)
    _template_editor(camera.name)
    _schedule_editor(camera.name)
    if st.button(
        f"Clear all overrides for {camera.name}", key=f"clear_camera_{camera.name}"
    ):
        try:
            runtime_settings.clear_camera(camera.name)
        except OSError as exc:
            st.error(f"Could not clear the overrides: {exc}")
        else:
            st.rerun()
    st.caption(
        f"Target: `{Config.NOTIFICATION_TARGET}` · "
        + ("announcements enabled" if enabled else "muted")
        + (" · direction announced" if motion_enabled else "")
        + (" · announce-only ROI" if announce_only else "")
        + f" · volume {volume}%"
    )
    _roi_editor(camera)


def _global_scope() -> None:
    """Defaults that apply to every camera without an override."""
    section_header("Defaults for every camera", "GLOBAL")
    st.caption("Each camera tab can override any of these values.")
    enabled = _notifications_toggle(None)
    motion_enabled = _motion_toggle(None)
    announce_only = _announce_only_toggle(None)
    volume = _volume_slider(None)
    _template_editor(None)
    _schedule_editor(None)
    st.caption(
        f"Target: `{Config.NOTIFICATION_TARGET}` · "
        + ("announcements enabled" if enabled else "muted")
        + (" · direction announced" if motion_enabled else "")
        + (" · announce-only ROI" if announce_only else "")
        + f" · volume {volume}%"
    )


def settings() -> None:
    """Live per-camera announcement controls, masked configuration, and notes."""
    apply_theme()
    page_header(
        "Settings",
        "CONFIG / LIVE SWITCH",
        "Announcement switches, volume, templates, broadcast schedules, and the "
        "ROI are per camera and apply immediately; other values come from .env "
        "and apply after a worker restart.",
    )

    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        cameras = []
        st.error(f"Camera configuration invalid: {exc}")

    labels = ["All cameras"] + [camera.name for camera in cameras]
    tabs = st.tabs(labels)
    with tabs[0]:
        _global_scope()
    for camera, tab in zip(cameras, tabs[1:], strict=False):
        with tab:
            _camera_scope(camera)

    section_header("Effective configuration", "READ ONLY")
    st.dataframe(data.config_rows(), hide_index=True, use_container_width=True)

    section_header("Data handling", "PRIVACY")
    st.markdown(
        "- Frames are sent only to the configured vision provider and its "
        "explicit fallback (`VISION_FALLBACK_PROVIDER`); the default is `none`.\n"
        "- `CAST_AUDIO_SOURCE=local` keeps speech on your network; the default "
        "`google_tts` sends the announcement text to Google Translate TTS.\n"
        "- Local-only setups use `VISION_PROVIDER=ollama` and "
        "`NOTIFICATION_TARGET=local_speaker`.\n"
        "- Set `DASHBOARD_ACCESS_TOKEN` before exposing the dashboard beyond "
        "localhost."
    )

    section_header("Retention", "LIMITS")
    st.write(
        f"Events: {Config.EVENTS_RETENTION_DAYS} days / "
        f"{Config.EVENTS_MAX_ROWS:,} rows; images: {Config.MAX_IMAGES} files / "
        f"{Config.MAX_IMAGE_BYTES // (1024 * 1024)} MB."
    )

    if st.checkbox("I understand this permanently deletes old events and captures"):
        if st.button("Prune now"):
            removed_events = _prune_events()
            removed_files = sum(
                cleanup_old_images(directory) for directory in data.capture_dirs()
            )
            st.success(f"Removed {removed_events} events and {removed_files} captures.")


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
