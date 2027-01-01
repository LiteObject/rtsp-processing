"""Unit tests for the frame processing service."""

import asyncio
import os
import time
from datetime import date

import numpy as np
import pytest

from src import services
from src.config import Config
from src.event_schema import EventType


class RecordingBroadcaster:
    """Capture emitted events instead of touching the global event store."""

    def __init__(self):
        self.events = []
        self.cameras = []

    def emit(self, event_type, data, frame_id=None, camera=None):
        self.events.append(
            (EventType(event_type).value, data, frame_id))
        self.cameras.append(camera)

    def get_recent_events(self, limit=50):
        return []

    def cleanup(self):
        pass


class RecordingDispatcher:
    """Stub notification dispatcher; no TTS or Chromecast calls."""

    def __init__(self, *args, **kwargs):
        self.messages = []
        self.volumes = []

    async def notify(self, message, target=None, volume=None):
        self.messages.append((message, target))
        self.volumes.append(volume)
        return True

    def cleanup(self):
        pass


@pytest.fixture
def service(configured):
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    return processing, recorder


def _frame():
    return np.zeros((16, 16, 3), dtype=np.uint8)


def _events_of(recorder, event_type, status=None):
    return [data for kind, data, _frame_id in recorder.events
            if kind == event_type and (status is None or data.get("status") == status)]


@pytest.mark.anyio
async def test_yolo_rejection_emits_detection_event(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: False)

    assert await processing.process_frame_async(_frame()) is False
    assert _events_of(recorder, "detection", "no_person")
    assert _events_of(recorder, "detection", "no_person")[-1]["reason"] == (
        "no_person")


@pytest.mark.anyio
async def test_person_box_below_minimum_height_is_rejected(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 10, 12, 12)])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is False

    detection = _events_of(recorder, "detection", "no_person")[-1]
    assert detection["reason"] == "too_small"


@pytest.mark.anyio
async def test_person_box_outside_roi_is_rejected(configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_ROI", "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0")
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 10, 30, 40)])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is False

    detection = _events_of(recorder, "detection", "no_person")[-1]
    assert detection["reason"] == "outside_roi"


@pytest.mark.anyio
async def test_announce_only_roi_keeps_outside_captures_silent(
        configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_ROI", "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0")
    monkeypatch.setattr(Config, "YOLO_ROI_ANNOUNCE_ONLY", True)
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder)
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 10, 30, 40)])

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "A person is on the far sidewalk."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()

    assert dispatcher.messages == []
    assert _events_of(recorder, "detection", "person_outside_roi")
    assert _events_of(recorder, "analysis")[-1]["status"] == "completed"
    detected = _events_of(recorder, "image", "detected")[-1]
    assert os.path.exists(detected["path"])


@pytest.mark.anyio
async def test_announce_only_roi_still_announces_inside_the_roi(
        configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_ROI", "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0")
    monkeypatch.setattr(Config, "YOLO_ROI_ANNOUNCE_ONLY", True)
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder)
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 60, 30, 90)])

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is at the steps."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()

    assert dispatcher.messages[-1][0] == (
        "Person detected: Someone is at the steps.")
    assert _events_of(recorder, "detection", "person_confirmed")
    assert not _events_of(recorder, "detection", "person_outside_roi")


@pytest.mark.anyio
async def test_animal_only_frame_is_dot_only_no_llm_no_notify_no_image(
        service, monkeypatch):
    from src.computer_vision import LabeledBox

    processing, recorder = service
    calls = {"analyzer": 0}

    async def forbidden_analyzer(*args, **kwargs):
        calls["analyzer"] += 1
        return {"status": "person", "announcement": "should not happen"}

    monkeypatch.setattr(processing, "_analyzer", forbidden_analyzer)
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [LabeledBox(box=(10, 60, 30, 90), label="dog")])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is False
    await processing.drain_notifications()

    assert calls["analyzer"] == 0
    assert processing.dispatcher.messages == []
    assert not _events_of(recorder, "image")
    assert not _events_of(recorder, "analysis")
    animals = _events_of(recorder, "detection", "animal_subject")
    assert animals and animals[-1]["subject"] == "animal"
    assert animals[-1]["raw_subject"] == "dog"
    assert animals[-1]["method"] == "yolo"


