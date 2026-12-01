"""Unit tests for the shared event schema."""

from src.event_broadcaster import EventBroadcaster
from src.event_schema import EventType, get_image_path


def test_event_type_values_are_stable():
    assert [event.value for event in EventType] == [
        "detection", "image", "analysis", "notification", "analysis_skipped"]


def test_get_image_path_prefers_path_field():
    assert get_image_path({"path": "a.jpg", "filepath": "b.jpg"}) == "a.jpg"


def test_get_image_path_reads_legacy_filepath():
    assert get_image_path({"filepath": "b.jpg"}) == "b.jpg"


def test_get_image_path_returns_none_when_absent():
    assert get_image_path({}) is None
    assert get_image_path({"path": ""}) is None


def test_broadcaster_serializes_event_type_enum(tmp_path):
    broadcaster = EventBroadcaster(persist_file=str(tmp_path / "events.json"))
    try:
        broadcaster.emit(EventType.IMAGE, {"path": "a.jpg"})
        events = broadcaster.get_recent_events(10)
        assert events[-1]["type"] == "image"
    finally:
        broadcaster.cleanup()
