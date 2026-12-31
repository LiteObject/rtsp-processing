# RTSP Processing and Google Hub Broadcast System

[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

Async system that captures images from RTSP video streams, analyzes them for human presence using a vision LLM, and broadcasts messages to Google Hub devices when people are detected.

## Features
- **Async/await pipeline** with concurrent frame processing on a monotonic cadence
- **Multiple RTSP cameras** — each camera gets its own reader, schedule, throttle,
  and capture folder, while one dashboard, token budget, and announcement
  dispatcher serve them all
- **Persistent RTSP reader** — one background connection per camera with bounded open and reconnect backoff
- **Two-stage detection** — YOLO for fast screening, then a vision LLM for confirmation and description
- **Vision providers** — DeepSeek (default), OpenAI, and Ollama, selected with `VISION_PROVIDER`; model-level vision allowlist and an optional explicit fallback provider
- **Spoken announcements** — a short `announcement` goes to TTS, the longer `description` stays on the event
- **Cost controls** — per-track cooldown, hourly cap, `analysis_skipped` events, daily token budget, token counts and an optional cost estimate
- **Notification dispatch** — one async API (`await dispatcher.notify(...)`) that fans out to local speakers and the Google Hub concurrently; a blocking `dispatch()` adapter remains for scripts
- **Cross-platform TTS** — local speakers via pyttsx3, with gTTS as an alternate engine
- **Google Hub/Chromecast broadcasting** — bounded by `CHROMECAST_TIMEOUT`, with optional connection reuse and jittered connect retries
- **Duplicate filtering** — suppresses identical notifications within 5 seconds
- **Health checks** for external dependencies, including a zero-token DeepSeek probe
- **SQLite event store** — WAL-mode `events.db` with retention, plus `events.json` for compatibility
- **Streamlit dashboard** — seven pages with auto-refreshing fragments, a live
  MJPEG camera view, gallery, health probe, log tail, and masked settings, styled
  with an Atlas-inspired paper/ink theme, KPI cards, and a pipeline strip
  (`assets/brand.svg` holds the sidebar mark).
- **Privacy controls** — `VISION_FALLBACK_PROVIDER=none`, `detail: low`, local-only Ollama mode, and `CAST_AUDIO_SOURCE=local`
- **Packaging and quality gates** — `pyproject.toml`, `rtsp-processing` console script, ruff, mypy, pytest, coverage

## Requirements
- Python 3.11+
- RTSP-compatible camera or stream
- Google Hub or Chromecast device on the same network, only when `NOTIFICATION_TARGET` is `google_hub` or `both`
- **Local speakers** for TTS notifications (optional)
- **LLM provider**: a DeepSeek or OpenAI API key, or a reachable [Ollama](https://ollama.com/) host such as `llama3.2-vision`, selected with `VISION_PROVIDER`

### Python Packages
Install runtime dependencies with:
```sh
pip install -r requirements.txt
```

Install the tooling used by the checks with:
```sh
pip install -r requirements-dev.txt
```

The project is also installable as a package, which adds the `rtsp-processing`
console command:
```sh
pip install -e ".[dev]"
```

`requirements.txt` lists only direct runtime imports. `requirements.lock` is an
optional constraints file for reproducible installs. The YOLOv8 weights
(`yolov8n.pt`) are downloaded by Ultralytics on first use; they are not stored in
the repository.

**Key dependencies:**
- `ultralytics` — YOLOv8 object detection (downloads model weights on first run)
- `opencv-python` — image processing and RTSP capture
- `langchain-core`, `langchain-openai`, `langchain-ollama` — LLM abstraction
- `pychromecast`, `zeroconf` — Google Hub/Chromecast communication and discovery
- `pyttsx3`, `gTTS`, `pydub` — local text-to-speech
- `streamlit` — web dashboard
- `aiohttp`, `python-dotenv` — health checks and configuration

### Running Unit Tests
Unit tests live in `tests/` and use `pytest`, including async tests and an
end-to-end pipeline test with fake camera/model/Cast dependencies.

```sh
pip install -r requirements-dev.txt
pytest
```

Run the same gates the maintainers use:

```sh
pytest -q --cov=src --cov-report=term-missing
ruff check src tests scripts
mypy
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
# Cameras: JSON list, or the single-camera RTSP_URL fallback
CAMERAS=[{"name":"front","url":"rtsp://user:pass@192.168.1.100/stream"},{"name":"back","url":"rtsp://user:pass@192.168.1.101/stream"}]
RTSP_URL=rtsp://username:password@192.168.1.100/stream
GOOGLE_DEVICE_IP=192.168.1.200   # only for google_hub/both targets

# Vision provider: openai | deepseek | ollama
VISION_PROVIDER=deepseek
VISION_FALLBACK_PROVIDER=none    # frames never go to an unconfigured provider
DEEPSEEK_API_KEY=your_deepseek_api_key_here
DEEPSEEK_MODEL=deepseek-flash    # deepseek-flash accepts images
DEEPSEEK_IMAGE_DETAIL=low
DEEPSEEK_THINKING=disabled

# Optional
IMAGES_DIR=images
MAX_IMAGES=100          # captures older than this are pruned automatically
MAX_IMAGE_BYTES=524288000
JPEG_QUALITY=90
MAX_CONCURRENT_TASKS=5  # frame tasks allowed in flight at once
CAPTURE_INTERVAL=10     # per camera
ANALYSIS_COOLDOWN_SECONDS=60   # per camera
MAX_ANALYSES_PER_HOUR=60       # per camera
DAILY_TOKEN_BUDGET=0    # 0 = unlimited; shared by all cameras
EVENT_STORE_PATH=events.db
EVENTS_RETENTION_DAYS=30
DASHBOARD_ACCESS_TOKEN= # set before exposing the dashboard beyond localhost
CAST_AUDIO_SOURCE=google_tts  # or local to keep speech on the LAN
```

`.env.example` documents every setting with its default.

### Multiple Cameras
Set `CAMERAS` to a JSON list of `{"name", "url"}` objects. Names use letters,
digits, `.`, `_` or `-`, must be unique, and become the event `camera` field,
the capture sub-folder (`IMAGES_DIR/<name>/`), and the `{camera}` token in
`BROADCAST_MESSAGE_TEMPLATE`. When `CAMERAS` is unset, `RTSP_URL` is used as a
single camera named `default`.

```bash
CAMERAS=[{"name":"front","url":"rtsp://user:pass@192.168.1.100/stream"},{"name":"back","url":"rtsp://user:pass@192.168.1.101/stream"}]
```

The JSON must fit on one line, or you can wrap it in single quotes to spread
each camera over its own line:

```bash
CAMERAS='[
  {"name":"front","url":"rtsp://user:pass@192.168.1.100/stream2"},
  {"name":"back","url":"rtsp://user:pass@192.168.1.101/stream2"}
]'
```

Each camera may also carry an optional `preview_url`. Detection keeps using
`url` (usually the lighter substream), while the dashboard's **Live** page
reads `preview_url` — typically the main stream, which is sharper:

```bash
CAMERAS='[
  {"name":"front","url":"rtsp://user:pass@192.168.1.100/stream2","preview_url":"rtsp://user:pass@192.168.1.100/stream1"},
  {"name":"back","url":"rtsp://user:pass@192.168.1.101/stream2","preview_url":"rtsp://user:pass@192.168.1.101/stream1"}
]'
```

The preview stream costs extra camera connections, LAN bandwidth, and decode
CPU (a 1080p main stream is several times the substream); the Live page
downscales it to 960 px before sending.

How the multi-camera process shares work:

| Concern | Scope |
| --- | --- |
| Capture schedule (`CAPTURE_INTERVAL`) | Per camera (independent monotonic deadline) |
| Cooldown and hourly cap | Per camera (`AnalysisThrottle` instance) |
| Daily token budget | Global across cameras |
| In-flight frame tasks (`MAX_CONCURRENT_TASKS`) | Global, protects CPU and provider rate limits |
| Notification dedupe (5 s) | Global, so two cameras cannot double-announce |
| Image retention (`MAX_IMAGES`, `MAX_IMAGE_BYTES`) | Per camera folder |
| Event store | One shared `events.db` with a `camera` column |

Events emitted before an upgrade have a blank camera and appear as `—`/`unknown`.
The store adds the column automatically the first time the worker starts against
an existing database. Processing throughput is bounded by CPU: one YOLO pass runs
per camera per tick, so a handful of cameras per host is realistic.

The dashboard filters by camera on Live events and Detections, groups the 24 h
chart by camera, and gives each configured camera its own tab on Settings
(alongside an All cameras defaults tab). Health checks report one
`rtsp_stream:<name>` result per camera when more than one is configured.

### Person Gate
YOLOv8 screens frames before the vision model runs. It is the **recall** stage:
the vision model confirms people afterwards, and real captures score the nearest
subject as low as 0.28, so `YOLO_CONF` stays at the Ultralytics default.
Precision comes from geometry instead:

```bash
YOLO_MIN_BOX_HEIGHT=0.03   # noise floor, as a fraction of frame height
YOLO_ROI=                  # x,y;x,y;... polygon restricted to your property
YOLO_MIN_HITS=1            # announce on the first hit; 2 needs 2 of 3 frames
YOLO_HIT_WINDOW=3
```

`YOLO_ROI` uses normalized coordinates (0..1) tested against the bottom-centre
of each box, so the region survives resolution changes and ignores people in
the sky. For a 640x360 camera looking across a sidewalk, the bottom 55% of the
frame isolates the yard:

```bash
YOLO_ROI=0.0,0.45;1.0,0.45;1.0,1.0;0.0,1.0
```

Raising `YOLO_MIN_HITS` cuts announcements in noisy scenes but delays the first
one by up to `(YOLO_MIN_HITS - 1) * CAPTURE_INTERVAL` seconds.

`python -m src.app` validates the configuration first and exits with status 1 listing every problem, instead of failing later inside the pipeline. `--ui` only needs enough configuration to read the event store, so it starts without a complete pipeline configuration.

### Direction of travel

`CAPTURE_INTERVAL` is too sparse to see walking direction, so each detection can
collect a sub-second burst of extra YOLO passes and compare the nearest
person's box across it. The announcement then appends a direction sentence:

```bash
MOTION_BURST_FRAMES=4       # burst length, including the analysed frame
MOTION_BURST_INTERVAL=0.4   # seconds between burst frames
MOTION_MIN_CHANGE=0.08      # 8% box-height change counts as movement
MOTION_DOOR_ROI=            # x,y;x,y;... polygon around the door
```

A growing box reads as "The person is approaching the camera."; a shrinking box
as "The person is moving away from the camera.". On a static door camera the
feet also slide down the frame as someone walks toward it, so the classifier
corroborates the box height with the feet's vertical drift and stays silent
when the two disagree. With `MOTION_DOOR_ROI` set, a person whose feet are
inside the polygon is announced as "at the door", and feet moving toward the
polygon read as "approaching the door". The burst adds up to
`(MOTION_BURST_FRAMES - 1) * MOTION_BURST_INTERVAL` seconds before the
notification and no API tokens, because it reuses YOLO. Settings → **Announce
direction of movement** turns the burst on or off while the worker runs,
globally or per camera.

To trigger the gate (and therefore the burst) only once someone steps onto the
property, set `YOLO_ROI` to the walkway/driveway area below the property line —
the gate tests each box's bottom centre, i.e. where the person's feet are:

```bash
# Cover the frame below the property line (57% of the height down)
YOLO_ROI=0.0,0.57;1.0,0.57;1.0,1.0;0.0,1.0
```

By default the ROI gates the whole pipeline: people outside it are not captured
or analysed. Set `YOLO_ROI_ANNOUNCE_ONLY=true` to keep captures and vision
analysis for everyone while only announcing people inside the ROI. Confirmed
people outside it still appear in Detections as **Outside ROI** (image kept,
one vision call per track per cooldown), and the motion burst is skipped for
them because no announcement will follow.

Everything above is also editable per camera in the dashboard: Settings →
camera tab → **Detection ROI** draws a property line on a live snapshot from
that camera's detection stream and saves it to `runtime_settings.json`
(`cameras.<name>.roi`), with **Announce only inside ROI** beside it. Saved
values override `YOLO_ROI` / `YOLO_ROI_ANNOUNCE_ONLY` without a worker restart;
**Clear ROI override** falls back to the `.env` values.

### Config Class
All settings are centralized in `src/config.py` with validation and defaults.

## Event Broadcasting System

The pipeline emits events for detections, images, analysis, and notifications.
The background worker appends them to a SQLite store (`events.db`) and keeps
writing `events.json` for compatibility. The Streamlit dashboard reads the store
read-only and falls back to `events.json` when the store is not available yet.

### Behaviour
- **Cross-process view**: the worker appends; the dashboard reads the same file in WAL mode.
- **Batched JSON**: `events.json` is written at most every 2 seconds, not per event.
- **Durable store**: `events.db` gets one row per event, indexed by time and type.
- **Bounded window**: the in-memory buffer keeps the last 100 events.
- **Retention**: events older than `EVENTS_RETENTION_DAYS` or beyond `EVENTS_MAX_ROWS` are pruned at startup, every 500 appends, and on demand from the dashboard.
- **Graceful shutdown**: a pending write is flushed during cleanup.
- **Atomic persistence**: each JSON write goes to a temporary file and is swapped in with `os.replace`, so a reader never sees half a document.

### Event Types
All events are written through `src/event_schema.py`, so producers and readers share one vocabulary:
- **Detection events** (`detection`) — YOLO results, LLM confirmations, person status
- **Image events** (`image`) — captured files, referenced by the `path` field
- **Analysis events** (`analysis`) — vision results with provider, model, latency, fallback source, and token counts
- **Notification events** (`notification`) — TTS and Google Hub results, plus the confirmed image path
- **Skipped-analysis events** (`analysis_skipped`) — why the vision call did not run (`cooldown`, `hourly_cap`, `token_budget`)

Every event also carries the camera name in its envelope (`camera`), so one
store can be filtered per camera; events written before multi-camera support
have no camera and appear as `unknown`.

Read event payloads with `get_image_path(data)` rather than reading `path` directly; it also understands the `filepath` key written by older versions.

### Usage
Events are emitted automatically; no manual intervention is needed. The dashboard polls the store every two seconds in fragments, so only the live sections refresh.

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

**Discover Cast devices**
```bash
python -m src.app --discover
```

**Run dependency health checks and exit**
```bash
python -m src.app --health-check
```

**What it does:**
- Runs health checks concurrently for the RTSP stream, the configured vision provider, and the Chromecast port
- Captures frames from a persistent RTSP reader (background thread, bounded open, reconnect with backoff)
- Schedules frame processing as asyncio tasks (up to `MAX_CONCURRENT_TASKS` in flight) on a monotonic cadence
- Uses YOLO for the person gate in a worker thread, then the configured vision model for confirmation and description
- Applies the per-track cooldown, hourly cap, and daily token budget before spending a provider call
- Broadcasts the short `announcement` to the configured notification targets when a person is confirmed
- Appends every step to `events.db` (and `events.json`)
- **With UI**: dashboard at http://localhost:8501
- **`--with-ui`**: runs background processing and the dashboard in one command

Captures are kept up to `MAX_IMAGES` and `MAX_IMAGE_BYTES`; the oldest files are pruned before each new capture is written. Images that fail analysis are kept so the failure can be inspected, and images the model rejects are removed.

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
- **Rate**: one setting, `SPEECH_RATE`, drives both local pyttsx3 word rate (`200 × SPEECH_RATE` WPM) and the Cast TTS URL speed.
- **Engines**: pyttsx3 (local) and gTTS (network) are available; the best engine is chosen per platform.
- **Threads**: pyttsx3 engines are created per worker thread and generation is serialized, so concurrent announcements cannot corrupt each other's audio.
- **Playback**: `winsound` on Windows (WAV files play without opening a media player window; other formats fall back to `os.startfile`), `afplay` on macOS, `aplay` on Linux.
- **Voice**: the first available pyttsx3 voice is selected.

#### Test Notifications
```sh
python -m src.notification_dispatcher --test
```
This sends a demo announcement and, with `--test`, a test message to every configured provider.

#### Per-camera announcement controls
Settings has an **All cameras** tab plus one tab per configured camera. Each tab
offers **Enable person-detection announcements**, **Announce direction of
movement**, **Announce only inside ROI**, the **Chromecast announcement volume**
(0–100%), the **announcement template**, the **broadcast schedule**, and the ROI
editor with a live snapshot.
The All cameras tab sets the defaults; a camera tab overrides any of them, and
**Clear all overrides** returns that camera to the defaults.

Per-camera values live under `cameras.<name>` in `runtime_settings.json`
(`RUNTIME_SETTINGS_PATH` moves the file); missing values fall back to the global
keys, then to `.env` (`BROADCAST_VOLUME`, `BROADCAST_MESSAGE_TEMPLATE`,
`YOLO_ROI`, `YOLO_ROI_ANNOUNCE_ONLY`). The worker re-reads the file while it
runs, so switches, volume, template, schedule, and ROI edits apply without a
restart. Capture and analysis keep running while muted or outside a schedule;
scheduled silence is recorded as **Outside schedule** in the event feed. The
explicit test button ignores both the mute switch and the schedule.

**Broadcast only during a schedule** enables a weekly window per scope: choose
the days plus a start and end time in the worker's local time. An end time not
after the start crosses midnight into the next day (for example Friday 22:00 to
06:00). With the toggle off, the scope broadcasts around the clock; a camera
schedule replaces the All cameras schedule entirely, and **Reset schedule**
returns to the inherited default.

### 3. Discover Google Devices
```sh
python -m src.app --discover
```
It prints `host`, friendly name, and model for each Chromecast on the LAN. Discovery remembers the real device UUID, which is reused by later broadcasts when `CAST_KEEP_CONNECTION=true`.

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
python -m streamlit run src/ui_dashboard.py
```

**Dashboard Features:**
- 📊 **Overview** — the three newest confirmed captures with a full-frame detail popup, confirmed persons, captures, notifications, 24 h event count, 24 h activity chart, provider strip, and 24 h token/cost telemetry
- 🎥 **Live** — side-by-side MJPEG previews for every configured camera (using each camera's `preview_url` when set, so previews can run the sharper main stream), with per-camera status and a switch that releases the camera connections
- 📡 **Live events** — filter by type, search payloads, page through history, pause, select a row for a popup with the capture image, analysis telemetry, and announcement, with auto-refreshing fragments
- 📸 **Detections** — thumbnail gallery with a modal detail view showing the description, analysis telemetry, announcement, size, and time; full-size images
- 🩺 **Health** — opt-in dependency checks including the DeepSeek probe, store readability, and a test announcement button
- 📋 **Logs** — tail with level filter and download
- ⚙️ **Settings** — per-camera announcement switches, volume, template, broadcast schedule, and ROI editor with a live snapshot (plus an All cameras defaults tab), masked configuration, data-handling notes, retention summary, and an explicit prune action
- 🔄 **Auto-refresh** — fragments poll the store every 2 seconds without a full page reload
- 🎨 **Theme** — Atlas-inspired tokens in `.streamlit/config.toml` (paper/ink palette, Bahnschrift/Consolas stacks, 5.6 px radii) with KPI cards, section eyebrows, a pipeline strip, and status badges from `src/dashboard/theme.py`

**Design notes:**
- Colors, fonts, radii, and borders live in `.streamlit/config.toml`. The dashboard-owned `.atlas-*` classes in `src/dashboard/theme.py` add what Streamlit has no native equivalent for: KPI cards, page/section eyebrows, the pipeline strip, and fact rows. Keep new CSS on those classes rather than styling Streamlit internals.
- The pipeline strip is a coarse view derived from configuration and stored event counts, not a live probe; use Health for real dependency checks. Status is always icon + text + color, never color alone.
- The sidebar mark is `assets/brand.svg`; replace that file to rebrand the dashboard.

**UI notes:**
- Metrics come from the SQLite store, so they are lifetime and 24 h totals rather than a 100-event window.
- The dashboard opens the store read-only. If `events.db` does not exist yet, it falls back to `events.json` and shows a warning.
- The Live page opens its own RTSP readers per camera and serves them as MJPEG from a random local port; the page only embeds the resulting images. Readers stop after two minutes without a viewer (leaving the page is enough to release them). When the capture worker runs (`--with-ui`), each camera holds two connections: one for detection and one for the dashboard. Allow the port through the local firewall if you watch from another device.
- Set `DASHBOARD_ACCESS_TOKEN` before exposing the dashboard beyond localhost; the page then requires the token before rendering.
- Pruning from the Settings page permanently deletes old events and captures, so it is behind an explicit confirmation checkbox.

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
        MainLoop->>YOLOv8: person boxes (worker thread)
        alt Person detected
            MainLoop->>MainLoop: cooldown / hourly cap / token budget
            MainLoop->>VisionLLM: analyze_image_async(image)
            VisionLLM-->>MainLoop: {person_present, announcement, description}
            MainLoop->>Notifier: await notify(announcement) [background task]
            Notifier->>GoogleHub: send_message_to_google_hub_async()
        else No person
            MainLoop->>MainLoop: cleanup_image()
        end
    end
```

**Design notes:**
- A persistent reader thread per camera owns the RTSP connection and publishes the newest frame; the event loop never opens a stream.
- Frame processing is scheduled as asyncio tasks (up to `MAX_CONCURRENT_TASKS`, default five, process-wide); each camera's schedule is driven by its own monotonic deadline, so cadence does not drift by the capture duration.
- YOLO runs in a worker thread, health checks run concurrently, and announcements run as trackable background tasks so a long broadcast cannot occupy a frame slot.
- One notification dispatcher and one daily token budget are shared by all cameras; throttles are per camera.
- The dashboard reads the SQLite store in fragments; the worker also keeps `events.json` for compatibility.
- The LLM call is bounded by `LLM_TIMEOUT` and retries with exponential backoff; a provider failure trips a circuit breaker and can fall back to `VISION_FALLBACK_PROVIDER`.
- SIGINT/SIGTERM/SIGHUP (and SIGBREAK on Windows) request a graceful shutdown.

## File Overview

### Core Modules
- `src/app.py` — CLI entry point (`--ui`, `--with-ui`, `--discover`, `--health-check`) and the multi-camera capture loop
- `src/stream_reader.py` — Persistent RTSP reader with bounded open and reconnect/backoff; one instance per camera
- `src/services.py` — AsyncRTSPProcessingService: per-camera pipeline orchestration, throttling, announcements; shared token budget
- `src/image_capture.py` — RTSP capture, JPEG quality/resize, thumbnails, retention
- `src/image_analysis.py` — Vision prompt, JSON contract, fallback chain, circuit breaker
- `src/computer_vision.py` — YOLOv8 person boxes
- `src/notification_dispatcher.py` — Local speaker and Google Hub dispatch
- `src/tts_service.py` — pyttsx3/gTTS engine wrapper
- `src/event_broadcaster.py` — Event fan-out to `events.json` and SQLite
- `src/event_store.py` — SQLite schema, queries, retention, read-only mode
- `src/event_schema.py` — Shared event types, typed payloads, payload helpers
- `src/dashboard/` — Theme, data helpers, and page renderers
- `src/ui_dashboard.py` — Thin Streamlit navigation entry point

### Infrastructure
- `src/config.py` — Centralized configuration with aggregated validation
- `src/health_checks.py` — Startup dependency validation, including the DeepSeek probe
- `src/context_managers.py` — Resource cleanup
- `src/google_broadcast.py` — Chromecast/Google Hub messaging, discovery, connection reuse
- `src/llm_factory.py` — Provider registry, vision allowlist, DeepSeek/OpenAI/Ollama clients

### Configuration and tooling
- `pyproject.toml` — Metadata, dependencies, pytest/ruff/mypy/coverage configuration
- `requirements.txt` — direct runtime dependencies
- `requirements-dev.txt` — runtime dependencies plus test/lint tooling
- `requirements.lock` — optional constraints for reproducible installs
- `.env.example` — environment configuration template (every setting)
- `.streamlit/config.toml` — dashboard theme
- `scripts/analysis_demo.py`, `scripts/notify_demo.py`, `scripts/tts_smoke.py` — manual demos
- `scripts/eval_vision.py` — labeled-frame quality evaluation for the vision stage
- `scripts/benchmark_pipeline.py` — local overhead benchmark
- `CONTRIBUTING.md`, `CHANGELOG.md`, `docs/benchmarks.md` — contribution guide, history, measured numbers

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
- **Event persistence**: `events.db` row per event in WAL mode; `events.json` written atomically every 2 seconds with the last 100 events retained.
- **Retention**: events pruned by age (`EVENTS_RETENTION_DAYS`) and row cap (`EVENTS_MAX_ROWS`); captures by count and byte budget.
- **Notifications**: one async dispatcher; duplicate `(message, target)` pairs are suppressed for 5 seconds, and a broadcast never holds a frame slot.
- **Retries**: the LLM call is bounded by `LLM_TIMEOUT` and retries with exponential backoff; Google Cast calls are bounded by `CHROMECAST_TIMEOUT` and connect retries use jitter.
- **Health checks**: run concurrently at startup; failures are logged but do not stop the app.
- **Resource management**: the reader reconnects with exponential backoff and is stopped on shutdown; reused Cast connections are closed on `aclose()`.
- **Logging**: plain-text logs rotate at 10 MB, five backups, and carry a `frame_id` for correlation.

Measured overhead (fake detector/analyzer, Python 3.11 on Windows): ~11 ms per
frame task, ~0.16 ms per emitted event, ~0.02 ms per SQLite append. See
[docs/benchmarks.md](docs/benchmarks.md) for the full table, the Phase 2 soak
results, and the command to reproduce them.

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup,
the local checks (pytest, ruff, mypy, coverage), the code layout, and the
privacy rules that apply to frames and announcements.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/YourFeature`)
3. Run `pytest -q`, `ruff check src tests scripts`, and `mypy`
4. Commit your changes and add a `CHANGELOG.md` entry
5. Push to the branch (`git push origin feature/YourFeature`)
6. Open a pull request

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

These are the current, user-visible gaps:

- **CI**: the GitHub Actions workflow still runs the old command set; the ruff/mypy/coverage matrix is blocked.
- **Cast connection reuse**: opt-in (`CAST_KEEP_CONNECTION=false` by default), so each announcement reconnects.
- **Second-stage verification**: ambiguous frames are not re-checked by a second model.
- **Google Cast TTS**: the default speech source is the unofficial `translate.google.com/translate_tts` endpoint; use `CAST_AUDIO_SOURCE=local` to avoid it.
- **YOLO weights**: downloaded by Ultralytics on first use; no checksum pin is configured.
- **Dashboard auth**: `DASHBOARD_ACCESS_TOKEN` is a shared secret, not per-user accounts or SSO.

## License

This project is licensed under the [MIT License](LICENSE).
