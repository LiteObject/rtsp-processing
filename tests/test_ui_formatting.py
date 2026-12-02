"""Unit tests for dashboard formatting and data helpers."""

import json
from datetime import datetime
from pathlib import Path

from src.dashboard import data
from src.dashboard.theme import status_label
from src.event_schema import EventType


def _event(event_type, payload, timestamp=None):
    return {
        "timestamp": timestamp or datetime.now(),
        "type": event_type,
        "data": payload,
        "frame_id": "abc123",
        "run_id": "run1",
    }


def test_format_datetime_is_friendly():
    assert data.format_datetime_friendly(
        datetime(2026, 1, 2, 18, 45, 30)) == "Jan 02, 06:45:30 PM"
    assert data.format_datetime_friendly("2026-01-02T18:45:30") == (
        "Jan 02, 06:45:30 PM")


def test_status_labels_pair_icon_and_text():
    assert "Person confirmed" in status_label("person_confirmed")
    assert status_label("person_confirmed").startswith("\u2705")


def test_event_rows_include_status_and_detail():
    rows = data.event_rows([
        _event(EventType.NOTIFICATION.value,
               {"success": True, "message": "Hello", "target": "local_speaker"}),
        _event(EventType.ANALYSIS_SKIPPED.value, {"reason": "cooldown"}),
    ])

    assert rows[0]["Detail"] == "Hello"
    assert rows[0]["Frame"] == "abc123"
    assert "Cooldown" in rows[1]["Status"]


def test_event_feed_rows_keep_raw_status_and_redact():
    rows = data.event_feed_rows([
        _event(EventType.ANALYSIS_SKIPPED.value, {"reason": "cooldown"}),
        _event(EventType.ANALYSIS.value,
               {"status": "error", "description": "bad key sk-proj-abcd1234"}),
    ])

    assert rows[0]["status"] == "cooldown"
    assert rows[0]["type"] == "Analysis Skipped"
    assert "sk-proj" not in rows[1]["detail"]
    assert "sk-***" in rows[1]["detail"]


def test_mask_value_hides_secrets():
    assert data.mask_value("OPENAI_API_KEY", "sk-1234567890") == "***7890"
    assert data.mask_value("OPENAI_API_KEY", None) == "not set"


def test_redact_secrets_hides_keys_echoed_in_errors():
    text = ("Incorrect API key provided: sk-proj-abcd1234. "
            "Authorization: Bearer abc.def.ghi; api_key=xyz123")

    redacted = data.redact_secrets(text)

    assert "sk-proj-abcd1234" not in redacted
    assert "abc.def.ghi" not in redacted
    assert "xyz123" not in redacted
    assert "sk-***" in redacted


def test_config_rows_mask_secrets_and_include_new_settings():
    rows = {row["Setting"]: row["Value"] for row in data.config_rows()}

    assert "VISION_PROVIDER" in rows
    assert "EVENTS_RETENTION_DAYS" in rows
    assert "DEEPSEEK_MODEL" in rows
    assert not rows["DEEPSEEK_API_KEY"].startswith("sk-")


def test_tail_log_returns_filtered_lines(tmp_path):
    log = tmp_path / "app.log"
    log.write_text(
        "\n".join(["a - INFO - one", "b - WARNING - two", "c - ERROR - three"]),
        encoding="utf-8")

    assert data.tail_log(str(log), lines=10) == [
        "a - INFO - one", "b - WARNING - two", "c - ERROR - three"]
    assert data.tail_log(str(log), lines=10, level="ERROR") == [
        "c - ERROR - three"]


def test_tail_log_missing_file_returns_empty(tmp_path):
    assert data.tail_log(str(tmp_path / "missing.log")) == []


def test_image_entries_prefers_the_thumbnail(tmp_path, monkeypatch):
    from src.config import Config

    images = tmp_path / "images"
    (images / ".thumbs").mkdir(parents=True)
    capture = images / "capture_1_Detected.jpg"
    capture.write_bytes(b"x")
    (images / ".thumbs" / capture.name).write_bytes(b"y")
    monkeypatch.setattr(Config, "IMAGES_DIR", str(images))

    entries = data.image_entries()

    assert entries[0]["name"] == capture.name
    assert Path(entries[0]["thumbnail"]).parent.name == ".thumbs"
    assert entries[0]["detected"] is True


def test_load_events_falls_back_to_events_json(monkeypatch, tmp_path):
    monkeypatch.setattr(data, "PROJECT_ROOT", tmp_path)
    (tmp_path / "events.json").write_text(
        json.dumps({"events": [
            {"timestamp": "2026-01-01T10:00:00", "type": "image",
             "data": {"path": "a.jpg"}},
        ]}),
        encoding="utf-8")

    events = data.load_events(None, limit=10)

    assert events
    assert events[0]["type"] == "image"
    assert isinstance(events[0]["timestamp"], datetime)
