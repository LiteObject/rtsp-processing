# RTSP Processing and Google Hub Broadcast System

[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

Async system that captures images from RTSP video streams, analyzes them for human presence using a vision LLM, and broadcasts messages to Google Hub devices when people are detected.

## Features
- **Async/await pipeline** with concurrent frame processing
- **RTSP stream capture** with automatic resource cleanup
- **Two-stage detection** — YOLO for fast screening, then an LLM for detailed analysis
- **Cost optimization** — the LLM only runs when YOLO detects a person
- **LLM providers** — OpenAI and Ollama, selected with `LLM_PROVIDER`; the default model per provider comes from `src/llm_factory.py`
- **Notification dispatch** — one async API (`await dispatcher.notify(...)`) that fans out to local speakers and the Google Hub concurrently; a blocking `dispatch()` adapter remains for scripts
- **Cross-platform TTS** — local speakers via pyttsx3, with gTTS as an alternate engine
- **Google Hub/Chromecast broadcasting**
- **Duplicate filtering** — suppresses identical notifications within 5 seconds
- **Health checks** for external dependencies on startup
- **Input validation** and consistent logging
- **Context managers** for proper resource management
- **Streamlit dashboard** for near-real-time monitoring

## Requirements
- Python 3.11+
- RTSP-compatible camera or stream
- Google Hub or Chromecast device on the same network, only when `NOTIFICATION_TARGET` is `google_hub` or `both`
- **Local speakers** for TTS notifications (optional)
- **LLM provider**: an OpenAI API key, or a reachable [Ollama](https://ollama.com/) host such as `llama3.2-vision`, selected with `LLM_PROVIDER`

### Python Packages
Install runtime dependencies with:
```sh
pip install -r requirements.txt
```

Install test tooling as well with:
```sh
pip install -r requirements-dev.txt
```

`requirements.txt` lists only direct runtime imports. The YOLOv8 weights (`yolov8n.pt`) are downloaded by Ultralytics on first use; they are not stored in the repository.

**Key dependencies:**
- `ultralytics` — YOLOv8 object detection (downloads model weights on first run)
- `opencv-python` — image processing and RTSP capture
- `langchain-core`, `langchain-openai`, `langchain-ollama` — LLM abstraction
- `pychromecast`, `zeroconf` — Google Hub/Chromecast communication and discovery
- `pyttsx3`, `gTTS`, `pydub` — local text-to-speech
- `streamlit` — web dashboard
- `aiohttp`, `python-dotenv` — health checks and configuration

### Running Unit Tests
Unit tests are provided in the `tests/` directory and use `pytest`.

Install the test tooling and run all tests:
```sh
pip install -r requirements-dev.txt
pytest
```

To run a specific test file:
```sh
pytest tests/test_process_image.py
```

The manual TTS smoke test lives in `scripts/tts_smoke.py` and is not collected by pytest.

## Configuration

### Environment Variables
Copy `.env.example` to `.env` and configure:
```bash
# Required
RTSP_URL=rtsp://username:password@192.168.1.100/stream
GOOGLE_DEVICE_IP=192.168.1.200   # only for google_hub/both targets

# LLM Provider (openai or ollama)
OPENAI_API_KEY=your_openai_api_key_here
LLM_PROVIDER=openai
OLLAMA_HOST=http://localhost:11434   # used when LLM_PROVIDER=ollama

# Optional
IMAGES_DIR=images
MAX_IMAGES=100          # captures older than this are pruned automatically
MAX_CONCURRENT_TASKS=5  # frame tasks allowed in flight at once
CAPTURE_INTERVAL=10
LLM_TIMEOUT=30
```

`python -m src.app` validates the configuration first and exits with status 1 listing every problem, instead of failing later inside the pipeline. `--ui` only reads `events.json`, so it starts without a complete pipeline configuration.

### Config Class
All settings are centralized in `src/config.py` with validation and defaults.

## Event Broadcasting System

The pipeline emits events for detections, images, analysis, and notifications. The background worker writes them to `events.json`, and the Streamlit dashboard reads that file to show recent activity.

### Behaviour
- **Cross-process view**: the dashboard reads the file written by the background service.
- **Batched persistence**: events are written at most every 2 seconds, not per event.
- **Bounded window**: the in-memory buffer keeps the last 100 events.
- **Graceful shutdown**: a pending write is flushed during cleanup.
- **Atomic persistence**: each write goes to a temporary file and is swapped in with `os.replace`, so a reader never sees half a document. Writes are still batched and last-writer-wins across processes.

### Event Types
All events are written through `src/event_schema.py`, so producers and readers share one vocabulary:
- **Detection events** (`detection`) — YOLO results, LLM confirmations, person status
- **Image events** (`image`) — captured files, referenced by the `path` field
- **Analysis events** (`analysis`) — AI descriptions, including failed or inconclusive calls (`status: "error"`)
- **Notification events** (`notification`) — TTS and Google Hub results, plus the confirmed image path

Read event payloads with `get_image_path(data)` rather than reading `path` directly; it also understands the `filepath` key written by older versions.

### Usage
Events are emitted automatically; no manual intervention is needed. The dashboard polls the file and reloads when the event count or latest timestamp changes.

## Usage

### 1. Run Main Application

**Command Line (Headless)**
```bash
python -m src.app
```

**UI Dashboard Only (No Background Processing)**
```bash
python -m src.app --ui
```

**🔥 Background Processing + UI Dashboard (Recommended)**
```bash
python -m src.app --with-ui
```

**What it does:**
- Runs health checks concurrently for the RTSP stream, the configured LLM provider, and the Chromecast port
- Captures frames from a persistent RTSP reader (background thread, reconnect with backoff)
- Schedules frame processing as asyncio tasks (up to `MAX_CONCURRENT_TASKS` in flight) on a monotonic cadence
- Uses YOLO for the person gate in a worker thread, then the configured vision model for confirmation and description
- Broadcasts to the configured notification targets when a person is confirmed
- **With UI**: dashboard at http://localhost:8501
- **`--with-ui`**: runs background processing and the dashboard in one command

Captures are kept up to `MAX_IMAGES`; the oldest files are pruned before each new capture is written. Images that fail analysis are kept so the failure can be inspected, and images the model rejects are removed.

### 2. Notification System

The dispatcher routes messages to local speakers and/or a Google Hub.

#### Basic Usage
```python
import asyncio

from src.notification_dispatcher import NotificationDispatcher, NotificationTarget

dispatcher = NotificationDispatcher(
    google_device_ip="192.168.1.200",
    google_device_name="Kitchen Display",
)

# Async code: one call per announcement; BOTH runs the providers concurrently.
async def announce():
    ok = await dispatcher.notify("Person detected at front door")
    ok = await dispatcher.notify("Security alert", NotificationTarget.GOOGLE_HUB)
    return ok

asyncio.run(announce())
```

#### Dispatch modes
```python
# Scripts without an event loop can use the blocking adapter.
dispatcher.dispatch("Person walking by")

# Duplicate filtering is automatic and keyed by (message, target):
# the same announcement inside 5 seconds is skipped, a different target is not.
dispatcher.dispatch("Same message")   # First time: sent
dispatcher.dispatch("Same message")   # Within 5 seconds: skipped

# Inside async code always await notify(); dispatch() refuses to block a loop.
```

#### TTS behaviour
- **Rate**: pyttsx3 is driven at `200 × speed` WPM; the local notification provider uses `speed=2.0` (~400 WPM).
- **Engines**: pyttsx3 (local) and gTTS (network) are available; the best engine is chosen per platform.
- **Threads**: pyttsx3 engines are created per worker thread and generation is serialized, so concurrent announcements cannot corrupt each other's audio.
- **Playback**: the default player via `os.startfile` on Windows, `afplay` on macOS, `aplay` on Linux.
- **Voice**: the first available pyttsx3 voice is selected.

#### Test Notifications
```sh
python -m src.notification_dispatcher --test
```
This sends a demo announcement and, with `--test`, a test message to every configured provider.

### 3. Discover Google Devices
Device discovery is implemented as `discover_all_chromecasts_async()` in `src/google_broadcast.py`. A supported command-line entry point is not available yet; this is tracked in `IMPROVEMENT_PLAN.md` (NOT-10).

### 4. Manual Image Capture
Capture a single image using `RTSP_URL` from `.env`:
```sh
python -m src.image_capture
```

### 5. Manual Google Hub Broadcast
Send a custom message to a Google Hub (uses `GOOGLE_DEVICE_IP` from `.env`, or pass `--ip`):
```sh
python -m src.google_broadcast --message "Hello from the RTSP monitor"
```

### 6. Real-time Web Dashboard
Launch the monitoring dashboard using any of these methods:

**Option 1: Through main app (recommended)**
```sh
python -m src.app --ui
```

**Option 2: Direct Streamlit (from project root)**
```sh
streamlit run src/ui_dashboard.py
```

**Option 3: Using standalone runner**
```sh
streamlit run run_ui.py
```

**Dashboard Features:**
- 📊 **Metrics** — counts over the last 100 events (detections, confirmed persons, images, notification success)
- 🖥️ **System Status** — event system, background service, and last detection
- 📸 **Image Gallery** — latest captures (full-size JPEGs; thumbnails are planned)
- 📋 **Event Stream** — recent detection, image, and notification events
- 🔄 **Auto-refresh** — the page reloads when new events appear, otherwise every 3 seconds
- 🎨 **Styling** — custom CSS applied to Streamlit widgets

**UI notes:**
- The page uses a full browser reload rather than in-place updates.
- Metrics are windowed to the last 100 events, not lifetime totals.
- Counters and layout improvements are tracked in `IMPROVEMENT_PLAN.md` (§5.2).

Access at: http://localhost:8501 (or custom port if specified)

## System Architecture: Async Processing Flow

```mermaid
sequenceDiagram
    participant HealthCheck
    participant MainLoop
    participant StreamReader
    participant YOLOv8
    participant VisionLLM
    participant Notifier
    participant GoogleHub

    HealthCheck->>StreamReader: Check stream connectivity
    HealthCheck->>VisionLLM: Validate provider access
    StreamReader-->>MainLoop: latest frame (background thread)
    MainLoop->>MainLoop: asyncio.create_task(process_frame)
    
    par Frame task
        MainLoop->>YOLOv8: person_detected_yolov8 (worker thread)
        alt Person detected
            MainLoop->>VisionLLM: analyze_image_async(image)
            VisionLLM-->>MainLoop: {person_present, description}
            MainLoop->>Notifier: await notify(message) [background task]
            Notifier->>GoogleHub: send_message_to_google_hub_async()
        else No person
            MainLoop->>MainLoop: cleanup_image()
        end
    end
```

**Design notes:**
- A persistent reader thread owns the RTSP connection and publishes the newest frame; the event loop never opens the stream.
- Frame processing is scheduled as asyncio tasks (up to `MAX_CONCURRENT_TASKS`, default five); the schedule is driven by a monotonic deadline, so cadence does not drift by the capture duration.
- YOLO runs in a worker thread, health checks run concurrently, and announcements run as trackable background tasks so a long broadcast cannot occupy a frame slot.
- The dashboard polls the event file for updates; writes are atomic.
- The LLM call is bounded by `LLM_TIMEOUT` and retries with exponential backoff.
- SIGINT/SIGTERM/SIGHUP (and SIGBREAK on Windows) request a graceful shutdown.

## File Overview

### Core Modules
- `src/app.py` — CLI entry point and the single capture loop
- `src/stream_reader.py` — Persistent RTSP reader with reconnect/backoff
- `src/services.py` — AsyncRTSPProcessingService for pipeline orchestration
- `src/image_capture.py` — RTSP capture with a context manager
- `src/image_analysis.py` — Async LangChain vision analysis
- `src/computer_vision.py` — YOLOv8 person detection
- `src/notification_dispatcher.py` — Local speaker and Google Hub dispatch
- `src/tts_service.py` — pyttsx3/gTTS engine wrapper
- `src/event_broadcaster.py` — Event buffer and `events.json` persistence
- `src/event_schema.py` — Shared event types and payload helpers
- `src/ui_dashboard.py` — Streamlit dashboard

### Infrastructure
- `src/config.py` — Centralized configuration with validation
- `src/health_checks.py` — Startup dependency validation
- `src/context_managers.py` — Resource cleanup
- `src/google_broadcast.py` — Chromecast/Google Hub messaging and discovery
- `src/llm_factory.py` — LangChain model factory

### Configuration and tooling
- `requirements.txt` — direct runtime dependencies
- `requirements-dev.txt` — runtime dependencies plus pytest
- `.env.example` — environment configuration template
- `scripts/tts_smoke.py` — manual TTS smoke test

## Performance & Monitoring

### Logging Levels
```bash
# Set logging level for debugging
export PYTHONPATH=.
python -c "import logging; logging.basicConfig(level=logging.DEBUG)" -m src.app
```

### Current behaviour
- **Capture cadence**: one frame per `CAPTURE_INTERVAL` scheduled against a monotonic deadline; a slow frame skips missed slots instead of bursting, and a frame the reader has not replaced is not analysed twice.
- **Concurrency**: up to `MAX_CONCURRENT_TASKS` frame tasks in flight; YOLO, health checks, and announcements do not block the event loop.
- **Event persistence**: written atomically every 2 seconds, last 100 events retained.
- **Notifications**: one async dispatcher; duplicate `(message, target)` pairs are suppressed for 5 seconds, and a broadcast never holds a frame slot.
- **Retries**: the LLM call is bounded by `LLM_TIMEOUT` and retries with exponential backoff; Google Cast calls are bounded by `CHROMECAST_TIMEOUT`.
- **Health checks**: run concurrently at startup; failures are logged but do not stop the app.
- **Resource management**: the reader reconnects with exponential backoff and is stopped on shutdown.
- **Logging**: plain-text logs rotate at 10 MB, five backups.

Measured performance and the remaining bottlenecks are tracked in `IMPROVEMENT_PLAN.md`.

## Contributing

Contributions are welcome! Please open an issue or submit a pull request on GitHub.
For major changes, please open an issue first to discuss what you would like to change.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/YourFeature`)
3. Commit your changes (`git commit -am 'Add new feature'`)
4. Push to the branch (`git push origin feature/YourFeature`)
5. Open a pull request

## Troubleshooting

### UI Dashboard Issues

**Dashboard shows zero counts despite background processing:**
- Ensure you're using the `--with-ui` flag: `python -m src.app --with-ui`
- Check that `events.json` exists in the project root after processing starts
- Verify the background service is running in `logs/rtsp_processing.log`
- Events should appear within a few seconds of the worker writing them

**Auto-refresh not working:**
- Check the browser console for JavaScript errors
- Verify the dashboard shows "🟢 Event System: Active" in the status bar
- Try the "🔄 Refresh" button
- Ensure auto-refresh is enabled with the checkbox

**System status indicators showing errors:**
- **🔴 Background Service: Not Detected** - Start background processing with `python -m src.app --with-ui`
- **🟡 Event System: Idle** - No recent events (last 5 minutes) - check RTSP stream connectivity
- **❓ Last Detection: Unknown** - No detection events recorded yet

**Time formatting inconsistency:**
- All timestamps now use friendly 12-hour format (e.g., "6:45:30 PM")
- System logs and Live Events use consistent formatting

### Google Hub Notification Issues

**"asyncio.run() cannot be called from a running event loop" error:**
- This has been resolved in recent versions
- Google Hub broadcasting now works from both sync and async contexts
- No manual intervention needed - the system auto-detects the context

**Google Hub not responding:**
- Verify device IP in `.env` file: `GOOGLE_DEVICE_IP=192.168.x.x`
- Ensure device and computer are on same WiFi network
- Test connection: `python -m src.google_broadcast --message "test"`

### Performance Issues

**Slow processing or memory issues:**
- Verify `CAPTURE_INTERVAL` is appropriate (default: 10 seconds)
- Monitor log file size in `logs/` (rotated at 10 MB, five backups)
- A `Concurrent frame limit reached` warning means frames are arriving faster than they finish; raise `MAX_CONCURRENT_TASKS` or lengthen `CAPTURE_INTERVAL`
- Stream reconnects are logged as `RTSP stream problem (...); reconnecting in Ns`

## Known limitations

These are the current, user-visible gaps; each is tracked in `IMPROVEMENT_PLAN.md`:

- **Dashboard**: full-page reload every 1.5–3 s; counters cover only the last 100 events.
- **Device discovery**: no supported CLI; use `discover_all_chromecasts_async()` from code.
- **Google Cast TTS**: speech is fetched from the unofficial `translate.google.com/translate_tts` endpoint.
- **YOLO weights**: downloaded by Ultralytics on first use; no checksum pin is configured.

## License

This project is licensed under the [MIT License](LICENSE).
