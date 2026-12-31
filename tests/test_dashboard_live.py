"""Tests for the dashboard live-preview hub and MJPEG endpoint."""

import time
from http.client import HTTPConnection

import cv2
import numpy as np
import pytest

from src.config import CameraSource
from src.dashboard import live


class FakeReader:
    """Deterministic stand-in for :class:`RTSPStreamReader`."""

    def __init__(self, url: str, name: str = "rtsp-reader"):
        self.url = url
        self.name = name
        self.running = True
        self.connected = True
        self.stopped = False
        self._sequence = 3
        self._frame = np.full((24, 32, 3), 120, dtype=np.uint8)

    def start(self):
        return self

    def stop(self, timeout=None):
        self.stopped = True
        self.running = False

    def wait_for_frame(self, after_sequence=0, timeout=None):
        if self._sequence > after_sequence and not self.stopped:
            return self._frame, self._sequence
        time.sleep(min(timeout or 0.01, 0.01))
        return self._frame, self._sequence

    def stats(self):
        return {
            "frames_read": 3,
            "reconnects": 0,
            "sequence": self._sequence,
            "connected": self.connected,
            "last_error": None,
        }


@pytest.fixture
def hub():
    created = []

    def factory(url, name="rtsp-reader"):
        reader = FakeReader(url, name)
        created.append(reader)
        return reader

    preview = live.PreviewHub(reader_factory=factory, bind_host="127.0.0.1")
    preview.created_readers = created
    try:
        yield preview
    finally:
        preview.stop()


def test_encode_frame_downscales_and_encodes_jpeg():
    frame = np.zeros((100, 200, 3), dtype=np.uint8)

    jpeg = live.encode_frame(frame, max_width=40, quality=80)

    assert jpeg is not None
    assert jpeg[:2] == b"\xff\xd8"
    decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[1] == 40
    assert decoded.shape[0] == 20


def test_encode_frame_without_a_frame_returns_none():
    assert live.encode_frame(None) is None


def test_mjpeg_part_uses_the_multipart_framing():
    part = live.mjpeg_part(b"jpeg-bytes")

    assert part.startswith(b"--frame\r\n")
    assert b"Content-Type: image/jpeg\r\n" in part
    assert b"Content-Length: 10\r\n\r\n" in part
    assert part.endswith(b"jpeg-bytes\r\n")


@pytest.mark.parametrize(
    ("raw_host", "expected"),
    [
        ("localhost:8501", "http://localhost:8765"),
        ("192.168.7.20:8501", "http://192.168.7.20:8765"),
        ("[::1]:8501", "http://[::1]:8765"),
        ("", "http://localhost:8765"),
    ],
)
def test_origin_from_host_keeps_the_browser_hostname(raw_host, expected):
    assert live.origin_from_host(raw_host, 8765) == expected


def test_ensure_reuses_readers_and_releases_removed_cameras(hub):
    cameras = [CameraSource("front", "rtsp://camera/front")]

    first = hub.ensure(cameras)
    second = hub.ensure(cameras)

    assert first["front"] is second["front"]
    assert len(hub.created_readers) == 1

    hub.ensure([])

    assert hub.created_readers[0].stopped is True
    assert hub.reader_for("front") is None


def test_ensure_replaces_a_reader_when_the_url_changes(hub):
    hub.ensure([CameraSource("front", "rtsp://old/front")])
    first = hub.reader_for("front")

    hub.ensure([CameraSource("front", "rtsp://new/front")])

    assert hub.reader_for("front") is not first
    assert first.stopped is True


def test_restart_replaces_readers_and_bumps_generation(hub):
    cameras = [CameraSource("front", "rtsp://camera/front")]
    hub.ensure(cameras)
    first = hub.reader_for("front")
    generation = hub.generation

    restarted = hub.restart(cameras)

    assert restarted["front"] is not first
    assert first.stopped is True
    assert hub.generation > generation
    assert len(hub.created_readers) == 2


def test_ensure_prefers_the_preview_url(hub):
    hub.ensure(
        [CameraSource("front", "rtsp://camera/sub", preview_url="rtsp://camera/main")]
    )

    assert hub.created_readers[0].url == "rtsp://camera/main"


def test_stream_url_carries_the_key_and_generation(hub):
    hub.ensure([CameraSource("front", "rtsp://camera/front")])

    url = hub.stream_url("http://localhost:8765", "front")

    assert url.startswith("http://localhost:8765/stream/front?key=")
    assert url.endswith(f"&v={hub.generation}")


def test_idle_previews_stop_themselves():
    preview = live.PreviewHub(
        reader_factory=FakeReader,
        bind_host="127.0.0.1",
        idle_seconds=0.05,
        reap_interval=0.01,
    )
    try:
        preview.ensure([CameraSource("front", "rtsp://camera/front")])
        deadline = time.monotonic() + 2.0
        while preview.port and time.monotonic() < deadline:
            time.sleep(0.01)
        assert preview.port == 0
        assert preview.reader_for("front") is None
    finally:
        preview.stop()


def test_stream_endpoint_rejects_an_invalid_key(hub):
    hub.ensure([CameraSource("front", "rtsp://camera/front")])

    connection = HTTPConnection("127.0.0.1", hub.port, timeout=5)
    try:
        connection.request("GET", "/stream/front?key=wrong")
        response = connection.getresponse()
        assert response.status == 403
    finally:
        connection.close()


def test_stream_endpoint_reports_an_unknown_camera(hub):
    hub.ensure([CameraSource("front", "rtsp://camera/front")])

    connection = HTTPConnection("127.0.0.1", hub.port, timeout=5)
    try:
        connection.request("GET", f"/stream/back?key={hub.key}")
        response = connection.getresponse()
        assert response.status == 404
    finally:
        connection.close()


def test_stream_endpoint_serves_jpeg_parts(hub):
    hub.ensure([CameraSource("front", "rtsp://camera/front")])

    connection = HTTPConnection("127.0.0.1", hub.port, timeout=5)
    try:
        connection.request("GET", f"/stream/front?key={hub.key}")
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type").startswith(
            "multipart/x-mixed-replace"
        )

        blob = b""
        deadline = time.monotonic() + 5.0
        while b"\xff\xd8" not in blob and time.monotonic() < deadline:
            chunk = response.read1(4096)
            if not chunk:
                break
            blob += chunk
    finally:
        connection.close()

    assert b"--frame" in blob
    assert b"Content-Type: image/jpeg" in blob
    assert b"\xff\xd8" in blob
