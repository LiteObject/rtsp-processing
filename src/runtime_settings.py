"""Runtime switches shared by the worker and the dashboard.

Unlike ``.env`` values, these are meant to change while the monitor runs: the
worker reads the file for every announcement, so a dashboard change applies
without a restart. Missing or unreadable files fall back to the defaults.
"""

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from src.config import Config

LOGGER = logging.getLogger(__name__)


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
