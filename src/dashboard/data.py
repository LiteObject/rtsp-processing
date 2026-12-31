"""Read-only data access and formatting helpers for the dashboard.

Everything here is Streamlit-free so it can be unit-tested; the page renderers
in :mod:`src.dashboard.pages` add the widgets.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src.config import Config
from src.dashboard.icons import status_icon_url
from src.event_schema import EventType, get_image_path
from src.event_store import EventStore, StoreUnavailable

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SECRET_NAMES = {
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "MUSE_API_KEY",
    "DASHBOARD_ACCESS_TOKEN",
    "RTSP_URL",
    "GOOGLE_DEVICE_IP",
}

_SECRET_PATTERN = re.compile(
    r"\bsk-[A-Za-z0-9_*\-]{4,}|\b(Bearer)\s+[A-Za-z0-9._\-]+"
    r"|\b(api[ _\-]?key)\s*[:=]\s*\S+",
    re.IGNORECASE,
)


def redact_secrets(text: Any) -> str:
    """Hide API keys a provider may echo back inside an error message."""
    def replace(match: re.Match[str]) -> str:
        if match.group(1):
            return f"{match.group(1)} ***"
        if match.group(2):
            return f"{match.group(2)}: ***"
        return "sk-***"

    return _SECRET_PATTERN.sub(replace, str(text))


def format_datetime_friendly(value: Any, include_seconds: bool = True) -> str:
    """Render a datetime (or ISO string) as ``Jan 02, 06:45:30 PM``."""
    if value is None:
        return "None"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    pattern = "%b %d, %I:%M:%S %p" if include_seconds else "%b %d, %I:%M %p"
    return value.strftime(pattern)


def mask_value(name: str, value: Any) -> str:
    """Hide secrets and credentials in the settings view."""
    if name == "CAMERAS":
        return camera_summary()
    if value is None or value == "":
        return "not set"
    if name == "RTSP_URL":
        from src.app import mask_url

        return mask_url(str(value)) or "not set"
    if name in _SECRET_NAMES:
        text = str(value)
        return "***" if len(text) <= 8 else f"***{text[-4:]}"
    return str(value)


def camera_summary() -> str:
    """Return ``name: masked-url`` for every configured camera."""
    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        return f"invalid ({exc})"
    if not cameras:
        return "not set"
    return ", ".join(
        f"{camera.name}: {mask_value('RTSP_URL', camera.url)}"
        for camera in cameras)


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    """Estimate spend from configured per-million prices (0 when unpriced)."""
    return (
        (int(input_tokens or 0) / 1_000_000) * Config.VISION_INPUT_PRICE_PER_M
        + (int(output_tokens or 0) / 1_000_000)
        * Config.VISION_OUTPUT_PRICE_PER_M
    )


def camera_rows() -> list[dict[str, str]]:
    """Return one row per configured camera so each appears on its own line."""
    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        return [{"Setting": "CAMERAS", "Value": f"invalid ({exc})"}]
    if not Config.CAMERAS:
        return [{"Setting": "CAMERAS",
                 "Value": "not set · using RTSP_URL"}]
    rows: list[dict[str, str]] = []
    for camera in cameras:
        rows.append({"Setting": f"CAMERAS · {camera.name}",
                     "Value": mask_value("RTSP_URL", camera.url)})
        if camera.preview_url:
            rows.append({
                "Setting": f"CAMERAS · {camera.name} · preview",
                "Value": mask_value("RTSP_URL", camera.preview_url)})
    return rows


def config_rows() -> list[dict[str, str]]:
    """Return the effective, masked configuration for the settings page."""
    names = [
        "RTSP_URL", "NOTIFICATION_TARGET", "GOOGLE_DEVICE_NAME",
        "BROADCAST_VOLUME", "SPEECH_RATE", "CAST_AUDIO_SOURCE",
        "VISION_PROVIDER", "VISION_FALLBACK_PROVIDER", "DEEPSEEK_API_KEY",
        "MUSE_API_KEY", "OPENAI_API_KEY", "DASHBOARD_ACCESS_TOKEN",
        "OPENAI_MODEL", "OLLAMA_MODEL", "DEEPSEEK_MODEL", "MUSE_MODEL",
        "MUSE_BASE_URL", "MUSE_IMAGE_DETAIL",
        "DEEPSEEK_THINKING", "DEEPSEEK_IMAGE_DETAIL",
        "DESCRIPTION_MAX_CHARS", "VISION_MAX_TOKENS",
        "ANALYSIS_COOLDOWN_SECONDS", "MAX_ANALYSES_PER_HOUR",
        "DAILY_TOKEN_BUDGET", "VISION_INPUT_PRICE_PER_M",
        "VISION_OUTPUT_PRICE_PER_M",
        "CAPTURE_INTERVAL", "MAX_CONCURRENT_TASKS", "MAX_IMAGES",
        "JPEG_QUALITY", "CAPTURE_MAX_WIDTH", "MAX_IMAGE_BYTES",
        "EVENT_STORE_PATH", "EVENTS_RETENTION_DAYS", "EVENTS_MAX_ROWS",
        "LLM_TIMEOUT", "CHROMECAST_TIMEOUT", "RTSP_TIMEOUT",
        "CAST_KEEP_CONNECTION", "CAST_CONNECTION_TTL", "CAST_CONNECT_RETRIES",
    ]
    rows = camera_rows()
    for name in names:
        value = getattr(Config, name, None)
        rows.append({"Setting": name, "Value": mask_value(name, value)})
    return rows


def open_read_store() -> tuple[Optional[EventStore], Optional[str]]:
    """Return a read-only store plus an error message when unavailable."""
    store = EventStore(Config.EVENT_STORE_PATH, read_only=True)
    try:
        store.count()
    except StoreUnavailable as exc:
        return None, str(exc)
    return store, None


def _json_fallback(limit: int) -> list[dict[str, Any]]:
    """Read the legacy events.json when SQLite is unavailable."""
    path = os.path.join(PROJECT_ROOT, "events.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []

    events = []
    for index, event in enumerate(reversed(data.get("events", []))):
        if not isinstance(event, dict):
            continue
        try:
            event = dict(event)
            event["timestamp"] = datetime.fromisoformat(event["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        event.setdefault("id", -(index + 1))
        events.append(event)
        if len(events) >= limit:
            break
    return events


def load_events(store: Optional[EventStore], limit: int = 100,
                after_id: int = 0, event_type: Optional[str] = None,
                status: Optional[str] = None,
                search: Optional[str] = None,
                camera: Optional[str] = None) -> list[dict[str, Any]]:
    """Load events from the store, falling back to the JSON snapshot."""
    if store is None:
        events = _json_fallback(limit)
        if event_type:
            events = [e for e in events if e.get("type") == event_type]
        if camera:
            events = [e for e in events if e.get("camera") == camera]
        if search:
            needle = search.casefold()
            events = [e for e in events
                      if needle in json.dumps(e.get("data", {}), default=str).casefold()]
        return events
    return store.recent(limit=limit, after_id=after_id,
                        event_type=event_type, status=status, search=search,
                        camera=camera)


def event_detail(data: dict[str, Any]) -> str:
    """Return the human-readable detail for an event payload, redacted.

    Summary text wins; otherwise the method and the reason are joined so a
    gate rejection reads "YOLO · outside_roi" instead of hiding the reason.
    """
    text = data.get("description") or data.get("message")
    if text:
        return redact_secrets(str(text))
    parts = (data.get("method"), data.get("reason"), data.get("target"))
    return redact_secrets(" · ".join(str(part) for part in parts if part))


def _event_fields(event: dict[str, Any]) -> dict[str, str]:
    """Extract the shared presentation fields for one event."""
    data = event.get("data", {})
    status = data.get("status") or data.get("reason") or ""
    return {
        "time": format_datetime_friendly(event.get("timestamp")),
        "type": str(event.get("type", "")).replace("_", " ").title(),
        "camera": str(event.get("camera") or ""),
        "status": str(status),
        "detail": event_detail(data)[:160],
        "frame": str(event.get("frame_id") or ""),
    }


def _event_row(event: dict[str, Any],
               include_icon: bool = False) -> dict[str, str]:
    """Shape one event for a dataframe, optionally with a status icon."""
    from src.dashboard.theme import status_label

    fields = _event_fields(event)
    row = {
        "Time": fields["time"],
        "Type": fields["type"],
    }
    if include_icon:
        row["Icon"] = (status_icon_url(fields["status"])
                       if fields["status"] else "")
    row.update({
        "Status": status_label(fields["status"]) if fields["status"] else "",
        "Camera": fields["camera"] or "—",
        "Detail": fields["detail"],
        "Frame": fields["frame"],
    })
    return row


def event_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Shape events for ``st.dataframe``."""
    return [_event_row(event) for event in events]


