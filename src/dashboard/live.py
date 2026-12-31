"""Live camera previews for the dashboard.

The capture worker runs in its own process, so the dashboard cannot borrow its
frames. Instead the dashboard keeps a small pool of :class:`RTSPStreamReader`
readers (one per configured camera) and serves their newest frames from a
local MJPEG endpoint. Browsers play multipart MJPEG natively, so the page only
embeds plain ``<img>`` tags — no extra JavaScript or plugin.

Readers start the first time the Live page renders, stop after
``IDLE_SECONDS`` without a viewer or a page render, and can be released
immediately with the page's toggle. Every request carries a per-process key so
the endpoint is not open to anyone who can reach the port.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import parse_qs, quote, unquote, urlsplit

import cv2
import streamlit as st

from src.config import CameraSource
from src.stream_reader import RTSPStreamReader

LOGGER = logging.getLogger(__name__)

PREVIEW_MAX_WIDTH = 960
PREVIEW_JPEG_QUALITY = 70
PREVIEW_MAX_FPS = 12.0
IDLE_SECONDS = 120.0
REAP_INTERVAL = 15.0
BOUNDARY = b"frame"
STREAM_PREFIX = "/stream/"


def encode_frame(
    frame: Any,
    max_width: int = PREVIEW_MAX_WIDTH,
    quality: int = PREVIEW_JPEG_QUALITY,
) -> Optional[bytes]:
    """Return a JPEG for the newest frame, downscaled to ``max_width``."""
    if frame is None or not hasattr(frame, "shape"):
        return None
    height, width = frame.shape[:2]
    if width > max_width:
        scale = max_width / float(width)
        frame = cv2.resize(
            frame,
            (max_width, max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, buffer = cv2.imencode(
        ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
    )
    if not ok:
        return None
    return buffer.tobytes()


def mjpeg_part(jpeg: bytes) -> bytes:
    """Wrap one JPEG in the multipart framing browsers expect."""
    return (
        b"--" + BOUNDARY + b"\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"Content-Length: "
        + str(len(jpeg)).encode("ascii")
        + b"\r\n\r\n"
        + jpeg
        + b"\r\n"
    )


def origin_from_host(raw_host: str, port: int) -> str:
    """Build the preview origin the browser must use to reach this process."""
    host = (raw_host or "").split(",")[0].strip()
    hostname = urlsplit(f"//{host}").hostname or "localhost"
    if ":" in hostname:
        hostname = f"[{hostname}]"
    return f"http://{hostname}:{port}"


def request_host() -> str:
    """Return the Host header of the page request, or a localhost fallback."""
    try:
        headers: Mapping[str, str] = dict(st.context.headers or {})
    except Exception:  # AppTest and non-browser runs expose no request context
        return "localhost"
    for name, value in headers.items():
        if str(name).lower() == "host":
            return str(value)
    return "localhost"


class PreviewHub:
    """Own the preview readers and the MJPEG HTTP endpoint.

    ``ensure`` reconciles the reader pool with the configured cameras, so
    removed or re-pointed cameras release their connections. The endpoint
    starts lazily and is shut down when the previews go idle.
    """

    def __init__(
        self,
        *,
        max_width: int = PREVIEW_MAX_WIDTH,
        jpeg_quality: int = PREVIEW_JPEG_QUALITY,
        max_fps: float = PREVIEW_MAX_FPS,
        idle_seconds: float = IDLE_SECONDS,
        reap_interval: float = REAP_INTERVAL,
        bind_host: str = "0.0.0.0",
        reader_factory: Optional[Callable[..., RTSPStreamReader]] = None,
    ) -> None:
        self.max_width = max(1, int(max_width))
        self.jpeg_quality = min(100, max(1, int(jpeg_quality)))
        self.max_fps = max(0.0, float(max_fps))
        self._idle_seconds = max(0.0, float(idle_seconds))
        self._reap_interval = max(0.01, float(reap_interval))
        self._bind_host = bind_host
        self._reader_factory = reader_factory or RTSPStreamReader

        self._lock = threading.Lock()
        self._readers: dict[str, RTSPStreamReader] = {}
        self._urls: dict[str, str] = {}
        self._server: Optional[ThreadingHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._reaper: Optional[threading.Thread] = None
        self._key = secrets.token_urlsafe(24)
        self._generation = 0
        self._last_activity = time.monotonic()

    # -- public state ------------------------------------------------------

    @property
    def key(self) -> str:
        """Per-process secret required by the MJPEG endpoint."""
        return self._key

    @property
    def generation(self) -> int:
        """Increments whenever the endpoint restarts, busting image caches."""
        with self._lock:
            return self._generation

    @property
    def port(self) -> int:
        """Listening port, or 0 while the endpoint has not started."""
        with self._lock:
            if self._server is None:
                return 0
            return int(self._server.server_address[1])

    def reader_for(self, name: str) -> Optional[RTSPStreamReader]:
        """Return the reader serving ``name``, if the preview is active."""
        with self._lock:
            return self._readers.get(name)

    def stream_url(self, origin: str, name: str) -> str:
        """Return the absolute MJPEG URL for one camera."""
        with self._lock:
            generation = self._generation
        return (
            f"{origin}{STREAM_PREFIX}{quote(name, safe='')}"
            f"?key={self._key}&v={generation}"
        )

    def note_stream_activity(self) -> None:
        """Record that a viewer is still consuming frames."""
        with self._lock:
            self._last_activity = time.monotonic()

    # -- lifecycle ---------------------------------------------------------

    def ensure(self, cameras: Iterable[CameraSource]) -> dict[str, RTSPStreamReader]:
        """Start or reuse a reader per camera and return the active pool.

        A camera's ``preview_url`` wins over ``url`` so the dashboard can show
        a sharper stream than the one used for detection.
        """
        wanted = {camera.name: camera.preview_url or camera.url for camera in cameras}
        with self._lock:
            self._last_activity = time.monotonic()
            stale = [
                name for name, url in self._urls.items() if wanted.get(name) != url
            ]
            for name in stale:
                self._stop_reader_locked(name)
            for name, url in wanted.items():
                if name in self._readers:
                    continue
                try:
                    reader = self._reader_factory(url, name=f"preview-{name}")
                except ValueError as exc:
                    LOGGER.warning("Preview for %s skipped: %s", name, exc)
                    continue
                self._readers[name] = reader.start()
                self._urls[name] = url
            self._ensure_server_locked()
            self._ensure_reaper_locked()
            return dict(self._readers)

    def stop(self) -> None:
        """Stop every reader and shut the endpoint down."""
        with self._lock:
            self._shutdown_locked()

    def restart(self, cameras: Iterable[CameraSource]) -> dict[str, RTSPStreamReader]:
        """Stop every reader and start fresh ones for ``cameras``.

        The endpoint itself stays up, but the generation is bumped so the
        stream URLs change and browsers reconnect to the new readers
        instead of holding on to the old connections.
        """
        with self._lock:
            for name in list(self._readers):
                self._stop_reader_locked(name)
            self._generation += 1
            self._last_activity = time.monotonic()
        return self.ensure(cameras)

    def _ensure_server_locked(self) -> None:
        if self._server is not None:
            return
        server = ThreadingHTTPServer(
            (self._bind_host, 0), partial(_PreviewHandler, hub=self)
        )
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="preview-mjpeg",
            daemon=True,
        )
        thread.start()
        self._server = server
        self._server_thread = thread
        self._generation += 1
        LOGGER.info("Live previews available on port %d", server.server_address[1])

    def _ensure_reaper_locked(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._reaper = threading.Thread(
            target=self._reap_loop, name="preview-reaper", daemon=True
        )
        self._reaper.start()

    def _reap_loop(self) -> None:
        while True:
            time.sleep(self._reap_interval)
            with self._lock:
                if self._server is None:
                    return
                idle = time.monotonic() - self._last_activity
                if idle <= self._idle_seconds:
                    continue
                LOGGER.info("Stopping live previews after %.0fs without a viewer", idle)
                self._shutdown_locked()
                return

    def _stop_reader_locked(self, name: str) -> None:
        reader = self._readers.pop(name, None)
        self._urls.pop(name, None)
        if reader is not None:
            reader.stop(timeout=0.5)

    def _shutdown_locked(self) -> None:
        for name in list(self._readers):
            self._stop_reader_locked(name)
        server, thread = self._server, self._server_thread
        self._server = None
        self._server_thread = None
        if server is not None:
            threading.Thread(
                target=_close_server, args=(server,), name="preview-stop", daemon=True
            ).start()
        if thread is not None:
            LOGGER.debug("Live preview endpoint stopped")


def _close_server(server: ThreadingHTTPServer) -> None:
    """Shut a server down from a non-serving thread."""
    server.shutdown()
    server.server_close()


class _PreviewHandler(BaseHTTPRequestHandler):
    """Serve one camera as a multipart MJPEG stream."""

    protocol_version = "HTTP/1.0"
    server_version = "RTSPPreview/1.0"

    def __init__(self, *args: Any, hub: PreviewHub, **kwargs: Any) -> None:
        self.hub = hub
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        parts = urlsplit(self.path)
        if parts.path == "/healthz":
            self._respond(200, b"ok", "text/plain; charset=utf-8")
            return
        if not parts.path.startswith(STREAM_PREFIX):
            self.send_error(404, "Not found")
            return
        name = unquote(parts.path[len(STREAM_PREFIX) :])
        key = (parse_qs(parts.query).get("key") or [""])[0]
        if not secrets.compare_digest(key, self.hub.key):
            self.send_error(403, "Invalid preview key")
            return
        reader = self.hub.reader_for(name)
        if reader is None:
            self.send_error(404, "Unknown camera")
            return
        self._stream(name, reader)

    def _respond(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, name: str, reader: RTSPStreamReader) -> None:
        interval = 1.0 / self.hub.max_fps if self.hub.max_fps else 0.0
        next_frame = time.monotonic()
        sequence = 0
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "multipart/x-mixed-replace; " f"boundary={BOUNDARY.decode('ascii')}",
            )
            self.send_header("Cache-Control", "no-store, private")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            while self.hub.reader_for(name) is reader:
                self.hub.note_stream_activity()
                frame, latest = reader.wait_for_frame(sequence, timeout=2.0)
                if latest == sequence:
                    continue
                sequence = latest
                jpeg = encode_frame(frame, self.hub.max_width, self.hub.jpeg_quality)
                if jpeg is None:
                    continue
                delay = next_frame - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self.wfile.write(mjpeg_part(jpeg))
                self.wfile.flush()
                self.hub.note_stream_activity()
                next_frame = time.monotonic() + interval
        except OSError:
            # The viewer closed the tab or the endpoint restarted.
            LOGGER.debug("Preview stream for %s ended", name)

    def log_message(self, format: str, *args: object) -> None:
        LOGGER.debug("preview http: " + format, *args)


_hub: Optional[PreviewHub] = None
_hub_lock = threading.Lock()


def get_hub() -> PreviewHub:
    """Return the process-wide preview hub, creating it on first use."""
    global _hub
    with _hub_lock:
        if _hub is None:
            _hub = PreviewHub()
        return _hub