@pytest.mark.anyio
async def test_small_animal_passes_without_person_min_height(
        configured, monkeypatch):
    from src.computer_vision import LabeledBox

    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    # 2px-tall box: below the person min-height floor, fine for an animal.
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [LabeledBox(box=(10, 10, 12, 12), label="cat")])
    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is False
    assert _events_of(recorder, "detection", "animal_subject")


@pytest.mark.anyio
async def test_animal_outside_roi_is_rejected(configured, monkeypatch):
    from src.computer_vision import LabeledBox

    monkeypatch.setattr(Config, "YOLO_ROI", "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0")
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [LabeledBox(box=(10, 10, 30, 40), label="dog")])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is False
    assert not _events_of(recorder, "detection", "animal_subject")


@pytest.mark.anyio
async def test_animal_persistence_and_event_throttle(configured, monkeypatch):
    from src.computer_vision import LabeledBox

    monkeypatch.setattr(Config, "YOLO_MIN_HITS", 2)
    monkeypatch.setattr(Config, "YOLO_HIT_WINDOW", 3)
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [LabeledBox(box=(10, 60, 30, 90), label="dog")])
    frame = np.zeros((100, 100, 3), dtype=np.uint8)

    await processing.process_frame_async(frame)
    assert not _events_of(recorder, "detection", "animal_subject"), (
        "first hit must wait for persistence")
    await processing.process_frame_async(frame)
    assert len(_events_of(recorder, "detection", "animal_subject")) == 1
    # Immediate repeats are throttled well under the 15s dashboard hold.
    await processing.process_frame_async(frame)
    await processing.process_frame_async(frame)
    assert len(_events_of(recorder, "detection", "animal_subject")) == 1


@pytest.mark.anyio
async def test_animal_throttle_is_generic_across_species(
        configured, monkeypatch):
    from src.computer_vision import LabeledBox

    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder)
    labels = iter(["cat", "dog", "elephant", "horse"])
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [LabeledBox(
            box=(10, 60, 30, 90), label=next(labels))])
    frame = np.zeros((100, 100, 3), dtype=np.uint8)

    for _ in labels:
        await processing.process_frame_async(frame)

    animals = _events_of(recorder, "detection", "animal_subject")
    assert len(animals) == 1
    assert animals[0]["subject"] == "animal"


