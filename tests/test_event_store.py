"""Unit tests for the SQLite event store."""

from datetime import datetime, timedelta

import pytest

from src.event_broadcaster import EventBroadcaster
from src.event_schema import EventType
from src.event_store import EventStore, StoreUnavailable


def _event(event_type=EventType.IMAGE.value, status="saved", path="a.jpg",
           frame_id="abc", timestamp=None):
    return {
        "timestamp": timestamp or datetime.now(),
        "type": event_type,
        "data": {"status": status, "path": path, "message": f"msg {path}"},
        "frame_id": frame_id,
        "run_id": "run-1",
    }


def test_append_and_query(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(_event())
        store.append(_event(EventType.NOTIFICATION.value, status="ok",
                            path="b.jpg"))

        recent = store.recent(limit=10)
        assert len(recent) == 2
        assert recent[0]["data"]["path"] == "b.jpg"
        assert recent[0]["run_id"] == "run-1"
        assert store.count() == 2
        assert store.type_totals()[EventType.IMAGE.value] == 1
        assert store.count(event_type="notification") == 1
        assert store.recent(event_type="notification")[0]["type"] == "notification"
        assert store.recent(search="b.jpg")[0]["data"]["path"] == "b.jpg"
    finally:
        store.close()


def test_latest_notification_and_last_error(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(_event(EventType.NOTIFICATION.value, status="sent",
                            path="capture_1.jpg"))
        store.append(_event(EventType.ANALYSIS.value, status="error",
                            path="capture_2.jpg"))

        notification = store.latest_notification("capture_1.jpg")
        assert notification["data"]["message"] == "msg capture_1.jpg"
        error = store.last_error()
        assert error["data"]["status"] == "error"
    finally:
        store.close()


def test_hourly_activity_returns_buckets(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(_event(timestamp=datetime.now()))
        activity = store.hourly_activity(hours=24)
        assert activity
        assert activity[-1]["total"] >= 1
    finally:
        store.close()


def test_prune_applies_retention_and_row_cap(tmp_path):
    store = EventStore(str(tmp_path / "events.db"),
                       retention_days=1, max_rows=100).initialize()
    try:
        store.append(_event(timestamp=datetime.now() - timedelta(days=5)))
        store.append(_event(timestamp=datetime.now()))
        store.prune()

        assert store.count() == 1
    finally:
        store.close()


def test_import_json_only_when_empty(tmp_path):
    legacy = tmp_path / "events.json"
    legacy.write_text(
        '{"events": [{"timestamp": "2026-01-01T10:00:00", "type": "image", '
        '"data": {"path": "a.jpg", "status": "saved"}}]}',
        encoding="utf-8")
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        assert store.import_json(str(legacy)) == 1
        assert store.import_json(str(legacy)) == 0
        assert store.count() == 1
    finally:
        store.close()


def test_read_only_store_cannot_append(tmp_path):
    path = str(tmp_path / "events.db")
    EventStore(path).initialize().close()
    reader = EventStore(path, read_only=True)
    try:
        with pytest.raises(RuntimeError):
            reader.append(_event())
        assert reader.count() == 0
    finally:
        reader.close()


def test_read_only_store_reports_a_missing_database(tmp_path):
    reader = EventStore(str(tmp_path / "missing.db"), read_only=True)
    with pytest.raises(StoreUnavailable):
        reader.count()


def test_broadcaster_writes_to_the_store(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    broadcaster = EventBroadcaster(
        persist_file=str(tmp_path / "events.json"),
        batch_interval=3600, store=store)
    try:
        broadcaster.emit(EventType.IMAGE, {"path": "a.jpg", "status": "saved"},
                         frame_id="frame-1", camera="front")
        recent = store.recent(limit=5)
        assert recent[0]["type"] == "image"
        assert recent[0]["frame_id"] == "frame-1"
        assert recent[0]["camera"] == "front"
        assert recent[0]["run_id"] == broadcaster.run_id
    finally:
        broadcaster.cleanup()
        store.close()


def test_token_totals_sum_analysis_payloads(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append({"timestamp": datetime.now().isoformat(),
                      "type": "analysis",
                      "data": {"status": "completed", "input_tokens": 300,
                               "output_tokens": 20}})
        store.append({"timestamp": datetime.now().isoformat(),
                      "type": "analysis",
                      "data": {"status": "completed", "input_tokens": 100,
                               "output_tokens": 5}})
        store.append({"timestamp": datetime.now().isoformat(),
                      "type": "image", "data": {"status": "saved"}})

        totals = store.token_totals()
        assert totals == {"input_tokens": 400, "output_tokens": 25}
    finally:
        store.close()


def test_token_totals_are_zero_without_analysis_rows(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        assert store.token_totals() == {"input_tokens": 0, "output_tokens": 0}
    finally:
        store.close()


def test_events_for_frame_returns_the_cycle(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(_event(EventType.IMAGE.value, path="a.jpg",
                            frame_id="frame-2"))
        store.append(_event(EventType.ANALYSIS.value, path="a.jpg",
                            frame_id="frame-2"))
        store.append(_event(EventType.IMAGE.value, path="b.jpg",
                            frame_id="frame-3"))

        events = store.events_for_frame("frame-2")

        assert [event["type"] for event in events] == ["image", "analysis"]
    finally:
        store.close()


def test_events_for_image_correlates_frame_and_name_variants(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(_event(EventType.IMAGE.value, status="saved",
                            path="images/capture_9.jpg", frame_id="frame-9"))
        store.append({"timestamp": datetime.now().isoformat(),
                      "type": "analysis",
                      "data": {"status": "completed",
                               "description": "A person at the door."},
                      "frame_id": "frame-9", "run_id": "run-1"})
        store.append(_event(EventType.IMAGE.value, status="detected",
                            path="images/capture_9_Detected.jpg",
                            frame_id="frame-9"))
        store.append(_event(EventType.NOTIFICATION.value, status="sent",
                            path="images/capture_10_Detected.jpg",
                            frame_id="frame-10"))

        events = store.events_for_image("images/capture_9_Detected.jpg")

        assert [event["type"] for event in events] == [
            "image", "analysis", "image"]
        assert all(event["frame_id"] == "frame-9" for event in events)
    finally:
        store.close()


def test_append_prunes_without_deadlocking(tmp_path):
    """Pruning every 500 appends used to re-enter a non-reentrant lock."""
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        for index in range(520):
            store.append({"timestamp": datetime.now().isoformat(),
                          "type": "image",
                          "data": {"status": "saved", "path": f"f{index}.jpg"}})
        assert store.count() == 520
    finally:
        store.close()

def test_legacy_store_gains_the_camera_column(tmp_path):
    import sqlite3

    path = tmp_path / "events.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE events ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,"
        " run_id TEXT, type TEXT NOT NULL, status TEXT, frame_id TEXT,"
        " payload TEXT NOT NULL);"
        "CREATE INDEX idx_events_ts ON events(ts);"
    )
    connection.execute(
        "INSERT INTO events (ts, run_id, type, status, frame_id, payload)"
        " VALUES (?, 'legacy', 'image', 'saved', 'f1',"
        " '{\"path\": \"a.jpg\"}')",
        (datetime.now().isoformat(),),
    )
    connection.commit()
    connection.close()

    store = EventStore(str(path)).initialize()
    try:
        legacy = store.recent(limit=5)
        assert legacy[0]["camera"] is None
        assert store.cameras() == []

        store.append(dict(_event(), camera="front"))

        assert store.cameras() == ["front"]
        assert len(store.recent(camera="front")) == 1
        assert store.recent(camera="back") == []
    finally:
        store.close()


def test_camera_totals_group_events_by_camera(tmp_path):
    store = EventStore(str(tmp_path / "events.db")).initialize()
    try:
        store.append(dict(_event(), camera="front"))
        store.append(dict(_event(), camera="front"))
        store.append(dict(_event(EventType.NOTIFICATION.value), camera="back"))

        totals = store.camera_type_totals()
        assert totals["front"][EventType.IMAGE.value] == 2
        assert totals["back"][EventType.NOTIFICATION.value] == 1

        activity = store.hourly_activity_by_camera(24)
        assert {row["camera"] for row in activity} == {"front", "back"}
    finally:
        store.close()
