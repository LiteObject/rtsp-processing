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


def notifications_enabled() -> bool:
    """Return the announcement switch (enabled unless explicitly disabled)."""
    value = load().get("notifications_enabled", True)
    return value if isinstance(value, bool) else True


def set_notifications_enabled(enabled: bool) -> None:
    """Persist the announcement switch for the running worker."""
    settings = load()
    settings["notifications_enabled"] = bool(enabled)
    save(settings)


def motion_detection_enabled() -> bool:
    """Return the burst-motion switch (enabled unless explicitly disabled)."""
    value = load().get("motion_detection_enabled", True)
    return value if isinstance(value, bool) else True


def set_motion_detection_enabled(enabled: bool) -> None:
    """Persist the burst-motion switch for the running worker."""
    settings = load()
    settings["motion_detection_enabled"] = bool(enabled)
    save(settings)


def chromecast_volume(default: float) -> float:
    """Return the announcement volume override, or ``default`` when unset."""
    value = load().get("chromecast_volume")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value) if 0.0 <= float(value) <= 1.0 else default


def set_chromecast_volume(volume: float) -> None:
    """Persist the announcement volume (0.0–1.0) for the running worker."""
    level = float(volume)
    if not 0.0 <= level <= 1.0:
        raise ValueError("Chromecast volume must be between 0.0 and 1.0")
    settings = load()
    settings["chromecast_volume"] = round(level, 2)
    save(settings)
