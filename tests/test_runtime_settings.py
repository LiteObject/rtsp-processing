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


def test_schedule_defaults_to_always_on(settings_file):
    schedule = runtime_settings.notification_schedule()

    assert schedule == {
        "enabled": False,
        "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "start": "07:00",
        "end": "22:00",
    }
    assert runtime_settings.notifications_allowed_now()


def test_schedule_round_trips_and_normalizes(settings_file):
    runtime_settings.set_notification_schedule({
        "enabled": True,
        "days": ["Friday", "mon", "MON"],
        "start": "7:05",
        "end": "19:30",
    })

    schedule = runtime_settings.notification_schedule()
    assert schedule == {
        "enabled": True,
        "days": ["mon", "fri"],
        "start": "07:05",
        "end": "19:30",
    }
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {
        "notification_schedule": schedule}


def test_schedule_camera_override_falls_back_to_global(settings_file):
    runtime_settings.set_notification_schedule({
        "enabled": True, "days": ["mon", "tue"],
        "start": "08:00", "end": "18:00",
    })
    runtime_settings.set_notification_schedule({
        "enabled": True, "days": ["sat"],
        "start": "09:00", "end": "12:00",
    }, "front")

    assert runtime_settings.notification_schedule("front")["days"] == ["sat"]
    assert runtime_settings.notification_schedule("back")["days"] == [
        "mon", "tue"]

    runtime_settings.clear_notification_schedule("front")

    assert runtime_settings.notification_schedule("front")["days"] == [
        "mon", "tue"]
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert "front" not in stored.get("cameras", {})


def test_schedule_rejects_malformed_values(settings_file):
    with pytest.raises(ValueError):
        runtime_settings.set_notification_schedule({
            "enabled": True, "days": ["mon"],
            "start": "08:00", "end": "08:00",
        })
    with pytest.raises(ValueError):
        runtime_settings.set_notification_schedule({
            "enabled": True, "days": ["funday"],
            "start": "08:00", "end": "18:00",
        })
    with pytest.raises(ValueError):
        runtime_settings.set_notification_schedule({
            "enabled": True, "days": [],
            "start": "08:00", "end": "18:00",
        })

    assert runtime_settings.notification_schedule()["enabled"] is False


def test_malformed_stored_schedule_falls_back_to_always_on(settings_file):
    settings_file.write_text(json.dumps({
        "notification_schedule": {
            "enabled": True, "days": ["mon"], "start": "25:00", "end": "18:00",
        },
        "cameras": {"front": {"notification_schedule": "weekends"}},
    }), encoding="utf-8")

    assert runtime_settings.notification_schedule()["enabled"] is False
    assert runtime_settings.notification_schedule("front")["enabled"] is False
    assert runtime_settings.notifications_allowed_now()


def test_schedule_window_boundaries(settings_file):
    from datetime import datetime

    runtime_settings.set_notification_schedule({
        "enabled": True, "days": ["mon", "tue", "wed", "thu", "fri"],
        "start": "07:00", "end": "19:00",
    })

    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 7, 7, 0)) is True      # Monday, start
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 7, 6, 59)) is False
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 7, 19, 0)) is False    # end is exclusive
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 12, 12, 0)) is False   # Saturday


def test_overnight_schedule_uses_the_start_day(settings_file):
    from datetime import datetime

    runtime_settings.set_notification_schedule({
        "enabled": True, "days": ["fri"],
        "start": "22:00", "end": "06:00",
    })

    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 11, 22, 0)) is True     # Friday evening
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 12, 5, 59)) is True     # Saturday morning
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 12, 6, 0)) is False
    assert runtime_settings.notifications_allowed_now(
        now=datetime(2026, 12, 11, 21, 59)) is False


def test_disabled_camera_schedule_overrides_an_enabled_global(settings_file):
    from datetime import datetime

    runtime_settings.set_notification_schedule({
        "enabled": True, "days": ["mon"],
        "start": "08:00", "end": "18:00",
    })
    runtime_settings.set_notification_schedule(
        {"enabled": False}, "front")

    monday_noon = datetime(2026, 12, 7, 12, 0)
    assert runtime_settings.notification_schedule("front")["enabled"] is False
    assert runtime_settings.notifications_allowed_now("front", monday_noon) is True
    assert runtime_settings.notifications_allowed_now("back", monday_noon) is True
    assert runtime_settings.notifications_allowed_now(
        "back", datetime(2026, 12, 9, 12, 0)) is False
