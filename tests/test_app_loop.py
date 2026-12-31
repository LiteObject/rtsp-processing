"""Unit tests for the shared capture loop and its helpers."""

import asyncio
import logging
import signal
import threading
import time

import numpy as np
import pytest

from src import app
from src.config import Config


def test_plan_next_tick_keeps_the_interval():
    delay, deadline = app.plan_next_tick(
        next_deadline=100.0, interval=10.0, now=90.0)

    assert delay == pytest.approx(10.0)
    assert deadline == pytest.approx(100.0)


def test_plan_next_tick_skips_missed_slots_without_bursting():
    delay, deadline = app.plan_next_tick(
        next_deadline=100.0, interval=10.0, now=135.0)

    assert deadline == pytest.approx(140.0)
    assert delay == pytest.approx(5.0)


@pytest.mark.anyio
async def test_wait_for_interval_returns_immediately_when_stopped():
    stop = threading.Event()
    stop.set()

    started = time.monotonic()
    await app.wait_for_interval(stop, 5.0)

    assert time.monotonic() - started < 0.5


@pytest.mark.anyio
async def test_wait_for_interval_sleeps_for_the_delay():
    stop = threading.Event()

    started = time.monotonic()
    await app.wait_for_interval(stop, 0.15)

    assert time.monotonic() - started >= 0.14


def test_install_shutdown_handlers_sets_the_event():
    stop = threading.Event()
    handled = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        handled.append(signal.SIGHUP)
    if hasattr(signal, "SIGBREAK"):
        handled.append(signal.SIGBREAK)

    previous = {signum: signal.getsignal(signum) for signum in handled}
    try:
        app.install_shutdown_handlers(stop)
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)

        handler(signal.SIGINT, None)
        assert stop.is_set()
    finally:
        for signum, original in previous.items():
            signal.signal(signum, original)


@pytest.mark.anyio
async def test_log_task_result_reports_failures(caplog):
    async def boom():
        raise RuntimeError("frame failed")

    task = asyncio.create_task(boom())
    with pytest.raises(RuntimeError):
        await task

    with caplog.at_level(logging.ERROR):
        app.log_task_result(task)

    assert any("frame failed" in record.getMessage()
               for record in caplog.records)


@pytest.mark.anyio
async def test_log_task_result_ignores_cancelled_tasks():
    async def sleeper():
        await asyncio.sleep(10)

    task = asyncio.create_task(sleeper())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    app.log_task_result(task)  # must not raise


class FakeService:
    """Capture service stand-in that records processed frames."""

    config = Config

    def __init__(self, sink):
        self.sink = sink

    async def process_frame_async(self, frame):
        self.sink.append(frame)
        return True

    async def aclose(self):
        self.sink.append("cleanup")

    def cleanup(self):
        self.sink.append("cleanup")


class FakeReader:
    """Reader stand-in that reports a new frame on every poll."""

    instances = []

    def __init__(self, rtsp_url, **kwargs):
        self.rtsp_url = rtsp_url
        self.options = kwargs
        self.stopped = False
        self.sequence = 0
        FakeReader.instances.append(self)

    def start(self):
        return self

    def latest(self):
        self.sequence += 1
        return np.zeros((2, 2, 3), dtype=np.uint8), self.sequence

    def stop(self, timeout=5.0):
        self.stopped = True


@pytest.mark.anyio
async def test_run_pipeline_processes_frames_until_stopped(monkeypatch):
    processed = []
    FakeReader.instances = []
    monkeypatch.setattr(app, "AsyncRTSPProcessingService",
                        lambda **kwargs: FakeService(processed))
    monkeypatch.setattr(app, "RTSPStreamReader", FakeReader)
    monkeypatch.setattr(Config, "CAPTURE_INTERVAL", 0.05)
    monkeypatch.setattr(Config, "MAX_CONCURRENT_TASKS", 4)
    monkeypatch.setattr(Config, "RTSP_URL", "rtsp://camera.local/stream")
    monkeypatch.setattr(Config, "CAMERAS", None)

    stop = threading.Event()
    pipeline = asyncio.create_task(app.run_pipeline(stop, run_checks=False))
    await asyncio.sleep(0.2)
    stop.set()
    exit_code = await asyncio.wait_for(pipeline, timeout=3)

    assert exit_code == 0
    assert processed
    assert processed[-1] == "cleanup"
    assert FakeReader.instances[0].stopped


