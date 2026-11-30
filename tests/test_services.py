"""Unit tests for the frame processing service."""

import asyncio
import os
import time

import numpy as np
import pytest

from src import services
from src.event_schema import EventType


class RecordingBroadcaster:
    """Capture emitted events instead of touching the global event store."""

    def __init__(self):
        self.events = []

    def emit(self, event_type, data):
        self.events.append((EventType(event_type).value, data))

    def get_recent_events(self, limit=50):
        return []

    def cleanup(self):
        pass


class RecordingDispatcher:
    """Stub notification dispatcher; no TTS or Chromecast calls."""

    def __init__(self, *args, **kwargs):
        self.messages = []

    async def notify(self, message, target=None):
        self.messages.append((message, target))
        return True

    def cleanup(self):
        pass


@pytest.fixture
def service(configured, monkeypatch):
    monkeypatch.setattr(services, "NotificationDispatcher", RecordingDispatcher)
    recorder = RecordingBroadcaster()
    monkeypatch.setattr(services, "broadcaster", recorder)
    return services.AsyncRTSPProcessingService(), recorder


def _frame():
    return np.zeros((16, 16, 3), dtype=np.uint8)


def _events_of(recorder, event_type, status=None):
    return [data for kind, data in recorder.events
            if kind == event_type and (status is None or data.get("status") == status)]


@pytest.mark.anyio
async def test_yolo_rejection_emits_detection_event(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(services, "person_detected_yolov8_frame",
                        lambda *a, **k: False)

    assert await processing.process_frame_async(_frame()) is False
    assert _events_of(recorder, "detection", "no_person")


@pytest.mark.anyio
async def test_analysis_error_keeps_image(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(services, "person_detected_yolov8_frame",
                        lambda *a, **k: True)

    async def failing_analysis(*args, **kwargs):
        return {"person_present": None,
                "description": "Analysis failed: boom",
                "status": "error"}

    monkeypatch.setattr(services, "analyze_image_async", failing_analysis)

    assert await processing.process_frame_async(_frame()) is False

    saved = _events_of(recorder, "image", "saved")[-1]
    assert os.path.exists(saved["path"])
    failure = _events_of(recorder, "analysis", "error")[-1]
    assert failure["path"] == saved["path"]


@pytest.mark.anyio
async def test_unconfirmed_person_removes_image(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(services, "person_detected_yolov8_frame",
                        lambda *a, **k: True)

    async def no_person(*args, **kwargs):
        return {"person_present": False,
                "description": "No person detected.",
                "status": "no_person"}

    monkeypatch.setattr(services, "analyze_image_async", no_person)

    assert await processing.process_frame_async(_frame()) is False

    saved = _events_of(recorder, "image", "saved")[-1]
    assert not os.path.exists(saved["path"])
    assert _events_of(recorder, "detection", "person_not_confirmed")


@pytest.mark.anyio
async def test_confirmed_person_renames_image_and_notifies(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(services, "person_detected_yolov8_frame",
                        lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "description": "Person at the door.",
                "status": "person"}

    monkeypatch.setattr(services, "analyze_image_async", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    detected = _events_of(recorder, "image", "detected")[-1]
    assert detected["path"].endswith("_Detected.jpg")
    assert os.path.exists(detected["path"])
    assert processing.dispatcher.messages[-1][0] == (
        "Person detected: Person at the door.")

    notification = _events_of(recorder, "notification")[-1]
    assert notification["success"] is True
    assert notification["target"] == "local_speaker"
    assert notification["path"] == detected["path"]


@pytest.mark.anyio
async def test_slow_notification_does_not_hold_the_frame_task(service, monkeypatch):
    processing, _recorder = service
    monkeypatch.setattr(services, "person_detected_yolov8_frame",
                        lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "description": "Person at the door.",
                "status": "person"}

    class SlowDispatcher:
        def __init__(self):
            self.messages = []

        async def notify(self, message, target=None):
            self.messages.append(message)
            await asyncio.sleep(1.0)
            return True

        def cleanup(self):
            pass

    monkeypatch.setattr(services, "analyze_image_async", person)
    processing.dispatcher = SlowDispatcher()

    started = time.monotonic()
    assert await processing.process_frame_async(_frame()) is True
    elapsed = time.monotonic() - started

    assert elapsed < 0.5, f"frame task waited for the broadcast ({elapsed:.2f}s)"
    assert processing._notification_tasks, "announcement was not scheduled"

    await processing.aclose()