def event_table_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Shape events for the selectable live table with status icons."""
    return [_event_row(event, include_icon=True) for event in events]


def event_feed_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Shape events for the HTML feed, keeping raw status keys for icons."""
    return [_event_fields(event) for event in events]


def camera_from_path(image_path: str) -> Optional[str]:
    """Return the camera folder for a capture, or None for legacy flat files."""
    root = Path(Config.IMAGES_DIR).resolve()
    path = Path(image_path).resolve()
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None
    return relative.parts[0] if len(relative.parts) > 1 else None


def capture_dirs() -> list[str]:
    """Return the root image folder plus one sub-folder per camera."""
    root = Path(Config.IMAGES_DIR)
    if not root.is_dir():
        return []
    directories = [str(root)]
    directories.extend(str(path) for path in root.iterdir()
                       if path.is_dir() and path.name != ".thumbs")
    return directories


def _capture_paths(directory: Path) -> list[Path]:
    """Return captures in the legacy flat layout and per-camera sub-folders."""
    paths = list(directory.glob("capture_*.jpg"))
    paths.extend(path for path in directory.glob("*/capture_*.jpg")
                 if path.parent.name != ".thumbs")
    return paths


def image_entries(limit: int = 60,
                  detected_only: bool = False) -> list[dict[str, Any]]:
    """List the newest captures with a thumbnail path when one exists.

    With ``detected_only`` only frames the vision model confirmed are
    returned, which is what the overview's recent row shows.
    """
    directory = Path(Config.IMAGES_DIR)
    if not directory.is_dir():
        return []
    paths = _capture_paths(directory)
    if detected_only:
        paths = [path for path in paths if "_Detected" in path.name]
    entries = []
    for path in sorted(paths, key=lambda item: item.stat().st_mtime,
                       reverse=True)[:limit]:
        thumb = path.parent / ".thumbs" / path.name
        entries.append({
            "path": str(path),
            "thumbnail": str(thumb) if thumb.exists() else str(path),
            "name": path.name,
            "camera": path.parent.name if path.parent != directory else None,
            "modified": datetime.fromtimestamp(path.stat().st_mtime),
            "size_kb": round(path.stat().st_size / 1024, 1),
            "detected": "_Detected" in path.name,
        })
    return entries


