"""
app.py

Main application loop for capturing images from an RTSP stream, analyzing them for human presence,
and broadcasting a message to a Google Hub device if a person is detected.
"""

import argparse
import asyncio
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from typing import Callable, Tuple

from .config import Config
from .event_broadcaster import broadcaster
from .event_store import EventStore
from .health_checks import run_health_checks
from .instance_lock import AlreadyRunningError, SingleInstanceLock
from .notification_dispatcher import NotificationDispatcher
from .services import AsyncRTSPProcessingService, TokenBudget
from .stream_reader import RTSPStreamReader

LOGGER = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DASHBOARD_SCRIPT = os.path.join("src", "ui_dashboard.py")

# How often the capture loop checks for shutdown while sleeping between frames.
SHUTDOWN_POLL_SECONDS = 0.2
# Rate limit for "frame skipped" warnings so a saturated loop cannot flood logs.
SKIP_WARNING_INTERVAL = 60.0
# How long the UI mode waits for the pipeline thread after the dashboard exits.
WORKER_SHUTDOWN_TIMEOUT = 15.0


def _frame_source_for(
        readers: dict[str, RTSPStreamReader],
        name: str) -> Callable[[], Tuple[object, int]]:
    """Deferred live-frame accessor for the motion burst.

    Services are constructed before the readers exist, and the burst only
    pulls frames once the pipeline is running, so the lookup happens lazily.
    """
    def latest() -> Tuple[object, int]:
        return readers[name].latest()

    return latest


def print_config_summary():
    """Print a clean, simple configuration summary."""
    print("\n" + "="*60)
    print("  🔒 RTSP Security Monitor - Configuration")
    print("="*60)

    # Display configuration values with nice formatting
    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        cameras = []
        print(f"  Cameras            : invalid CAMERAS ({exc})")
    for camera in cameras:
        print(f"  Camera {camera.name:<11}: {mask_url(camera.url)}")
    if not cameras:
        print("  RTSP URL           : Not Set")
    print(f"  Google Device IP   : {Config.GOOGLE_DEVICE_IP or 'Not Set'}")
    print(f"  LLM Provider       : {Config.DEFAULT_LLM_PROVIDER}")
    print(f"  LLM Model          : {Config.DEFAULT_LLM_MODEL or 'provider default'}")
    print(
        f"  Notification Target: {Config.NOTIFICATION_TARGET}")
    print(
        f"  OpenAI API Key     : {mask_key(Config.OPENAI_API_KEY) if Config.OPENAI_API_KEY else 'Not Set'}")
    print(f"  Capture Interval   : {Config.CAPTURE_INTERVAL} seconds")
    print(f"  Max Concurrent     : {Config.MAX_CONCURRENT_TASKS} frames")
    print(f"  LLM Timeout        : {Config.LLM_TIMEOUT} seconds")
    print(f"  Max Images         : {Config.MAX_IMAGES} images")
    print(f"  Event Store        : {Config.EVENT_STORE_PATH}")

    # Format broadcast volume with percentage
    volume_percent = int(Config.BROADCAST_VOLUME * 100)
    print(
        f"  Broadcast Volume   : {Config.BROADCAST_VOLUME} ({volume_percent}%)")

    print("="*60 + "\n")


def mask_url(url):
    """Mask the password in a stream URL, if one is present."""
    if not url:
        return url
    if "@" not in url:
        return url if len(url) <= 40 else url[:37] + "..."

    prefix, _, rest = url.partition("://")
    userinfo, _, host = rest.rpartition("@")
    if not host:
        return "***"
    username = userinfo.split(":", 1)[0] if ":" in userinfo else ""
    masked = f"{username}:***@{host}" if username else f"***@{host}"
    return f"{prefix}://{masked}"


def mask_key(key):
    """Mask API key, revealing only the last four characters."""
    if not key:
        return key
    if len(key) > 8:
        return f"{'*' * 8}{key[-4:]}"
    return "***"


def configure_logging() -> None:
    """Create the log directory and configure console plus rotating file logs."""
    os.makedirs(Config.LOG_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(),  # Console output
            RotatingFileHandler(
                os.path.join(Config.LOG_DIR, 'rtsp_processing.log'),
                maxBytes=Config.LOG_MAX_BYTES,
                backupCount=Config.LOG_BACKUP_COUNT,
                encoding='utf-8'
            )
        ]
    )


def plan_next_tick(next_deadline: float, interval: float, now: float) -> tuple[float, float]:
    """Advance a monotonic schedule to its next future slot.

    Returns ``(delay_seconds, next_deadline)``. Missed slots are skipped rather
    than replayed, so a slow frame cannot trigger a burst of captures and the
    cadence does not drift by the capture duration.
    """
    while next_deadline <= now:
        next_deadline += interval
    return next_deadline - now, next_deadline


async def wait_for_interval(stop_event: threading.Event, delay: float) -> None:
    """Sleep for ``delay`` seconds, returning early when shutdown is requested."""
    deadline = time.monotonic() + delay
    while not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(min(SHUTDOWN_POLL_SECONDS, remaining))