@pytest.mark.anyio
async def test_mixed_person_and_animal_runs_person_pipeline_once(
        service, monkeypatch):
    from src.computer_vision import LabeledBox

    processing, recorder = service
    calls = {"analyzer": 0}

    async def person(*args, **kwargs):
        calls["analyzer"] += 1
        return {"person_present": True, "status": "person",
                "announcement": "A person at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)
    monkeypatch.setattr(
        processing, "_detector",
        lambda *a, **k: [
            LabeledBox(box=(10, 10, 30, 90), label="person"),
            LabeledBox(box=(50, 60, 70, 90), label="dog"),
        ])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()

    assert calls["analyzer"] == 1
    assert len(processing.dispatcher.messages) == 1
    assert _events_of(recorder, "detection", "person_confirmed")
    assert _events_of(recorder, "detection", "animal_subject")


@pytest.mark.anyio
async def test_legacy_plain_box_detector_still_counts_as_person(
        service, monkeypatch):
    processing, recorder = service

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "A person at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 10, 30, 90)])

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()
    assert _events_of(recorder, "detection", "person_confirmed")
    assert not _events_of(recorder, "detection", "animal_subject")


@pytest.mark.anyio
async def test_analysis_error_keeps_image(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def failing_analysis(*args, **kwargs):
        return {"person_present": None,
                "description": "Analysis failed: boom",
                "status": "error"}

    monkeypatch.setattr(processing, "_analyzer", failing_analysis)

    assert await processing.process_frame_async(_frame()) is False

    saved = _events_of(recorder, "image", "saved")[-1]
    assert os.path.exists(saved["path"])
    failure = _events_of(recorder, "analysis", "error")[-1]
    assert failure["path"] == saved["path"]


@pytest.mark.anyio
async def test_unconfirmed_person_removes_image(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def no_person(*args, **kwargs):
        return {"person_present": False,
                "description": "No person detected.",
                "status": "no_person"}

    monkeypatch.setattr(processing, "_analyzer", no_person)

    assert await processing.process_frame_async(_frame()) is False

    saved = _events_of(recorder, "image", "saved")[-1]
    assert not os.path.exists(saved["path"])
    assert _events_of(recorder, "detection", "person_not_confirmed")


@pytest.mark.anyio
async def test_confirmed_person_renames_image_and_notifies(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "description": "Person at the door.",
                "status": "person"}

    monkeypatch.setattr(processing, "_analyzer", person)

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
async def test_muted_announcements_skip_the_dispatcher(service, monkeypatch):
    """Disabling notifications in settings suppresses the dispatch, not analysis."""
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "status": "person",
                "announcement": "Someone is at the door.",
                "description": "Someone is at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)
    monkeypatch.setattr(
        services.runtime_settings, "notifications_enabled", lambda *a, **k: False)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    assert processing.dispatcher.messages == []
    muted = _events_of(recorder, "notification", "muted")[-1]
    assert muted["success"] is False
    assert muted["message"] == "Person detected: Someone is at the door."
    assert muted["path"].endswith("_Detected.jpg")
    assert _events_of(recorder, "image", "detected")


@pytest.mark.anyio
async def test_outside_schedule_skips_the_dispatcher(configured, monkeypatch):
    """The broadcast schedule silences announcements but keeps analysis."""
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="front")
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "status": "person",
                "announcement": "Someone is at the door.",
                "description": "Someone is at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)
    checked = []

    def outside_schedule(camera=None, now=None):
        checked.append(camera)
        return False

    monkeypatch.setattr(
        services.runtime_settings, "notifications_allowed_now", outside_schedule)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    assert checked == ["front"]
    assert processing.dispatcher.messages == []
    scheduled_out = _events_of(
        recorder, "notification", "outside_schedule")[-1]
    assert scheduled_out["success"] is False
    assert scheduled_out["message"] == "Person detected: Someone is at the door."
    assert scheduled_out["path"].endswith("_Detected.jpg")
    assert recorder.cameras[-1] == "front"
    assert _events_of(recorder, "image", "detected")


@pytest.mark.anyio
async def test_repeated_track_is_throttled(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "status": "person",
                "announcement": "Someone is at the door.",
                "description": "Someone is at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)
    processing._throttle = services.AnalysisThrottle(60, 60)

    assert await processing.process_frame_async(_frame()) is True
    assert await processing.process_frame_async(_frame()) is False
    await processing.drain_notifications()

    skipped = _events_of(recorder, "analysis_skipped")
    assert skipped
    assert skipped[-1]["reason"] == "cooldown"


@pytest.mark.anyio
async def test_slow_notification_does_not_hold_the_frame_task(service, monkeypatch):
    processing, _recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "description": "Person at the door.",
                "status": "person"}

    class SlowDispatcher:
        def __init__(self):
            self.messages = []

        async def notify(self, message, target=None, volume=None):
            self.messages.append(message)
            await asyncio.sleep(1.0)
            return True

        def cleanup(self):
            pass

    monkeypatch.setattr(processing, "_analyzer", person)
    processing.dispatcher = SlowDispatcher()

    started = time.monotonic()
    assert await processing.process_frame_async(_frame()) is True
    elapsed = time.monotonic() - started

    assert elapsed < 0.5, f"frame task waited for the broadcast ({elapsed:.2f}s)"
    assert processing._notification_tasks, "announcement was not scheduled"

    await processing.aclose()


@pytest.mark.anyio
async def test_completed_analysis_emits_token_telemetry(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"status": "person", "description": "Someone at the door.",
                "announcement": "Someone at the door.", "provider": "deepseek",
                "model": "deepseek-flash", "latency_ms": 120.0,
                "input_tokens": 300, "output_tokens": 20}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    analysis = _events_of(recorder, "analysis")[-1]
    assert analysis["status"] == "completed"
    assert analysis["provider"] == "deepseek"
    assert analysis["input_tokens"] == 300
    assert processing._tokens_used_today == 320


@pytest.mark.anyio
async def test_token_budget_skips_further_analyses(service, monkeypatch):
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)
    monkeypatch.setattr(processing.config, "DAILY_TOKEN_BUDGET", 1000)
    processing._token_day = date.today()
    processing._tokens_used_today = 1000

    async def person(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("analysis ran past the token budget")

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is False
    skipped = _events_of(recorder, "analysis_skipped")[-1]
    assert skipped["reason"] == "token_budget"


def test_token_budget_resets_on_a_new_day(service):
    processing, _recorder = service
    processing.config.DAILY_TOKEN_BUDGET = 500
    processing._token_day = date(2020, 1, 1)
    processing._tokens_used_today = 500

    assert processing._within_token_budget() is True
    assert processing._tokens_used_today == 0


@pytest.mark.anyio
async def test_events_are_tagged_with_the_camera(configured, monkeypatch):
    recorder = RecordingBroadcaster()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="front")
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "status": "person",
                "announcement": "Someone is at the door.",
                "description": "Someone is at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    assert recorder.cameras
    assert set(recorder.cameras) == {"front"}
    detected = _events_of(recorder, "image", "detected")[-1]
    assert os.path.join("front", "") in detected["path"]
    assert os.path.exists(detected["path"])


@pytest.mark.anyio
async def test_camera_name_is_used_in_the_default_message(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://front/stream"},'
        '{"name":"back","url":"rtsp://back/stream"}]')
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder, camera="front")
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True,
                "status": "person",
                "announcement": "Someone is at the door."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    assert dispatcher.messages[-1][0] == (
        "Person detected at front: Someone is at the door.")