def recent_confirmed_entries(limit: int = 3) -> list[dict[str, Any]]:
    """Return the newest captures confirmed by the vision model."""
    return image_entries(limit=limit, detected_only=True)


def tail_log(path: str, lines: int = 200,
             level: Optional[str] = None) -> list[str]:
    """Return the last ``lines`` log lines, optionally filtered by level."""
    if not os.path.exists(path):
        return []
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        block = min(size, max(4096, lines * 200))
        handle.seek(-block, os.SEEK_END)
        raw = handle.read().decode("utf-8", errors="replace").splitlines()
    selected = raw[-lines:]
    if level:
        selected = [line for line in selected if f" - {level} - " in line]
    return selected


def capture_details(store: Optional[EventStore],
                    image_path: str) -> dict[str, Any]:
    """Collect the detection, analysis, and announcement for one capture."""
    details: dict[str, Any] = {
        "frame": None,
        "detection": None,
        "analysis": {},
        "notification": {},
    }
    if store is None:
        return details
    for event in store.events_for_image(image_path,
                                        camera=camera_from_path(image_path)):
        payload = event.get("data") or {}
        if event.get("frame_id") and not details["frame"]:
            details["frame"] = event["frame_id"]
        event_type = event.get("type")
        if (event_type == EventType.DETECTION.value
                and payload.get("status") == "person_confirmed"):
            details["detection"] = payload.get("description")
        elif (event_type == EventType.ANALYSIS.value
              and payload.get("status") == "completed"):
            details["analysis"] = {
                "description": payload.get("description"),
                "provider": payload.get("provider"),
                "model": payload.get("model"),
                "latency_ms": payload.get("latency_ms"),
                "input_tokens": payload.get("input_tokens"),
                "output_tokens": payload.get("output_tokens"),
            }
        elif event_type == EventType.NOTIFICATION.value:
            details["notification"] = {
                "success": payload.get("success"),
                "message": payload.get("message"),
                "target": payload.get("target"),
                "status": payload.get("status"),
            }
    return details


def event_path(event: dict[str, Any]) -> Optional[str]:
    """Convenience wrapper around the shared payload helper."""
    return get_image_path(event.get("data", {}))


def event_image_path(store: Optional[EventStore],
                     event: dict[str, Any]) -> Optional[str]:
    """Return an existing capture path for an event.

    Confirmed captures are renamed to ``*_Detected.jpg`` after analysis, so an
    analysis event's stored path may no longer exist. The frame id links every
    event in the cycle, which also covers detections that omit the path.
    """
    candidates: list[str] = []

    def add(path: Optional[str]) -> None:
        if not path:
            return
        candidates.append(path)
        stem, ext = os.path.splitext(path)
        candidates.append(f"{stem}_Detected{ext}")

    add(event_path(event))
    frame_id = event.get("frame_id")
    if store is not None and frame_id:
        for frame_event in reversed(store.events_for_frame(frame_id)):
            add(event_path(frame_event))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None