@pytest.mark.anyio
async def test_run_pipeline_skips_unchanged_frames(monkeypatch, configured):
    processed = []
    FakeReader.instances = []

    class StaticReader(FakeReader):
        def latest(self):
            return np.zeros((2, 2, 3), dtype=np.uint8), 7

    monkeypatch.setattr(app, "AsyncRTSPProcessingService",
                        lambda **kwargs: FakeService(processed))
    monkeypatch.setattr(app, "RTSPStreamReader", StaticReader)
    monkeypatch.setattr(Config, "CAPTURE_INTERVAL", 0.05)

    stop = threading.Event()
    pipeline = asyncio.create_task(app.run_pipeline(stop, run_checks=False))
    await asyncio.sleep(0.25)
    stop.set()
    await asyncio.wait_for(pipeline, timeout=3)

    frames = [item for item in processed if not isinstance(item, str)]
    assert len(frames) == 1, "a stalled stream should be analysed once"


@pytest.mark.anyio
async def test_run_pipeline_returns_error_code_for_invalid_configuration(monkeypatch):
    def broken_service(**kwargs):
        raise ValueError("RTSP_URL is required")

    monkeypatch.setattr(app, "AsyncRTSPProcessingService", broken_service)

    exit_code = await app.run_pipeline(threading.Event(), run_checks=False)

    assert exit_code == 1


@pytest.mark.anyio
async def test_run_pipeline_warns_when_frames_are_skipped(monkeypatch, caplog):
    class SlowService(FakeService):
        async def process_frame_async(self, frame):
            self.sink.append(frame)
            await asyncio.sleep(0.5)
            return True

    processed = []
    FakeReader.instances = []
    monkeypatch.setattr(app, "AsyncRTSPProcessingService",
                        lambda **kwargs: SlowService(processed))
    monkeypatch.setattr(app, "RTSPStreamReader", FakeReader)
    monkeypatch.setattr(Config, "CAPTURE_INTERVAL", 0.02)
    monkeypatch.setattr(Config, "MAX_CONCURRENT_TASKS", 1)
    monkeypatch.setattr(Config, "RTSP_URL", "rtsp://camera.local/stream")
    monkeypatch.setattr(Config, "CAMERAS", None)
    monkeypatch.setattr(app, "SKIP_WARNING_INTERVAL", 0.0)

    stop = threading.Event()
    with caplog.at_level(logging.WARNING):
        pipeline = asyncio.create_task(app.run_pipeline(stop, run_checks=False))
        await asyncio.sleep(0.25)
        stop.set()
        await asyncio.wait_for(pipeline, timeout=3)

    assert any("skipped" in record.getMessage().lower()
               for record in caplog.records)

@pytest.mark.anyio
async def test_run_pipeline_reads_every_configured_camera(monkeypatch):
    processed = []
    FakeReader.instances = []
    monkeypatch.setattr(app, "AsyncRTSPProcessingService",
                        lambda **kwargs: FakeService(processed))
    monkeypatch.setattr(app, "RTSPStreamReader", FakeReader)
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://front/stream"},'
        '{"name":"back","url":"rtsp://back/stream"}]')
    monkeypatch.setattr(Config, "CAPTURE_INTERVAL", 0.05)
    monkeypatch.setattr(Config, "MAX_CONCURRENT_TASKS", 4)

    stop = threading.Event()
    pipeline = asyncio.create_task(app.run_pipeline(stop, run_checks=False))
    await asyncio.sleep(0.25)
    stop.set()
    exit_code = await asyncio.wait_for(pipeline, timeout=3)

    assert exit_code == 0
    assert {reader.rtsp_url for reader in FakeReader.instances} == {
        "rtsp://front/stream", "rtsp://back/stream"}
    assert all(reader.stopped for reader in FakeReader.instances)
    frames = [item for item in processed if not isinstance(item, str)]
    assert len(frames) >= 2, "each camera should contribute a frame"
