"""Tests for atomic event persistence (UI-02)."""

import json
import threading
import time

from src.event_broadcaster import EventBroadcaster
from src.event_schema import EventType


def test_persist_writes_a_complete_document(tmp_path):
    persist_file = tmp_path / "events.json"
    broadcaster = EventBroadcaster(
        persist_file=str(persist_file), batch_interval=3600)
    broadcaster.emit(EventType.IMAGE, {"path": "a.jpg"})
    broadcaster.cleanup()

    data = json.loads(persist_file.read_text(encoding="utf-8"))

    assert data["events"][-1]["data"]["path"] == "a.jpg"
    assert list(tmp_path.glob(".events-*")) == []


def test_failed_write_keeps_the_buffer_dirty(tmp_path, monkeypatch):
    broadcaster = EventBroadcaster(
        persist_file=str(tmp_path / "events.json"), batch_interval=3600)
    broadcaster.emit(EventType.IMAGE, {"path": "a.jpg"})

    def locked(*_args, **_kwargs):
        raise OSError("file is locked")

    with monkeypatch.context() as patch:
        patch.setattr("src.event_broadcaster.os.replace", locked)
        assert broadcaster._persist_events() is False
        assert broadcaster._dirty is True

    assert broadcaster._persist_events() is True
    assert list(tmp_path.glob(".events-*")) == []
    broadcaster.cleanup()


def test_concurrent_readers_never_see_partial_json(tmp_path):
    persist_file = tmp_path / "events.json"
    writer = EventBroadcaster(
        persist_file=str(persist_file), batch_interval=3600)
    writer.emit(EventType.IMAGE, {"path": "capture_0.jpg"})
    assert writer._persist_events() is True

    stop = threading.Event()
    failures = []
    reads = []

    def read_loop():
        while not stop.is_set():
            try:
                with open(persist_file, encoding="utf-8") as handle:
                    data = json.load(handle)
                reads.append(len(data.get("events", [])))
            except FileNotFoundError:
                pass
            except PermissionError:
                # Windows denies the open while os.replace swaps the file.
                pass
            except json.JSONDecodeError as exc:  # pragma: no cover - failure
                failures.append(exc)
                return
            time.sleep(0.005)

    reader = threading.Thread(target=read_loop)
    reader.start()
    try:
        for index in range(1, 40):
            writer.emit(EventType.IMAGE, {"path": f"capture_{index}.jpg"})
            writer._persist_events()  # may lose a race on Windows; retried below
    finally:
        stop.set()
        reader.join(timeout=5)

    try:
        # Every document a reader observed was complete JSON.
        assert failures == []
        assert reads, "reader never observed the file"

        # A later write still lands with the full window.
        assert writer._persist_events() is True
        final = json.loads(persist_file.read_text(encoding="utf-8"))
        assert final["events"][-1]["data"]["path"] == "capture_39.jpg"
        assert list(tmp_path.glob(".events-*")) == []
    finally:
        writer.cleanup()


def test_loader_ignores_malformed_rows(tmp_path):
    persist_file = tmp_path / "events.json"
    persist_file.write_text(
        json.dumps({
            "events": [
                {"timestamp": "2026-01-01T00:00:00",
                 "type": "image", "data": {"path": "good.jpg"}},
                {"type": "image"},
                "not-a-dict",
            ]
        }),
        encoding="utf-8",
    )

    broadcaster = EventBroadcaster(persist_file=str(persist_file))
    events = broadcaster.get_recent_events(10)

    assert len(events) == 1
    assert events[0]["data"]["path"] == "good.jpg"
