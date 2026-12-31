"""Measure pipeline overhead with fake capture, model, and notification (HYG-09).

The numbers are host- and Python-version-specific; rerun on the machine you
deploy on. Only the local code paths are measured - no camera, network, or
provider calls happen.

    python -m scripts.benchmark_pipeline --frames 50
"""

import argparse
import asyncio
import os
import statistics
import sys
import tempfile
import time
from typing import Any, List

# Keep every artifact inside a temporary directory before src.config imports.
_WORK_DIR = tempfile.mkdtemp(prefix="rtsp-bench-")
os.environ["IMAGES_DIR"] = os.environ.get("IMAGES_DIR") or os.path.join(
    _WORK_DIR, "images")
os.environ["LOG_DIR"] = os.environ.get("LOG_DIR") or os.path.join(
    _WORK_DIR, "logs")
os.environ["EVENT_STORE_PATH"] = os.environ.get("EVENT_STORE_PATH") or (
    os.path.join(_WORK_DIR, "events.db"))
os.environ.setdefault("RTSP_URL", "rtsp://127.0.0.1:8554/bench")
os.environ.setdefault("NOTIFICATION_TARGET", "local_speaker")
os.environ.setdefault("ANALYSIS_COOLDOWN_SECONDS", "0")

import numpy as np  # noqa: E402

from src import services  # noqa: E402
from src.event_broadcaster import EventBroadcaster  # noqa: E402
from src.event_schema import EventType  # noqa: E402
from src.event_store import EventStore  # noqa: E402


class NullSink:
    """Event sink that discards everything."""

    def emit(self, *_args, **_kwargs) -> None:
        pass

    def cleanup(self) -> None:
        pass


class NullDispatcher:
    """Dispatcher stub so announcements never touch TTS or Cast."""

    async def notify(self, *_args, **_kwargs) -> bool:
        return True

    def cleanup(self) -> None:
        pass


def _percentile(values: List[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
    return ordered[index]


async def _no_analysis(*_args: Any, **_kwargs: Any) -> dict:
    return {"status": "person", "person_present": True,
            "description": "Someone at the door.",
            "announcement": "Someone at the door.",
            "input_tokens": 320, "output_tokens": 18}


def bench_pipeline(frames: int) -> List[float]:
    """Return per-frame wall time for the full local frame pipeline."""
    service = services.AsyncRTSPProcessingService(
        dispatcher=NullDispatcher(), event_sink=NullSink())
    service._detector = lambda *_args, **_kwargs: True
    service._analyzer = _no_analysis
    service._throttle = services.AnalysisThrottle(0, 10_000)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    timings: List[float] = []
    for _ in range(frames):
        started = time.perf_counter()
        asyncio.run(service.process_frame_async(frame))
        timings.append((time.perf_counter() - started) * 1000)
    asyncio.run(service.aclose())
    return timings


def bench_emit(events: int) -> List[float]:
    """Return per-event wall time for the broadcaster (file + SQLite)."""
    store = EventStore(os.path.join(_WORK_DIR, "emit.db")).initialize()
    broadcaster = EventBroadcaster(
        persist_file=os.path.join(_WORK_DIR, "events.json"),
        batch_interval=3600, store=store)
    timings: List[float] = []
    try:
        for index in range(events):
            started = time.perf_counter()
            broadcaster.emit(
                EventType.IMAGE,
                {"path": f"frame-{index}.jpg", "status": "saved"},
                frame_id=f"frame-{index}")
            timings.append((time.perf_counter() - started) * 1000)
    finally:
        broadcaster.cleanup()
        store.close()
    return timings


def bench_store(events: int) -> List[float]:
    """Return per-event wall time for raw SQLite appends."""
    store = EventStore(os.path.join(_WORK_DIR, "store.db")).initialize()
    timings: List[float] = []
    try:
        for index in range(events):
            started = time.perf_counter()
            store.append({"timestamp": "2026-01-01T00:00:00",
                          "type": "image",
                          "data": {"path": f"frame-{index}.jpg",
                                   "status": "saved"}})
            timings.append((time.perf_counter() - started) * 1000)
    finally:
        store.close()
    return timings


def _report(name: str, timings: List[float]) -> None:
    print(f"| {name} | {len(timings)} | {statistics.median(timings):.2f} | "
          f"{_percentile(timings, 0.95):.2f} | {max(timings):.2f} |")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark local pipeline paths")
    parser.add_argument("--frames", type=int, default=30,
                        help="Frame-pipeline iterations (default: 30)")
    parser.add_argument("--events", type=int, default=500,
                        help="Event-emit and store iterations (default: 500)")
    args = parser.parse_args(argv)

    print(f"Python {sys.version.split()[0]} on {sys.platform}; "
          f"{os.cpu_count()} CPUs\n")
    print("| Path | Iterations | Median ms | p95 ms | Max ms |")
    print("|------|-----------:|----------:|-------:|-------:|")
    _report("process_frame_async (fakes)", bench_pipeline(max(1, args.frames)))
    _report("EventBroadcaster.emit (memory+SQLite)", bench_emit(max(1, args.events)))
    _report("EventStore.append", bench_store(max(1, args.events)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