@pytest.mark.anyio
async def test_token_budget_is_shared_between_services(configured, monkeypatch):
    budget = services.TokenBudget(lambda: 10)
    recorder = RecordingBroadcaster()
    first = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder,
        token_budget=budget, close_dispatcher=False)
    second = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=RecordingBroadcaster(),
        token_budget=budget, close_dispatcher=False)
    monkeypatch.setattr(first, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "description": "Someone", "input_tokens": 6,
                "output_tokens": 4}

    monkeypatch.setattr(first, "_analyzer", person)

    assert await first.process_frame_async(_frame()) is True
    assert second._tokens_used_today == 10
    assert second._within_token_budget() is False


@pytest.mark.anyio
async def test_short_announcement_is_spoken_instead_of_the_full_description(
        service, monkeypatch):
    """The Google Home hears the short announcement, never the long description."""
    processing, recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)

    async def person(*args, **kwargs):
        return {"status": "person",
                "person_present": True,
                "announcement": "Someone is at the door.",
                "description": "A person in a blue jacket carrying a parcel is "
                               "standing at the front door in the afternoon sun."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    spoken = processing.dispatcher.messages[-1][0]
    assert spoken == "Person detected: Someone is at the door."
    assert "blue jacket" not in spoken

    notification = _events_of(recorder, "notification")[-1]
    assert notification["message"] == spoken


@pytest.mark.anyio
async def test_broadcast_template_controls_the_spoken_phrase(service, monkeypatch):
    processing, _recorder = service
    monkeypatch.setattr(processing, "_detector", lambda *a, **k: True)
    monkeypatch.setattr(processing.config, "BROADCAST_MESSAGE_TEMPLATE",
                        "Heads up: {announcement}")

    async def person(*args, **kwargs):
        return {"status": "person",
                "person_present": True,
                "announcement": "Someone is at the door.",
                "description": "Long description that must not be spoken."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(_frame()) is True
    await processing.drain_notifications()

    assert processing.dispatcher.messages[-1][0] == (
        "Heads up: Someone is at the door.")


@pytest.mark.anyio
async def test_burst_motion_is_appended_to_the_announcement(
        configured, monkeypatch):
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    responses = iter([[(10, 10, 30, 50)], [(10, 2, 30, 58)]])
    frames = [(np.zeros((100, 100, 3), dtype=np.uint8), 1)]
    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder,
        detector=lambda *a, **k: next(responses),
        frame_source=lambda: frames.pop(0),
    )
    monkeypatch.setattr(processing.config, "MOTION_BURST_FRAMES", 2)
    monkeypatch.setattr(processing.config, "MOTION_BURST_INTERVAL", 0.0)

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is at the steps."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()

    assert dispatcher.messages[-1][0] == (
        "Person detected: Someone is at the steps. "
        "The person is approaching the camera.")
    confirmed = _events_of(recorder, "detection", "person_confirmed")[-1]
    assert "approaching the camera" in confirmed["description"]


@pytest.mark.anyio
async def test_motion_switch_off_skips_the_burst(configured, monkeypatch):
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    calls = []

    def detector(*args, **kwargs):
        calls.append(1)
        return [(10, 10, 30, 50)]

    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder, detector=detector,
        frame_source=lambda: (np.zeros((100, 100, 3), dtype=np.uint8), 2),
    )
    monkeypatch.setattr(
        services.runtime_settings, "motion_detection_enabled",
        lambda camera=None: False)

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is at the steps."}

    monkeypatch.setattr(processing, "_analyzer", person)

    assert await processing.process_frame_async(
        np.zeros((100, 100, 3), dtype=np.uint8)) is True
    await processing.drain_notifications()

    assert len(calls) == 1
    assert dispatcher.messages[-1][0] == (
        "Person detected: Someone is at the steps.")


