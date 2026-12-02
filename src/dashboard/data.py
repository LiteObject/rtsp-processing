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
from src.event_schema import get_image_path
from src.event_store import EventStore, StoreUnavailable

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SECRET_NAMES = {
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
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


def format_datetime_friendly(value: Any) -> str:
    """Render a datetime (or ISO string) as ``Jan 02, 06:45:30 PM``."""
    if value is None:
        return "None"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    return value.strftime("%b %d, %I:%M:%S %p")


def mask_value(name: str, value: Any) -> str:
    """Hide secrets and credentials in the settings view."""
    if value is None or value == "":
        return "not set"
    if name == "RTSP_URL":
        from src.app import mask_url

        return mask_url(str(value)) or "not set"
    if name in _SECRET_NAMES:
        text = str(value)
        return "***" if len(text) <= 8 else f"***{text[-4:]}"
    return str(value)


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    """Estimate spend from configured per-million prices (0 when unpriced)."""
    return (
        (int(input_tokens or 0) / 1_000_000) * Config.VISION_INPUT_PRICE_PER_M
        + (int(output_tokens or 0) / 1_000_000)
        * Config.VISION_OUTPUT_PRICE_PER_M
    )


def config_rows() -> list[dict[str, str]]:
    """Return the effective, masked configuration for the settings page."""
    names = [
        "RTSP_URL", "NOTIFICATION_TARGET", "GOOGLE_DEVICE_NAME",
        "BROADCAST_VOLUME", "SPEECH_RATE", "CAST_AUDIO_SOURCE",
        "VISION_PROVIDER", "VISION_FALLBACK_PROVIDER", "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY", "DASHBOARD_ACCESS_TOKEN",
        "OPENAI_MODEL", "OLLAMA_MODEL", "DEEPSEEK_MODEL",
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
    rows = []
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
                search: Optional[str] = None) -> list[dict[str, Any]]:
    """Load events from the store, falling back to the JSON snapshot."""
    if store is None:
        events = _json_fallback(limit)
        if event_type:
            events = [e for e in events if e.get("type") == event_type]
        if search:
            needle = search.casefold()
            events = [e for e in events
                      if needle in json.dumps(e.get("data", {}), default=str).casefold()]
        return events
    return store.recent(limit=limit, after_id=after_id,
                        event_type=event_type, status=status, search=search)


def _event_fields(event: dict[str, Any]) -> dict[str, str]:
    """Extract the shared presentation fields for one event."""
    data = event.get("data", {})
    status = data.get("status") or data.get("reason") or ""
    detail = (data.get("description") or data.get("message")
              or data.get("method") or data.get("target") or "")
    return {
        "time": format_datetime_friendly(event.get("timestamp")),
        "type": str(event.get("type", "")).replace("_", " ").title(),
        "status": str(status),
        "detail": redact_secrets(str(detail))[:160],
        "frame": str(event.get("frame_id") or ""),
    }


def event_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Shape events for ``st.dataframe``."""
    from src.dashboard.theme import status_label

    rows = []
    for event in events:
        fields = _event_fields(event)
        rows.append({
            "Time": fields["time"],
            "Type": fields["type"],
            "Status": status_label(fields["status"]) if fields["status"] else "",
            "Detail": fields["detail"],
            "Frame": fields["frame"],
        })
    return rows


def event_feed_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Shape events for the HTML feed, keeping raw status keys for icons."""
    return [_event_fields(event) for event in events]


def image_entries(limit: int = 60) -> list[dict[str, Any]]:
    """List the newest captures with a thumbnail path when one exists."""
    directory = Path(Config.IMAGES_DIR)
    if not directory.is_dir():
        return []
    entries = []
    for path in sorted(directory.glob("capture_*.jpg"),
                       key=lambda item: item.stat().st_mtime, reverse=True)[:limit]:
        thumb = directory / ".thumbs" / path.name
        entries.append({
            "path": str(path),
            "thumbnail": str(thumb) if thumb.exists() else str(path),
            "name": path.name,
            "modified": datetime.fromtimestamp(path.stat().st_mtime),
            "size_kb": round(path.stat().st_size / 1024, 1),
            "detected": "_Detected" in path.name,
        })
    return entries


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


def message_for_image(store: Optional[EventStore],
                      image_path: str) -> Optional[str]:
    """Return the newest announcement that referenced a capture."""
    if store is None:
        return None
    event = store.latest_notification(image_path)
    if not event:
        return None
    data = event.get("data", {})
    return f"{data.get('message', '')} ({data.get('target', 'unknown')})"


def latest_capture_path() -> Optional[str]:
    """Return the newest capture for the overview page."""
    entries = image_entries(limit=1)
    return entries[0]["path"] if entries else None


def event_path(event: dict[str, Any]) -> Optional[str]:
    """Convenience wrapper around the shared payload helper."""
    return get_image_path(event.get("data", {}))
