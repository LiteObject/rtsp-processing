"""Unit tests for the persistent RTSP stream reader."""

import threading
import time

import numpy as np

from src import stream_reader
from src.stream_reader import RTSPStreamReader


class FakeCapture:
    """Deterministic stand-in for cv2.VideoCapture."""

    def __init__(self, opened: bool = True, fail_after: int | None = None):
        self._opened = opened
        self._fail_after = fail_after
        self._reads = 0
        self._lock = threading.Lock()
        self.released = False

    def isOpened(self) -> bool:
        return self._opened

    def read(self):
        with self._lock:
            self._reads += 1
            index = self._reads
        if self._fail_after is not None and index > self._fail_after:
            return False, None
        return True, np.full((2, 2, 3), index % 255, dtype=np.uint8)

    def release(self) -> None:
        self.released = True


def wait_until(predicate, timeout: float = 2.0) -> bool:
    """Poll ``predicate`` until it is true or the timeout expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_requires_a_url():
    try:
        RTSPStreamReader("   ")
    except ValueError as exc:
        assert "RTSP URL" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_publishes_frames_and_advances_the_sequence(monkeypatch):
    capture = FakeCapture()
    monkeypatch.setattr(stream_reader.cv2, "VideoCapture", lambda *args, **kwargs: capture)

    reader = RTSPStreamReader("rtsp://camera.local/stream", reconnect_delay=0.01)
    reader.start()
    try:
        assert wait_until(lambda: reader.stats()["frames_read"] >= 2)
        frame, sequence = reader.latest()
        assert frame is not None
        assert frame.shape == (2, 2, 3)
        assert sequence >= 2
    finally:
        reader.stop(timeout=2)

    assert not reader.running
    assert capture.released


def test_reconnects_after_a_read_failure(monkeypatch):
    broken = FakeCapture(fail_after=1)
    healthy = FakeCapture()
    created = []

    def make_capture(*args, **kwargs):
        created.append(1)
        return broken if len(created) == 1 else healthy

    monkeypatch.setattr(stream_reader.cv2, "VideoCapture", make_capture)

    reader = RTSPStreamReader(
        "rtsp://camera.local/stream", reconnect_delay=0.01, max_backoff=0.02)
    reader.start()
    try:
        assert wait_until(lambda: reader.stats()["reconnects"] >= 1)
        assert wait_until(lambda: reader.stats()["frames_read"] >= 2)
    finally:
        reader.stop(timeout=2)

    assert broken.released


def test_retries_when_the_stream_cannot_be_opened(monkeypatch):
    attempts = []
    healthy = FakeCapture()

    def make_capture(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return FakeCapture(opened=False)
        return healthy

    monkeypatch.setattr(stream_reader.cv2, "VideoCapture", make_capture)

    reader = RTSPStreamReader(
        "rtsp://camera.local/stream", reconnect_delay=0.01, max_backoff=0.02)
    reader.start()
    try:
        assert wait_until(lambda: reader.stats()["frames_read"] >= 1)
    finally:
        reader.stop(timeout=2)

    assert len(attempts) >= 2


def test_wait_for_frame_times_out_without_a_new_frame():
    reader = RTSPStreamReader("rtsp://camera.local/stream")

    started = time.monotonic()
    frame, sequence = reader.wait_for_frame(after_sequence=5, timeout=0.05)

    assert frame is None
    assert sequence == 0
    assert time.monotonic() - started < 1.0


def test_stop_releases_the_reader_thread(monkeypatch):
    monkeypatch.setattr(
        stream_reader.cv2, "VideoCapture", lambda *args, **kwargs: FakeCapture())

    reader = RTSPStreamReader("rtsp://camera.local/stream", reconnect_delay=0.01)
    reader.start()
    assert wait_until(lambda: reader.stats()["frames_read"] >= 1)

    reader.stop(timeout=2)

    assert not reader.running
    assert reader.connected is False