def log_task_result(task: "asyncio.Task") -> None:
    """Log frame-task failures instead of dropping them unretrieved."""
    if task.cancelled():
        return
    exception = task.exception()
    if exception is not None:
        LOGGER.error("Frame task failed: %s", exception, exc_info=exception)


def install_shutdown_handlers(stop_event: threading.Event) -> None:
    """Turn SIGINT/SIGTERM/SIGHUP/SIGBREAK into a graceful shutdown request."""
    def handle_signal(signum, _frame):
        LOGGER.info("Received signal %s; shutting down", signum)
        stop_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            signal.signal(signum, handle_signal)
        except (ValueError, OSError, RuntimeError):
            LOGGER.debug("Signal %s cannot be handled here", name)


async def run_pipeline(stop_event: threading.Event | None = None, *,
                       run_checks: bool = True) -> int:
    """Run the capture/analysis pipeline until shutdown is requested.

    One loop serves every CLI mode. Each camera gets its own persistent
    :class:`RTSPStreamReader` and processing service; YOLO runs off the event
    loop, and each camera's schedule is driven by its own monotonic deadline.

    Returns:
        int: Process exit code (0 on clean shutdown, 1 on invalid configuration).
    """
    stop = stop_event if stop_event is not None else threading.Event()

    if run_checks:
        health_results = await run_health_checks()
        if not all(health_results.values()):
            LOGGER.warning("Some health checks failed, but continuing...")

    try:
        cameras = Config.camera_sources()
    except ValueError as exc:
        LOGGER.error("Configuration invalid: %s", exc)
        return 1
    if not cameras:
        LOGGER.error("No cameras configured; set CAMERAS or RTSP_URL")
        return 1

    store = None
    try:
        store = EventStore(
            Config.EVENT_STORE_PATH,
            retention_days=Config.EVENTS_RETENTION_DAYS,
            max_rows=Config.EVENTS_MAX_ROWS,
        )
        broadcaster.attach_store(store)
        LOGGER.info("Event store ready at %s", Config.EVENT_STORE_PATH)
    except (sqlite3.Error, OSError) as exc:
        LOGGER.error(
            "Event store unavailable (%s); continuing with events.json only", exc)
        store = None

    # One dispatcher and one token budget are shared by every camera: the
    # duplicate filter stays global and spend is capped process-wide.
    dispatcher = NotificationDispatcher(
        google_device_ip=Config.GOOGLE_DEVICE_IP or "",
        google_device_name=Config.GOOGLE_DEVICE_NAME,
    )
    budget = TokenBudget(lambda: Config.DAILY_TOKEN_BUDGET)

    services: dict[str, AsyncRTSPProcessingService] = {}
    readers: dict[str, RTSPStreamReader] = {}
    try:
        for camera in cameras:
            services[camera.name] = AsyncRTSPProcessingService(
                dispatcher=dispatcher,
                camera=camera.name,
                token_budget=budget,
                close_dispatcher=False,
                frame_source=_frame_source_for(readers, camera.name),
            )
    except ValueError as exc:
        LOGGER.error("Configuration invalid: %s", exc)
        dispatcher.cleanup()
        if store is not None:
            broadcaster.detach_store()
            store.close()
        return 1

    for camera in cameras:
        readers[camera.name] = RTSPStreamReader(
            camera.url,
            open_timeout=Config.RTSP_TIMEOUT,
        ).start()

    interval = Config.CAPTURE_INTERVAL
    max_tasks = Config.MAX_CONCURRENT_TASKS
    active: set[asyncio.Task] = set()
    states = {
        camera.name: {"last_sequence": -1,
                      "deadline": time.monotonic() + interval}
        for camera in cameras
    }
    skipped = 0
    last_skip_warning = 0.0

    LOGGER.info(
        "Starting capture loop for %d camera(s) (interval=%ss, max_concurrent=%d)",
        len(cameras), interval, max_tasks)

    try:
        while not stop.is_set():
            now = time.monotonic()
            for name, state in states.items():
                if state["deadline"] > now:
                    continue
                frame, sequence = readers[name].latest()
                if frame is None:
                    LOGGER.debug("[%s] No frame available yet", name)
                elif sequence == state["last_sequence"]:
                    # Same frame as the previous tick: nothing new to analyse.
                    LOGGER.debug("[%s] No new frame since the last tick", name)
                elif len(active) >= max_tasks:
                    skipped += 1
                    if now - last_skip_warning >= SKIP_WARNING_INTERVAL:
                        LOGGER.warning(
                            "Concurrent frame limit (%d) reached; skipped %d frame(s)",
                            max_tasks, skipped)
                        skipped = 0
                        last_skip_warning = now
                else:
                    if skipped:
                        LOGGER.info("Resuming after skipping %d frame(s)", skipped)
                        skipped = 0
                    state["last_sequence"] = sequence
                    task = asyncio.create_task(
                        services[name].process_frame_async(frame))
                    task.add_done_callback(log_task_result)
                    active.add(task)

                delay, state["deadline"] = plan_next_tick(
                    state["deadline"], interval, time.monotonic())

            active = {task for task in active if not task.done()}

            now = time.monotonic()
            delay = max(0.0, min(state["deadline"]
                                 for state in states.values()) - now)
            await wait_for_interval(stop, delay)
    finally:
        LOGGER.info("Shutting down capture loop...")
        for reader in readers.values():
            reader.stop()
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        for service in services.values():
            await service.aclose()
        closer = getattr(dispatcher, "aclose", None)
        if closer is not None:
            await closer()
        else:  # pragma: no cover - NotificationDispatcher always has aclose
            dispatcher.cleanup()
        if store is not None:
            broadcaster.detach_store()
            store.close()
        LOGGER.info("Capture loop stopped")

    return 0


