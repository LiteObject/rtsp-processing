"""Runtime switches shared by the worker and the dashboard.

Unlike ``.env`` values, these are meant to change while the monitor runs: the
worker reads the file for every announcement, so a dashboard change applies
without a restart. Missing or unreadable files fall back to the defaults.
"""

import json
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import Config

LOGGER = logging.getLogger(__name__)

WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_SCHEDULE_START = "07:00"
DEFAULT_SCHEDULE_END = "22:00"

_DAY_ALIASES = {
    name: index
    for index, name in enumerate(WEEKDAY_NAMES)
} | {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}
_TIME_PATTERN = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _path() -> Path:
    return Path(Config.RUNTIME_SETTINGS_PATH)


def load() -> dict[str, Any]:
    """Return saved runtime settings; unreadable files fall back to defaults."""
    try:
        with _path().open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        LOGGER.warning("Ignoring unreadable runtime settings: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def save(settings: dict[str, Any]) -> None:
    """Atomically replace the settings file so readers never see a partial write."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_path = tempfile.mkstemp(
        prefix=f"{path.stem}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(settings, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _camera_entries(settings: dict[str, Any],
                    create: bool = False) -> dict[str, Any]:
    """Return the ``cameras`` mapping, creating it when asked."""
    cameras = settings.get("cameras")
    if not isinstance(cameras, dict):
        if not create:
            return {}
        cameras = {}
        settings["cameras"] = cameras
    return cameras


def _camera_entry(settings: dict[str, Any], camera: str,
                  create: bool = False) -> dict[str, Any]:
    """Return one camera's override mapping, creating it when asked."""
    cameras = _camera_entries(settings, create)
    entry = cameras.get(camera)
    if not isinstance(entry, dict):
        if not create:
            return {}
        entry = {}
        cameras[camera] = entry
    return entry


def _prune_camera(settings: dict[str, Any], camera: str,
                  entry: dict[str, Any]) -> None:
    """Drop empty camera entries and mappings so the file stays tidy."""
    if entry:
        return
    cameras = _camera_entries(settings)
    cameras.pop(camera, None)
    if not cameras:
        settings.pop("cameras", None)


def camera_setting(camera: str, key: str, default: Any) -> Any:
    """Return one per-camera override, or ``default`` when unset."""
    value = _camera_entry(load(), camera).get(key)
    return default if value is None else value


def set_camera_setting(camera: str, key: str, value: Any) -> None:
    """Persist one per-camera override."""
    settings = load()
    _camera_entry(settings, camera, create=True)[key] = value
    save(settings)


def clear_camera_setting(camera: str, key: str) -> None:
    """Remove one per-camera override so the default applies again."""
    settings = load()
    entry = _camera_entry(settings, camera)
    if key not in entry:
        return
    entry.pop(key, None)
    _prune_camera(settings, camera, entry)
    save(settings)


def clear_camera(camera: str) -> None:
    """Remove every override for one camera."""
    settings = load()
    cameras = _camera_entries(settings)
    if camera not in cameras:
        return
    cameras.pop(camera, None)
    if not cameras:
        settings.pop("cameras", None)
    save(settings)


def _global_bool(settings: dict[str, Any], key: str, default: bool) -> bool:
    value = settings.get(key)
    return value if isinstance(value, bool) else default


def notifications_enabled(camera: str | None = None) -> bool:
    """Return the announcement switch for ``camera`` (enabled unless disabled)."""
    base = _global_bool(load(), "notifications_enabled", True)
    if not camera:
        return base
    value = camera_setting(camera, "notifications_enabled", base)
    return value if isinstance(value, bool) else base


def set_notifications_enabled(enabled: bool,
                              camera: str | None = None) -> None:
    """Persist the announcement switch globally or for one camera."""
    if camera:
        set_camera_setting(camera, "notifications_enabled", bool(enabled))
        return
    settings = load()
    settings["notifications_enabled"] = bool(enabled)
    save(settings)


def _default_schedule() -> dict[str, Any]:
    """Return the always-on schedule used when nothing is configured."""
    return {
        "enabled": False,
        "days": list(WEEKDAY_NAMES),
        "start": DEFAULT_SCHEDULE_START,
        "end": DEFAULT_SCHEDULE_END,
    }


def _parse_schedule_time(value: Any) -> str | None:
    """Return an ``HH:MM`` time, or None when ``value`` is malformed."""
    if not isinstance(value, str):
        return None
    match = _TIME_PATTERN.match(value.strip())
    if not match:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _parse_schedule_day(value: Any) -> int | None:
    """Return the Monday-based weekday index for a day name, or None."""
    if not isinstance(value, str):
        return None
    return _DAY_ALIASES.get(value.strip().lower())


def _coerce_schedule(value: Any) -> dict[str, Any] | None:
    """Normalize a stored schedule; malformed values return None."""
    if not isinstance(value, dict):
        return None
    enabled = value.get("enabled", False)
    if not isinstance(enabled, bool):
        return None
    start = _parse_schedule_time(value.get("start")) or (
        DEFAULT_SCHEDULE_START if value.get("start") is None else None)
    end = _parse_schedule_time(value.get("end")) or (
        DEFAULT_SCHEDULE_END if value.get("end") is None else None)
    if start is None or end is None or start == end:
        return None
    raw_days = value.get("days")
    if raw_days is None:
        days = list(WEEKDAY_NAMES)
    else:
        if not isinstance(raw_days, (list, tuple)):
            return None
        indexes: set[int] = set()
        for raw_day in raw_days:
            index = _parse_schedule_day(raw_day)
            if index is None:
                return None
            indexes.add(index)
        days = [WEEKDAY_NAMES[index] for index in sorted(indexes)]
    return {"enabled": enabled, "days": days, "start": start, "end": end}


def notification_schedule(camera: str | None = None) -> dict[str, Any]:
    """Return the effective broadcast schedule for ``camera``.

    A camera override replaces the global schedule; missing or malformed
    values fall back to the global schedule, then to a disabled (always-on)
    default so announcements keep working until a schedule is saved.
    """
    settings = load()
    schedule = None
    if camera:
        schedule = _coerce_schedule(
            _camera_entry(settings, camera).get("notification_schedule"))
    if schedule is None:
        schedule = _coerce_schedule(settings.get("notification_schedule"))
    return schedule if schedule is not None else _default_schedule()


def set_notification_schedule(schedule: dict[str, Any],
                              camera: str | None = None) -> None:
    """Persist a broadcast schedule globally or for one camera.

    Raises:
        ValueError: if the schedule is malformed, or is enabled without days.
    """
    normalized = _coerce_schedule(schedule)
    if normalized is None:
        raise ValueError(
            "A schedule needs at least one day, a start, and an end time "
            "in HH:MM form, and the times must differ")
    if normalized["enabled"] and not normalized["days"]:
        raise ValueError("An enabled schedule needs at least one day")
    if camera:
        set_camera_setting(camera, "notification_schedule", normalized)
        return
    settings = load()
    settings["notification_schedule"] = normalized
    save(settings)


def clear_notification_schedule(camera: str | None = None) -> None:
    """Remove a schedule so the scope falls back to the global schedule."""
    if camera:
        clear_camera_setting(camera, "notification_schedule")
        return
    settings = load()
    settings.pop("notification_schedule", None)
    save(settings)


def _schedule_minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def notifications_allowed_now(camera: str | None = None,
                              now: datetime | None = None) -> bool:
    """Return True when local time ``now`` falls inside the broadcast schedule.

    Without an enabled schedule every time is allowed, preserving the
    always-on behaviour. Windows whose end is not after their start cross
    midnight and use the start day's membership.
    """
    schedule = notification_schedule(camera)
    if not schedule["enabled"]:
        return True
    if not schedule["days"]:
        return False
    moment = now or datetime.now()
    start = _schedule_minutes(schedule["start"])
    end = _schedule_minutes(schedule["end"])
    minutes = moment.hour * 60 + moment.minute
    today = moment.weekday()
    days = {WEEKDAY_NAMES.index(day) for day in schedule["days"]}
    if start < end:
        return today in days and start <= minutes < end
    yesterday = (today - 1) % 7
    return ((today in days and minutes >= start)
            or (yesterday in days and minutes < end))


def motion_detection_enabled(camera: str | None = None) -> bool:
    """Return the burst-motion switch for ``camera`` (enabled unless disabled)."""
    base = _global_bool(load(), "motion_detection_enabled", True)
    if not camera:
        return base
    value = camera_setting(camera, "motion_detection_enabled", base)
    return value if isinstance(value, bool) else base


def set_motion_detection_enabled(enabled: bool,
                                 camera: str | None = None) -> None:
    """Persist the burst-motion switch globally or for one camera."""
    if camera:
        set_camera_setting(camera, "motion_detection_enabled", bool(enabled))
        return
    settings = load()
    settings["motion_detection_enabled"] = bool(enabled)
    save(settings)


def _coerce_volume(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    level = float(value)
    return level if 0.0 <= level <= 1.0 else default


def chromecast_volume(default: float, camera: str | None = None) -> float:
    """Return the announcement volume for ``camera``, or ``default`` when unset."""
    base = _coerce_volume(load().get("chromecast_volume"), default)
    if not camera:
        return base
    return _coerce_volume(camera_setting(camera, "volume", base), base)


def set_chromecast_volume(volume: float, camera: str | None = None) -> None:
    """Persist the announcement volume globally or for one camera."""
    level = float(volume)
    if not 0.0 <= level <= 1.0:
        raise ValueError("Chromecast volume must be between 0.0 and 1.0")
    if camera:
        set_camera_setting(camera, "volume", round(level, 2))
        return
    settings = load()
    settings["chromecast_volume"] = round(level, 2)
    save(settings)


def _coerce_template(value: Any, default: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def message_template(default: str, camera: str | None = None) -> str:
    """Return the announcement template for ``camera``, or ``default``."""
    base = _coerce_template(load().get("message_template"), default)
    if not camera:
        return base
    return _coerce_template(camera_setting(camera, "message_template", base), base)


def set_message_template(template: str, camera: str | None = None) -> None:
    """Persist the announcement template; empty text restores the default."""
    text = (template or "").strip()
    if camera:
        if text:
            set_camera_setting(camera, "message_template", text)
        else:
            clear_camera_setting(camera, "message_template")
        return
    settings = load()
    if text:
        settings["message_template"] = text
    else:
        settings.pop("message_template", None)
    save(settings)


def announce_roi_only(default: bool = False,
                      camera: str | None = None) -> bool:
    """Return the announce-only-ROI switch for ``camera``."""
    base = _global_bool(load(), "announce_roi_only", default)
    if not camera:
        return base
    value = camera_setting(camera, "announce_roi_only", base)
    return value if isinstance(value, bool) else base


def set_announce_roi_only(enabled: bool,
                          camera: str | None = None) -> None:
    """Persist the announce-only-ROI switch globally or for one camera."""
    if camera:
        set_camera_setting(camera, "announce_roi_only", bool(enabled))
        return
    settings = load()
    settings["announce_roi_only"] = bool(enabled)
    save(settings)


def roi(camera: str | None = None) -> str:
    """Return the per-camera ROI spec override, or "" when unset."""
    if not camera:
        return ""
    value = camera_setting(camera, "roi", "")
    return value.strip() if isinstance(value, str) else ""


def set_camera_roi(camera: str, spec: str) -> None:
    """Persist a validated ROI polygon for one camera; empty clears it."""
    text = (spec or "").strip()
    if not text:
        clear_camera_setting(camera, "roi")
        return
    from .person_gate import parse_roi
    parse_roi(text, "YOLO_ROI")
    set_camera_setting(camera, "roi", text)


def clear_camera_roi(camera: str) -> None:
    """Remove the per-camera ROI so ``YOLO_ROI`` applies again."""
    clear_camera_setting(camera, "roi")
