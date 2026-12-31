# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project aims
to follow [Semantic Versioning](https://semver.org/).

## [Unreleased] — 0.2.0

This release covers Phases 0–5 of the improvement plan.

### Added

- **Muse Ember vision provider.** Set `VISION_PROVIDER=muse` with
  `MUSE_API_KEY`, `MUSE_MODEL=muse-ember-1.1`, and
  `MUSE_BASE_URL=https://api.meta.ai` (append `/v1` if Meta requires the
  versioned path) to analyse person-gated frames through Meta's
  OpenAI-compatible API instead of DeepSeek.
- **Per-camera announcement settings and ROI editor.** Settings now has an
  **All cameras** defaults tab plus one tab per camera, covering the mute
  switch, direction-of-movement burst, announce-only ROI mode, Chromecast
  volume, announcement template, and a **Detection ROI** editor: a property-line
  slider drawn over a live snapshot from the camera's detection stream.
  Overrides live under `cameras.<name>` in `runtime_settings.json`, fall back to
  the global switches and `.env` values, and apply without a worker restart
  (`YOLO_ROI` is re-read per frame and the person gate is rebuilt only when the
  policy changes). Every resolved value is isolated per camera, including the
  volume passed to the Cast/local TTS providers.
- **Per-camera broadcast schedules.** Each Settings tab gains a
  **Broadcast only during a schedule** form: pick the days, a start, and an end
  in the worker's local time (an end before the start crosses midnight).
  Outside the window the pipeline still captures and analyses, but skips the
  announcement and records it as **Outside schedule** in the event feed.
  Schedules live under `notification_schedule` as the global default and
  `cameras.<name>.notification_schedule` as a per-camera override in
  `runtime_settings.json`; the worker re-reads them for every announcement, and
  the default stays off so existing setups keep broadcasting around the clock.
- **Direction-of-travel announcements.** Each detection can collect a
  sub-second burst of extra YOLO passes (`MOTION_BURST_FRAMES`,
  `MOTION_BURST_INTERVAL`) and compare the nearest person's box across it, so
  the announcement appends whether the person is approaching or moving away
  from the camera. `MOTION_DOOR_ROI` adds "at the door" / "approaching the
  door" wording. The burst costs no API tokens, adds at most
  `(MOTION_BURST_FRAMES - 1) * MOTION_BURST_INTERVAL` seconds of latency, and
  is controlled at runtime by Settings → **Announce direction of movement**
  (`motion_detection_enabled` in `runtime_settings.json`).
- **Live camera previews.** A new dashboard **Live** page keeps its own
  `RTSPStreamReader` per configured camera and relays the newest frames as
  multipart MJPEG from a local, per-process-keyed endpoint; the page embeds the
  streams as images and shows per-camera status (`src/dashboard/live.py`).
  Readers start on demand and stop after two minutes without a viewer, so
  leaving the page releases the camera connections. Camera names and
  streams are never written to disk. An optional `preview_url` per camera lets
  previews use the sharper main stream while detection keeps the substream.
  The page shows each camera's status as a compact icon beside its name
  instead of a full badge. The feeds sit in one responsive CSS grid driven
  by a compact **Live per row** choice ("1 in a row" / "2 in a row" /
  "3 in a row", remembered for the session) that steps down as the window
  narrows; the title, that choice, and a natural-width **Refresh** button
  share a single header row that wraps instead of squeezing, and each
  feed keeps its 16:9 shape at every width. **Refresh** restarts the
  preview streams so the cameras reconnect.
- **Multiple RTSP cameras in one worker.** `CAMERAS` accepts a JSON list of
  `{"name", "url"}` cameras; `RTSP_URL` remains the single-camera fallback
  (camera `default`). Each camera gets its own reader, monotonic schedule,
  `AnalysisThrottle`, and `IMAGES_DIR/<camera>/` capture folder. The daily token
  budget, `MAX_CONCURRENT_TASKS`, and the notification dispatcher (including its
  5 s dedupe) stay process-wide, so spend, CPU, and announcements remain bounded.
  See [docs/adr/0002-multi-camera-support.md](docs/adr/0002-multi-camera-support.md).
- **Camera-aware events and dashboard.** Every event carries a `camera` field;
  the SQLite store gains a `camera` column (migrated in place with
  `ALTER TABLE`) and index. Live events and Detections filter by camera, the
  24 h chart groups by camera, Settings lists the masked camera URLs, and health
  checks report `rtsp_stream:<name>` per camera.
- **Camera-aware announcements.** `BROADCAST_MESSAGE_TEMPLATE` accepts
  `{camera}`; with multiple cameras configured the built-in default automatically
  becomes `Person detected at {camera}: {desc}`, while explicit templates are
  never overridden.
- **DeepSeek vision descriptions.** `VISION_PROVIDER=deepseek` sends the captured
  frame to `deepseek-flash` and returns `person_present`, `announcement`,
  `description`, and `confidence`. Provider registry with a model-level vision
  allowlist, per-provider model settings, and optional
  `VISION_FALLBACK_PROVIDER`.
- **Announcement contract.** TTS reads a short `announcement`; the longer
  `description` is stored on the event for the dashboard.
- **Cost and spam controls.** Per-track cooldown, hourly analysis cap,
  `analysis_skipped` events, `DAILY_TOKEN_BUDGET`, token totals, and an optional
  cost estimate (`VISION_INPUT_PRICE_PER_M` / `VISION_OUTPUT_PRICE_PER_M`).
- **Image quality settings.** `JPEG_QUALITY`, `CAPTURE_MAX_WIDTH`, thumbnails,
  and a `MAX_IMAGE_BYTES` byte budget for retention.
- **SQLite event store.** WAL-mode `events.db` with indexed queries, retention
  pruning, legacy `events.json` import, and a read-only dashboard mode.
- **Modern dashboard.** Overview (three newest confirmed captures with a detail
  dialog, KPIs, 24 h chart), Live events (filter, search, paging, auto-refresh
  fragments, row selection with a capture detail popup), Detections gallery with a
  detail dialog, Health page with a DeepSeek probe, Logs tail, and a Settings
  page with masked config and prune controls. Optional `DASHBOARD_ACCESS_TOKEN`
  gate. Theme in `.streamlit/config.toml`.
- **Live notification switch.** Settings → “Enable person-detection
  announcements” mutes every target immediately via `runtime_settings.json`;
  capture and analysis keep running while muted. A **Chromecast announcement
  volume** slider sets the device level (overriding `BROADCAST_VOLUME`) before
  each announcement, also without a restart.
- **Local Cast audio.** `CAST_AUDIO_SOURCE=local` synthesizes speech with
  pyttsx3 and serves it to the device from the LAN.
- **Cast connection reuse.** `CAST_KEEP_CONNECTION`, `CAST_CONNECTION_TTL`,
  `CAST_CONNECT_RETRIES` with jittered retries and the real device UUID when
  discovery has seen it.
- **`--discover` CLI command** for Chromecast discovery.
- **Packaging and tooling.** `pyproject.toml` (PEP 621, `rtsp-processing`
  console script), `requirements-dev.txt`, `requirements.lock`, ruff, mypy,
  pytest-cov, and coverage configuration.
- **Tests and evaluation.** Async tests, an end-to-end pipeline test with fakes,
  store and dashboard tests, `scripts/eval_vision.py` for labeled frames, and
  `scripts/benchmark_pipeline.py` with [docs/benchmarks.md](docs/benchmarks.md).

### Changed

- One `run_pipeline` loop with a monotonic cadence, bounded concurrent tasks,
  and graceful `Ctrl+Break`/`SIGTERM` shutdown.
- Persistent RTSP reader with a bounded open timeout; no reconnection storm.
- Notifications run as background tasks, so a slow Cast device cannot block
  frame processing.
- `LLM_PROVIDER` is an alias for `VISION_PROVIDER`; conflicting values are a
  validation error.
- Speech rate is one setting (`SPEECH_RATE`) shared by local TTS and the Cast
  URL.
- Demos moved from library modules to `scripts/`.
- Dashboard layout follows the Atlas design language: paper/ink palette, monospace
  eyebrows and metadata, KPI cards, a capture → detect → analyse → announce
  pipeline strip, Material navigation icons, and a responsive vertical strip on
  narrow screens. Theme tokens live in `.streamlit/config.toml`; only the
  dashboard-owned `atlas-*` classes add custom CSS.

### Fixed

- Configuration validation aggregates every problem and rejects malformed
  numbers instead of silently defaulting.
- `mask_url` no longer leaks RTSP credentials.
- Provider error text in event tables and the overview error panel is redacted,
  so an echoed API-key prefix never reaches the browser.
- Health checks show Healthy/Unavailable badges instead of the detection badge.
- Live events uses a two-row filter card (type pills, then search + pause) so the
  controls stay aligned at every width, and the event table columns are sized
  explicitly with `Detail` as the widest column.
- Live events and the Health "last problem" row render as an HTML table with
  Material status icons that match the navigation set instead of emoji, raw
  status keys for icon mapping, an ellipsis for long detail, and a CSV download
  of the current page. The sidebar logo is now the `RTSP Monitor` wordmark.
- Atomic `events.json` writes (`os.replace` with Windows retries).
- Event-store pruning no longer deadlocks after 500 appends (non-reentrant lock).
- Cast broadcast is fully bounded by `CHROMECAST_TIMEOUT`; blocking library
  calls run off the event loop.
- Per-thread pyttsx3 usage and safe temporary audio files on Windows.
- Dashboard escapes event values and never sends raw secrets to the browser.
- A muted announcement is now recorded as a `notification` event with
  `status: "muted"` instead of only a log line, so the dashboard can explain
  why a confirmed person produced no sound. Muted skips are excluded from the
  "sent" total.
- Event tables show a gate rejection's reason (`YOLO · outside_roi`) instead of
  only the detector name, so ROI drops are visible without opening the payload.
- Live page status captions now refresh every two seconds, so after
  **Refresh** restarts the streams the name, status icon, and frame count
  above each feed catch up with the reconnected cameras instead of staying
  frozen at "Waiting for frames · 0 frames".

### Removed

- `pytest.ini` (merged into `pyproject.toml`).
- `SLEEP_INTERVAL` (the loop uses a monotonic cadence).
- Zero-byte placeholder files and the duplicate `test_tts.py` script.

### Known gaps

- CI workflow (`.github/workflows/test.yml`) still runs only `pytest`; adopting the
  ruff/mypy/coverage matrix is a maintainer decision (a reviewed replacement is ready
  at `docs/ci/quality-gates.yml`).
- `NOT-09` Cast connection reuse is opt-in and off by default.
- `DPS-11` (second-stage verification of ambiguous frames) is not implemented.
