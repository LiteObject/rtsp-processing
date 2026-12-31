"""Unit tests for dashboard formatting and data helpers."""

import json
import os
from datetime import datetime
from pathlib import Path

from src.dashboard import data
from src.dashboard.theme import status_icon, status_label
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
    assert (
        data.format_datetime_friendly(datetime(2026, 1, 2, 18, 45, 30))
        == "Jan 02, 06:45:30 PM"
    )
    assert data.format_datetime_friendly("2026-01-02T18:45:30") == (
        "Jan 02, 06:45:30 PM"
    )


def test_status_labels_are_plain_text():
    assert status_label("person_confirmed") == "Person confirmed"
    assert status_label("no_person") == "No person"


def test_status_icon_is_compact_but_keeps_its_label():
    icon = status_icon("healthy")

    assert "check_circle" in icon
    assert 'aria-label="Healthy"' in icon
    assert 'title="Healthy"' in icon
    assert "rtsp-badge" not in icon


def test_event_table_rows_carry_material_status_icons():
    rows = data.event_table_rows(
        [
            _event(EventType.DETECTION.value, {"status": "no_person"}),
        ]
    )

    assert rows[0]["Status"] == "No person"
    assert rows[0]["Icon"].startswith("data:image/png;base64,")


def test_event_rows_include_status_and_detail():
    rows = data.event_rows(
        [
            _event(
                EventType.NOTIFICATION.value,
                {"success": True, "message": "Hello", "target": "local_speaker"},
            ),
            _event(EventType.ANALYSIS_SKIPPED.value, {"reason": "cooldown"}),
        ]
    )

    assert rows[0]["Detail"] == "Hello"
    assert rows[0]["Frame"] == "abc123"
    assert "Cooldown" in rows[1]["Status"]


def test_gate_rejection_detail_keeps_the_reason():
    rows = data.event_rows(
        [
            _event(
                EventType.DETECTION.value,
                {"status": "no_person", "method": "YOLO", "reason": "outside_roi"},
            ),
        ]
    )

    assert rows[0]["Detail"] == "YOLO · outside_roi"


def test_event_feed_rows_keep_raw_status_and_redact():
    rows = data.event_feed_rows(
        [
            _event(EventType.ANALYSIS_SKIPPED.value, {"reason": "cooldown"}),
            _event(
                EventType.ANALYSIS.value,
                {"status": "error", "description": "bad key sk-proj-abcd1234"},
            ),
        ]
    )

    assert rows[0]["status"] == "cooldown"
    assert rows[0]["type"] == "Analysis Skipped"
    assert "sk-proj" not in rows[1]["detail"]
    assert "sk-***" in rows[1]["detail"]


def test_mask_value_hides_secrets():
    assert data.mask_value("OPENAI_API_KEY", "sk-1234567890") == "***7890"
    assert data.mask_value("OPENAI_API_KEY", None) == "not set"


def test_redact_secrets_hides_keys_echoed_in_errors():
    text = (
        "Incorrect API key provided: sk-proj-abcd1234. "
        "Authorization: Bearer abc.def.ghi; api_key=xyz123"
    )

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
        encoding="utf-8",
    )

    assert data.tail_log(str(log), lines=10) == [
        "a - INFO - one",
        "b - WARNING - two",
        "c - ERROR - three",
    ]
    assert data.tail_log(str(log), lines=10, level="ERROR") == ["c - ERROR - three"]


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


def test_recent_confirmed_entries_keeps_only_the_newest_detected(tmp_path, monkeypatch):
    from src.config import Config

    images = tmp_path / "images"
    images.mkdir()
    names = [
        "capture_1.jpg",
        "capture_2_Detected.jpg",
        "capture_3_Detected.jpg",
        "capture_4_Detected.jpg",
        "capture_5_Detected.jpg",
    ]
    for index, name in enumerate(names):
        path = images / name
        path.write_bytes(b"x")
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
    monkeypatch.setattr(Config, "IMAGES_DIR", str(images))

    entries = data.recent_confirmed_entries(limit=3)

    assert [entry["name"] for entry in entries] == [
        "capture_5_Detected.jpg",
        "capture_4_Detected.jpg",
        "capture_3_Detected.jpg",
    ]
    assert all(entry["detected"] for entry in entries)


def test_capture_details_collects_detection_analysis_and_notification(tmp_path):
    from src.event_store import EventStore

    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        for event_type, payload in [
            (EventType.IMAGE, {"status": "saved", "path": "images/capture_7.jpg"}),
            (
                EventType.DETECTION,
                {"status": "person_confirmed", "description": "A person at the door."},
            ),
            (
                EventType.ANALYSIS,
                {
                    "status": "completed",
                    "description": "A person at the door.",
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "latency_ms": 1234.5,
                    "input_tokens": 300,
                    "output_tokens": 20,
                },
            ),
            (
                EventType.NOTIFICATION,
                {
                    "success": True,
                    "message": "Person detected.",
                    "target": "google_hub",
                    "path": "images/capture_7_Detected.jpg",
                },
            ),
        ]:
            store.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "type": event_type.value,
                    "data": payload,
                    "frame_id": "frame-7",
                    "run_id": "run-1",
                }
            )

        details = data.capture_details(store, "images/capture_7_Detected.jpg")
    finally:
        store.close()

    assert details["frame"] == "frame-7"
    assert details["detection"] == "A person at the door."
    assert details["analysis"]["provider"] == "deepseek"
    assert details["analysis"]["input_tokens"] == 300
    assert details["notification"]["target"] == "google_hub"
    assert details["notification"]["success"] is True


