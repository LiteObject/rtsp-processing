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


def test_camera_overrides_fall_back_to_global_defaults(settings_file):
    assert runtime_settings.notifications_enabled("front") is True

    runtime_settings.set_notifications_enabled(False)  # global default
    assert runtime_settings.notifications_enabled("front") is False

    runtime_settings.set_notifications_enabled(True, "front")
    assert runtime_settings.notifications_enabled("front") is True
    assert runtime_settings.notifications_enabled() is False
    assert runtime_settings.notifications_enabled("back") is False


def test_camera_motion_switch_is_isolated(settings_file):
    runtime_settings.set_motion_detection_enabled(False, "front")

    assert runtime_settings.motion_detection_enabled("front") is False
    assert runtime_settings.motion_detection_enabled("back") is True


def test_camera_volume_template_and_roi_round_trip(settings_file):
    runtime_settings.set_chromecast_volume(0.4, "front")
    runtime_settings.set_message_template("Front: {desc}", "front")
    runtime_settings.set_announce_roi_only(True, "front")
    runtime_settings.set_camera_roi(
        "front", "0.0,0.6;1.0,0.6;1.0,1.0;0.0,1.0")

    data = json.loads(settings_file.read_text(encoding="utf-8"))
    assert data["cameras"]["front"] == {
        "volume": 0.4,
        "message_template": "Front: {desc}",
        "announce_roi_only": True,
        "roi": "0.0,0.6;1.0,0.6;1.0,1.0;0.0,1.0",
    }

    assert runtime_settings.chromecast_volume(0.9, "front") == 0.4
    assert runtime_settings.chromecast_volume(0.9, "back") == 0.9
    assert runtime_settings.message_template("Default {desc}", "front") == (
        "Front: {desc}")
    assert runtime_settings.message_template("Default {desc}", "back") == (
        "Default {desc}")
    assert runtime_settings.announce_roi_only(False, "front") is True
    assert runtime_settings.roi("front") == "0.0,0.6;1.0,0.6;1.0,1.0;0.0,1.0"


def test_camera_roi_rejects_malformed_polygons(settings_file):
    with pytest.raises(ValueError):
        runtime_settings.set_camera_roi("front", "0.1,0.1;0.9,0.9")

    runtime_settings.set_camera_roi(
        "front", "0.0,0.6;1.0,0.6;1.0,1.0;0.0,1.0")
    runtime_settings.clear_camera_roi("front")

    assert runtime_settings.roi("front") == ""
    assert "cameras" not in json.loads(settings_file.read_text(encoding="utf-8"))


def test_clear_camera_removes_every_override(settings_file):
    runtime_settings.set_notifications_enabled(False, "front")
    runtime_settings.set_message_template("Front: {desc}", "front")

    runtime_settings.clear_camera("front")

    assert runtime_settings.notifications_enabled("front") is True
    assert "cameras" not in json.loads(settings_file.read_text(encoding="utf-8"))


def test_invalid_camera_values_fall_back(settings_file):
    settings_file.write_text(json.dumps({"cameras": {"front": {
        "notifications_enabled": "no",
        "volume": 3,
        "message_template": 5,
        "announce_roi_only": "yes",
    }}}), encoding="utf-8")

    assert runtime_settings.notifications_enabled("front") is True
    assert runtime_settings.chromecast_volume(0.7, "front") == 0.7
    assert runtime_settings.message_template("Default", "front") == "Default"
    assert runtime_settings.announce_roi_only(False, "front") is False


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
