"""End-to-end pipeline test with a fake camera, model, and notifier.

This exercises the real capture loop, service, typed events, and persistence
without a camera, a vision API key, or a Cast device.
"""

import asyncio
import json
import threading

import numpy as np
import pytest

from src import app
from src.config import Config
from src.event_broadcaster import EventBroadcaster
from src.notification_dispatcher import (
    NotificationDispatcher,
    NotificationTarget,
)
from src.services import AsyncRTSPProcessingService


class FakeReader:
    """Reader double that produces a new synthetic frame on every poll."""

    instances = []

    def __init__(self, rtsp_url, **kwargs):
        self.rtsp_url = rtsp_url
        self.sequence = 0
        FakeReader.instances.append(self)

    def start(self):
        return self

    def latest(self):
        self.sequence += 1
        return np.zeros((8, 8, 3), dtype=np.uint8), self.sequence

    def stop(self, timeout=None):
        pass


class FakeProvider:
    """Provider double that records announcements."""

    def __init__(self):
        self.calls = []

    async def send_notification_async(self, message, volume=None):
        self.calls.append(message)
        return True


@pytest.mark.integration
@pytest.mark.anyio
async def test_pipeline_runs_end_to_end(configured, tmp_path, monkeypatch):
    events_file = tmp_path / "events.json"
    events = EventBroadcaster(
        persist_file=str(events_file), batch_interval=3600)
    provider = FakeProvider()
    dispatcher = NotificationDispatcher(
        providers={NotificationTarget.LOCAL_SPEAKER: provider},
        default_target=NotificationTarget.LOCAL_SPEAKER,
    )

    async def fake_analyzer(image_path, **kwargs):
        return {
            "person_present": True,
            "status": "person",
            "announcement": "A person is at the door.",
            "description": "A person in a blue jacket stands by the door.",
        }

    service = AsyncRTSPProcessingService(
        dispatcher=dispatcher,
        event_sink=events,
        detector=lambda *args, **kwargs: True,
        analyzer=fake_analyzer,
    )

    FakeReader.instances = []
    monkeypatch.setattr(app, "RTSPStreamReader", FakeReader)
    monkeypatch.setattr(app, "AsyncRTSPProcessingService", lambda **kwargs: service)
    monkeypatch.setattr(Config, "CAPTURE_INTERVAL", 0.2)
    monkeypatch.setattr(Config, "MAX_CONCURRENT_TASKS", 2)

    stop = threading.Event()
    pipeline = asyncio.create_task(app.run_pipeline(stop, run_checks=False))
    await asyncio.sleep(0.7)
    stop.set()
    exit_code = await asyncio.wait_for(pipeline, timeout=5)

    assert exit_code == 0
    # Duplicate filtering lives in the dispatcher, so repeated frames announce once.
    assert provider.calls == ["Person detected: A person is at the door."]

    recent = events.get_recent_events(50)
    types = [event["type"] for event in recent]
    assert "analysis_skipped" not in types
    assert "image" in types
    assert "detection" in types
    assert "notification" in types

    confirmed = [event for event in recent
                 if event["type"] == "detection"
                 and event["data"].get("status") == "person_confirmed"]
    assert confirmed
    assert all(event.get("frame_id") for event in confirmed)

    persisted = json.loads(events_file.read_text(encoding="utf-8"))
    assert persisted["events"][-1]["type"] in {"notification", "image"}
