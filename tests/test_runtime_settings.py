"""Unit tests for the shared runtime switches."""

import json

import pytest

from src import runtime_settings
from src.config import Config


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    """Redirect the switch file into tmp_path."""
    path = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(Config, "RUNTIME_SETTINGS_PATH", str(path))
    return path


def test_notifications_default_to_enabled(settings_file):
    assert not settings_file.exists()

    assert runtime_settings.notifications_enabled() is True


def test_toggle_round_trips_and_preserves_other_keys(settings_file):
    settings_file.write_text(json.dumps({"other": 1}), encoding="utf-8")

    runtime_settings.set_notifications_enabled(False)
    assert runtime_settings.notifications_enabled() is False
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {
        "notifications_enabled": False, "other": 1}

    runtime_settings.set_notifications_enabled(True)
    assert runtime_settings.notifications_enabled() is True


def test_corrupt_file_falls_back_to_enabled(settings_file):
    settings_file.write_text("{not json", encoding="utf-8")

    assert runtime_settings.notifications_enabled() is True


def test_motion_switch_defaults_to_enabled_and_round_trips(settings_file):
    assert runtime_settings.motion_detection_enabled() is True

    runtime_settings.set_motion_detection_enabled(False)
    assert runtime_settings.motion_detection_enabled() is False
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {
        "motion_detection_enabled": False}

    runtime_settings.set_motion_detection_enabled(True)
    assert runtime_settings.motion_detection_enabled() is True


def test_motion_switch_ignores_non_boolean_values(settings_file):
    settings_file.write_text(
        json.dumps({"motion_detection_enabled": "off"}), encoding="utf-8")

    assert runtime_settings.motion_detection_enabled() is True


def test_chromecast_volume_defaults_and_round_trips(settings_file):
    assert runtime_settings.chromecast_volume(0.8) == 0.8

    runtime_settings.set_chromecast_volume(0.35)
    assert runtime_settings.chromecast_volume(0.8) == 0.35


def test_chromecast_volume_ignores_invalid_values(settings_file):
    settings_file.write_text(json.dumps({"chromecast_volume": 3}),
                             encoding="utf-8")
    assert runtime_settings.chromecast_volume(0.8) == 0.8

    settings_file.write_text(json.dumps({"chromecast_volume": True}),
                             encoding="utf-8")
    assert runtime_settings.chromecast_volume(0.8) == 0.8


def test_chromecast_volume_rejects_out_of_range(settings_file):
    with pytest.raises(ValueError):
        runtime_settings.set_chromecast_volume(1.5)
