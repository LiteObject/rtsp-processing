"""Persistent RTSP stream reader.

A single background thread keeps the capture open and publishes the newest
frame, so the pipeline does not pay a new RTSP handshake on every interval and
the event loop never blocks on network I/O.
"""

import logging
import threading
import time
from typing import Optional, Tuple

import cv2

LOGGER = logging.getLogger(__name__)


def open_rtsp_capture(rtsp_url: str, open_timeout: float = 10.0):
    """Open an RTSP capture, bounding the handshake when OpenCV supports it.

    The FFMPEG backend accepts open/read timeout properties; other builds fall
    back to the default constructor so behavior stays portable.
    """
    timeout_ms = int(max(1.0, float(open_timeout)) * 1000)
    open_timeout_prop = getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None)
    if open_timeout_prop is not None:
        params = [open_timeout_prop, timeout_ms]
        read_timeout_prop = getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)
        if read_timeout_prop is not None:
            params += [read_timeout_prop, timeout_ms]
        try:
            return cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG, params)
        except (cv2.error, TypeError, AttributeError):
            LOGGER.debug(
                "Backend rejected open-timeout parameters; using defaults")
    return cv2.VideoCapture(rtsp_url)


class RTSPStreamReader:
    """Keep the latest frame from an RTSP stream available to consumers.

    The reader reconnects on failure with exponential backoff. Consumers call
    :meth:`latest` and never touch the network themselves.

    Each ``cap.read()`` returns a new array, so a frame handed to a consumer
    stays valid after the reader publishes the next one; no copy is needed.
    """

    def __init__(
        self,
        rtsp_url: str,
        reconnect_delay: float = 1.0,
        max_backoff: float = 30.0,
        open_timeout: float = 10.0,
        name: str = "rtsp-reader",
    ) -> None:
        """Create a reader for ``rtsp_url``; call :meth:`start` to connect."""
        if not isinstance(rtsp_url, str) or not rtsp_url.strip():
            raise ValueError("A non-empty RTSP URL is required")

        self.rtsp_url = rtsp_url
        self.name = name
        self._reconnect_delay = max(0.0, float(reconnect_delay))
        self._max_backoff = max(self._reconnect_delay, float(max_backoff))
        self._open_timeout = max(1.0, float(open_timeout))

        self._lock = threading.Lock()
        self._frame_ready = threading.Condition(self._lock)
        self._frame = None
        self._sequence = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._connected = False
        self._frames_read = 0
        self._connections = 0
        self._reconnects = 0
        self._last_error: Optional[str] = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> "RTSPStreamReader":
        """Start the background reader thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name=self.name, daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: Optional[float] = None) -> None:
        """Stop the reader and release the stream."""
        if timeout is None:
            timeout = self._open_timeout + 2.0
        self._stop.set()
        with self._lock:
            self._frame_ready.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                LOGGER.warning(
                    "RTSP reader did not stop within %.1fs", timeout)
            self._thread = None

    def __enter__(self) -> "RTSPStreamReader":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    @property
    def running(self) -> bool:
        """True while the reader thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def connected(self) -> bool:
        """True while a capture is open and delivering frames."""
        with self._lock:
            return self._connected

    @property
    def last_error(self) -> Optional[str]:
        """Most recent connection or read error, if any."""
        with self._lock:
            return self._last_error

    def stats(self) -> dict:
        """Return counters for logging and tests."""
        with self._lock:
            return {
                "frames_read": self._frames_read,
                "reconnects": self._reconnects,
                "sequence": self._sequence,
                "connected": self._connected,
                "last_error": self._last_error,
            }

    # -- frame access ------------------------------------------------------

    def latest(self) -> Tuple[object, int]:
        """Return ``(frame, sequence)``; frame is None until the first read."""
        with self._lock:
            return self._frame, self._sequence

    def wait_for_frame(
        self, after_sequence: int = 0, timeout: Optional[float] = None
    ) -> Tuple[object, int]:
        """Block until a frame newer than ``after_sequence`` arrives.

        Returns the current ``(frame, sequence)`` when the timeout expires, so
        callers can tell whether a new frame arrived by comparing sequences.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            while self._sequence <= after_sequence and not self._stop.is_set():
                remaining = None
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                self._frame_ready.wait(remaining)
            return self._frame, self._sequence

    # -- reader thread -----------------------------------------------------

    def _open_capture(self):
        """Open the stream with the configured handshake timeout."""
        return open_rtsp_capture(self.rtsp_url, self._open_timeout)

    def _run(self) -> None:
        backoff = self._reconnect_delay
        while not self._stop.is_set():
            capture = None
            try:
                capture = self._open_capture()
                if not capture.isOpened():
                    raise ConnectionError(
                        "could not open RTSP stream: [URL REDACTED]")

                self._mark_connected()
                backoff = self._reconnect_delay

                while not self._stop.is_set():
                    ok, frame = capture.read()
                    if not ok or frame is None:
                        raise ConnectionError("frame read failed")
                    with self._lock:
                        self._frame = frame
                        self._sequence += 1
                        self._frames_read += 1
                        self._frame_ready.notify_all()

            except (ConnectionError, cv2.error, OSError) as exc:
                self._mark_disconnected(str(exc))
                if self._stop.is_set():
                    break
                LOGGER.warning(
                    "RTSP stream problem (%s); reconnecting in %.1fs", exc, backoff)
                self._stop.wait(backoff)
                backoff = min(max(backoff * 2, 0.1), self._max_backoff)
            finally:
                if capture is not None:
                    capture.release()

        self._mark_disconnected(None)

    def _mark_connected(self) -> None:
        with self._lock:
            self._connections += 1
            if self._connections > 1:
                self._reconnects += 1
            self._connected = True
            self._last_error = None

    def _mark_disconnected(self, error: Optional[str]) -> None:
        with self._lock:
            self._connected = False
            if error is not None:
                self._last_error = error