def validate_config_or_exit() -> None:
    """Print every configuration problem and exit with status 1."""
    errors = Config.validation_errors()
    if not errors:
        return
    print("Configuration validation failed:", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    print("Copy .env.example to .env and fill in the values.", file=sys.stderr)
    raise SystemExit(1)


def launch_dashboard() -> None:
    """Launch the Streamlit dashboard from the project root."""
    LOGGER.info("Launching UI dashboard at http://localhost:8501")
    subprocess.run(
        [sys.executable, '-m', 'streamlit', 'run', DASHBOARD_SCRIPT],
        cwd=PROJECT_ROOT,
        check=False,
    )


def run_with_dashboard() -> None:
    """Run the pipeline in a background thread while the dashboard owns the console."""
    shutdown = threading.Event()
    install_shutdown_handlers(shutdown)

    def run_worker() -> None:
        try:
            asyncio.run(run_pipeline(shutdown))
        except KeyboardInterrupt:
            LOGGER.info("Background processing interrupted")
        except (RuntimeError, ValueError) as exc:
            LOGGER.error("Background processing failed: %s", exc)

    worker = threading.Thread(target=run_worker, name="pipeline", daemon=False)
    worker.start()
    LOGGER.info("Starting RTSP processing with UI dashboard...")

    try:
        launch_dashboard()
    finally:
        LOGGER.info("Signalling background processing to shut down")
        shutdown.set()
        worker.join(timeout=WORKER_SHUTDOWN_TIMEOUT)
        if worker.is_alive():
            LOGGER.warning(
                "Background processing did not stop within %.0fs; check the log for a stuck call",
                WORKER_SHUTDOWN_TIMEOUT)
        else:
            LOGGER.info("Background processing stopped cleanly")


def main() -> None:
    """CLI entry point."""

    parser = argparse.ArgumentParser(description='RTSP Processing System')
    parser.add_argument('--ui', action='store_true',
                        help='Launch with Streamlit GUI only (no background processing)')
    parser.add_argument('--with-ui', action='store_true',
                        help='Launch background processing WITH Streamlit GUI')
    parser.add_argument('--discover', action='store_true',
                        help='List Chromecast devices on the LAN and exit')
    parser.add_argument('--health-check', action='store_true',
                        help='Run dependency health checks and exit')
    args = parser.parse_args()

    configure_logging()

    if args.discover:
        from .google_broadcast import discover_all_chromecasts_async

        devices = asyncio.run(discover_all_chromecasts_async())
        if not devices:
            print("No Chromecast devices found.")
            sys.exit(1)
        for host, cast in sorted(devices.items()):
            info = cast.cast_info
            print(f"{host}\t{info.friendly_name}\t{info.model_name}")
        return

    if args.health_check:
        print_config_summary()
        validate_config_or_exit()
        results = asyncio.run(run_health_checks())
        for name, healthy in results.items():
            print(f"{'OK  ' if healthy else 'FAIL'} {name}")
        sys.exit(0 if all(results.values()) else 1)

    # Camera-opening launches (pipeline, --with-ui, --ui-only preview
    # readers) share one lock: a second instance would exhaust the
    # cameras' RTSP session limit. --discover/--health-check stay lock-free
    # because they never open a camera stream. Acquire BEFORE any camera,
    # config-summary, or dashboard work.
    try:
        lock = SingleInstanceLock().acquire()
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        LOGGER.error(str(exc))
        sys.exit(2)
    try:
        _run_locked(args)
    finally:
        lock.release()


def _run_locked(args: argparse.Namespace) -> None:
    """Run a camera-opening mode while the single-instance lock is held."""
    if args.ui:
        LOGGER.info("Launching UI dashboard only (no background processing)...")
        launch_dashboard()
        return

    # Show configuration at startup
    print_config_summary()
    validate_config_or_exit()

    if args.with_ui:
        run_with_dashboard()
        return

    stop = threading.Event()
    install_shutdown_handlers(stop)
    try:
        exit_code = asyncio.run(run_pipeline(stop))
    except KeyboardInterrupt:
        LOGGER.info("Interrupted; exiting")
        exit_code = 0
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