@pytest.mark.anyio
async def test_mute_switch_is_per_camera(configured, monkeypatch):
    recorder = RecordingBroadcaster()
    runtime_settings = services.runtime_settings
    runtime_settings.set_notifications_enabled(False, "front")

    front = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="front")
    back = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="back")

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is at the steps."}

    for processing in (front, back):
        monkeypatch.setattr(
            processing, "_detector", lambda *a, **k: [(10, 10, 30, 50)])
        monkeypatch.setattr(processing, "_analyzer", person)

    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    assert await front.process_frame_async(frame) is True
    assert await back.process_frame_async(frame) is True
    await front.drain_notifications()
    await back.drain_notifications()

    assert front.dispatcher.messages == []
    assert back.dispatcher.messages[-1][0] == (
        "Person detected: Someone is at the steps.")


@pytest.mark.anyio
async def test_template_and_volume_are_per_camera(configured, monkeypatch):
    recorder = RecordingBroadcaster()
    runtime_settings = services.runtime_settings
    runtime_settings.set_message_template("Front cam: {desc}", "front")
    runtime_settings.set_chromecast_volume(0.25, "front")

    front = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="front")
    back = services.AsyncRTSPProcessingService(
        dispatcher=RecordingDispatcher(), event_sink=recorder, camera="back")

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is at the steps."}

    for processing in (front, back):
        monkeypatch.setattr(
            processing, "_detector", lambda *a, **k: [(10, 10, 30, 50)])
        monkeypatch.setattr(processing, "_analyzer", person)

    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    assert await front.process_frame_async(frame) is True
    assert await back.process_frame_async(frame) is True
    await front.drain_notifications()
    await back.drain_notifications()

    assert front.dispatcher.messages[-1][0] == (
        "Front cam: Someone is at the steps.")
    assert front.dispatcher.volumes[-1] == 0.25
    assert back.dispatcher.messages[-1][0] == (
        "Person detected: Someone is at the steps.")
    assert back.dispatcher.volumes[-1] == 0.5  # BROADCAST_VOLUME in the fixture


@pytest.mark.anyio
async def test_dashboard_roi_edit_applies_without_restart(
        configured, monkeypatch):
    recorder = RecordingBroadcaster()
    dispatcher = RecordingDispatcher()
    processing = services.AsyncRTSPProcessingService(
        dispatcher=dispatcher, event_sink=recorder, camera="front")
    monkeypatch.setattr(
        processing, "_detector", lambda *a, **k: [(10, 10, 30, 40)])

    async def person(*args, **kwargs):
        return {"person_present": True, "status": "person",
                "announcement": "Someone is on the sidewalk."}

    monkeypatch.setattr(processing, "_analyzer", person)
    frame = np.zeros((100, 100, 3), dtype=np.uint8)

    # No ROI yet: the first capture announces normally.
    assert await processing.process_frame_async(frame) is True
    await processing.drain_notifications()
    assert dispatcher.messages

    runtime_settings = services.runtime_settings
    runtime_settings.set_camera_roi(
        "front", "0.0,0.7;1.0,0.7;1.0,1.0;0.0,1.0")
    runtime_settings.set_announce_roi_only(True, "front")

    # Live policy edit: capture + analysis continue, the announcement stops.
    dispatcher.messages.clear()
    assert await processing.process_frame_async(frame) is True
    await processing.drain_notifications()
    assert dispatcher.messages == []
    assert _events_of(recorder, "detection", "person_outside_roi")

    # Turning announce-only off makes the ROI gate the pipeline again.
    runtime_settings.set_announce_roi_only(False, "front")
    assert await processing.process_frame_async(frame) is False
    assert _events_of(recorder, "detection", "no_person")[-1]["reason"] == (
        "outside_roi")


def test_motion_sentence_survives_the_tts_limit():
    announcement = (
        "A tall person in a bright yellow raincoat carrying an umbrella is "
        "walking past the front steps.")

    combined = services._compose_announcement(
        announcement, "The person is approaching the door.", 60)

    assert combined.endswith("The person is approaching the door.")
    assert len(combined) <= 60