def test_event_image_path_resolves_renamed_capture_from_frame(tmp_path):
    from src.event_store import EventStore

    images = tmp_path / "images"
    images.mkdir()
    detected = images / "capture_7_Detected.jpg"
    detected.write_bytes(b"x")
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        for event_type, payload in [
            (
                EventType.ANALYSIS,
                {"status": "completed", "path": str(images / "capture_7.jpg")},
            ),
            (
                EventType.DETECTION,
                {"status": "person_confirmed", "description": "A person at the door."},
            ),
        ]:
            store.append(
                {
                    "timestamp": datetime.now().isoformat(),
                    "type": event_type.value,
                    "data": payload,
                    "frame_id": "frame-7",
                    "run_id": "run-1",
                }
            )

        analysis = store.recent(event_type="analysis")[0]
        detection = store.recent(event_type="detection")[0]

        assert data.event_image_path(store, analysis) == str(detected)
        assert data.event_image_path(store, detection) == str(detected)
    finally:
        store.close()


def test_event_image_path_is_none_without_a_saved_capture(tmp_path):
    from src.event_store import EventStore

    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(
            {
                "timestamp": datetime.now().isoformat(),
                "type": EventType.DETECTION.value,
                "data": {"status": "no_person", "method": "YOLO"},
                "frame_id": "frame-8",
                "run_id": "run-1",
            }
        )
        detection = store.recent(event_type="detection")[0]

        assert data.event_image_path(store, detection) is None
    finally:
        store.close()


def test_load_events_falls_back_to_events_json(monkeypatch, tmp_path):
    monkeypatch.setattr(data, "PROJECT_ROOT", tmp_path)
    (tmp_path / "events.json").write_text(
        json.dumps(
            {
                "events": [
                    {
                        "timestamp": "2026-01-01T10:00:00",
                        "type": "image",
                        "data": {"path": "a.jpg"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    events = data.load_events(None, limit=10)

    assert events
    assert events[0]["type"] == "image"
    assert isinstance(events[0]["timestamp"], datetime)


def test_event_rows_include_the_camera_column():
    event = _event(EventType.IMAGE.value, {"status": "saved"})
    event["camera"] = "front"

    rows = data.event_rows([event])

    assert rows[0]["Camera"] == "front"


def test_event_rows_show_a_dash_without_a_camera():
    rows = data.event_rows([_event(EventType.IMAGE.value, {"status": "saved"})])

    assert rows[0]["Camera"] == "—"


def test_image_entries_read_per_camera_folders(configured):
    from src.config import Config

    camera_dir = Path(Config.IMAGES_DIR) / "front"
    camera_dir.mkdir(parents=True)
    (camera_dir / "capture_1.jpg").write_bytes(b"jpeg")

    entries = data.image_entries()

    assert entries
    assert entries[0]["camera"] == "front"
    assert entries[0]["path"].endswith(os.path.join("front", "capture_1.jpg"))


def test_capture_dirs_lists_camera_folders(configured):
    from src.config import Config

    root = Path(Config.IMAGES_DIR)
    (root / "front").mkdir(parents=True)
    (root / "back").mkdir(parents=True)

    directories = {Path(path).name for path in data.capture_dirs()}

    assert {"front", "back"} <= directories


def test_config_rows_list_each_camera_on_its_own_row(configured, monkeypatch):
    from src.config import Config

    monkeypatch.setattr(
        Config,
        "CAMERAS",
        '[{"name":"front","url":"rtsp://user:hunter2@a/stream"},'
        '{"name":"back","url":"rtsp://user:hunter2@b/stream"}]',
    )

    camera_rows = [
        row for row in data.config_rows() if row["Setting"].startswith("CAMERAS")
    ]

    assert [row["Setting"] for row in camera_rows] == [
        "CAMERAS · front",
        "CAMERAS · back",
    ]
    assert all("***@" in row["Value"] for row in camera_rows)
    assert all("hunter2" not in row["Value"] for row in camera_rows)


def test_config_rows_note_the_single_camera_fallback(configured):
    camera_rows = [
        row for row in data.config_rows() if row["Setting"].startswith("CAMERAS")
    ]

    assert camera_rows == [{"Setting": "CAMERAS", "Value": "not set · using RTSP_URL"}]


def test_config_rows_list_the_preview_stream(configured, monkeypatch):
    from src.config import Config

    monkeypatch.setattr(
        Config,
        "CAMERAS",
        '[{"name":"front","url":"rtsp://user:hunter2@a/stream2",'
        '"preview_url":"rtsp://user:hunter2@a/stream1"}]',
    )

    camera_rows = [
        row for row in data.config_rows() if row["Setting"].startswith("CAMERAS")
    ]

    assert [row["Setting"] for row in camera_rows] == [
        "CAMERAS · front",
        "CAMERAS · front · preview",
    ]
    assert all("***@" in row["Value"] for row in camera_rows)
    assert all("hunter2" not in row["Value"] for row in camera_rows)
