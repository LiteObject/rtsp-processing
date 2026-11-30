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
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from .config import Config
from .health_checks import run_health_checks
from .services import AsyncRTSPProcessingService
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


def print_config_summary():
    """Print a clean, simple configuration summary."""
    print("\n" + "="*60)
    print("  🔒 RTSP Security Monitor - Configuration")
    print("="*60)

    # Display configuration values with nice formatting
    print(
        f"  RTSP URL           : {mask_url(Config.RTSP_URL) if Config.RTSP_URL else 'Not Set'}")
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

    # Format broadcast volume with percentage
    volume_percent = int(Config.BROADCAST_VOLUME * 100)
    print(
        f"  Broadcast Volume   : {Config.BROADCAST_VOLUME} ({volume_percent}%)")

    print("="*60 + "\n")


def mask_url(url):
    """Mask sensitive parts of URL."""
    if url and '@' in url:
        parts = url.split('@')
        if ':' in parts[0]:
            masked = parts[0].split(':')
            if len(masked) >= 3:  # protocol://user:pass
                return f"{masked[0]}://{masked[1].split('//')[1]}:***@{parts[1]}"
    return url[:25] + "..." if url and len(url) > 25 else url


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

    One loop serves every CLI mode. Frames come from a persistent
    :class:`RTSPStreamReader`, YOLO runs off the event loop, and the schedule is
    driven by a monotonic deadline.

    Returns:
        int: Process exit code (0 on clean shutdown, 1 on invalid configuration).
    """
    stop = stop_event if stop_event is not None else threading.Event()

    if run_checks:
        health_results = await run_health_checks()
        if not all(health_results.values()):
            LOGGER.warning("Some health checks failed, but continuing...")

    try:
        service = AsyncRTSPProcessingService()
    except ValueError as exc:
        LOGGER.error("Configuration invalid: %s", exc)
        return 1

    reader = RTSPStreamReader(
        service.config.RTSP_URL,
        open_timeout=service.config.RTSP_TIMEOUT,
    ).start()
    interval = service.config.CAPTURE_INTERVAL
    max_tasks = service.config.MAX_CONCURRENT_TASKS
    active: set[asyncio.Task] = set()
    skipped = 0
    last_skip_warning = 0.0
    last_sequence = -1

    LOGGER.info("Starting capture loop (interval=%ss, max_concurrent=%d)",
                interval, max_tasks)

    next_deadline = time.monotonic() + interval
    try:
        while not stop.is_set():
            frame, sequence = reader.latest()
            if frame is None:
                LOGGER.debug("No frame available yet")
            elif sequence == last_sequence:
                # Same frame as the previous tick: nothing new to analyse.
                LOGGER.debug("No new frame since the last tick")
            elif len(active) >= max_tasks:
                skipped += 1
                now = time.monotonic()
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
                last_sequence = sequence
                task = asyncio.create_task(
                    service.process_frame_async(frame))
                task.add_done_callback(log_task_result)
                active.add(task)

            active = {task for task in active if not task.done()}

            delay, next_deadline = plan_next_tick(
                next_deadline, interval, time.monotonic())
            await wait_for_interval(stop, delay)
    finally:
        LOGGER.info("Shutting down capture loop...")
        reader.stop()
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        await service.aclose()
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
    args = parser.parse_args()

    configure_logging()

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
