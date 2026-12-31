# Copilot instructions for rtsp-processing

## What this is

Python 3.11+ service that captures RTSP frames, gates on YOLO person detection,
analyzes frames with a vision LLM, and announces events locally or through
Google Cast. A Streamlit dashboard reads events from SQLite (`events.db`) and
falls back to `events.json`.

## Setup

- `python -m venv .venv`, then activate it.
- `python -m pip install -r requirements-dev.txt` (or `pip install -e ".[dev]"`).
- `Copy-Item .env.example .env`, then fill in values. Never commit `.env` or any
  credential.

## Commands

- Run pipeline: `python -m src.app` (`--with-ui`, `--discover`, `--health-check`).
- Dashboard only: `python -m streamlit run run_ui.py`.
- Tests: `python -m pytest -q` (focus with
  `python -m pytest tests/test_services.py -q`).
- Lint: `python -m ruff check src tests scripts`.
- Types: `python -m mypy`.
- Coverage: `python -m pytest -q --cov=src --cov-report=term-missing`.

## Layout

| Path | Purpose |
|------|---------|
| `src/app.py` | CLI, lifecycle, main capture loop |
| `src/services.py` | Frame pipeline, throttling, announcements |
| `src/stream_reader.py` | Reconnecting RTSP reader |
| `src/computer_vision.py`, `src/person_gate.py` | YOLO detection and gating |
| `src/image_analysis.py`, `src/llm_factory.py` | Vision prompts, provider clients, fallbacks |
| `src/notification_dispatcher.py`, `src/tts_service.py`, `src/google_broadcast.py` | Local and Cast announcements |
| `src/event_store.py`, `src/event_broadcaster.py` | SQLite and `events.json` persistence |
| `src/runtime_settings.py` | Live global and per-camera settings |
| `src/config.py` | All configuration and validation |
| `src/dashboard/` | Streamlit theme, data helpers, pages |
| `tests/` | Unit, async, and integration tests |
| `docs/adr/` | Architecture decision records |

## Conventions

- Keep configuration in `src/config.py`; validate there instead of scattering
  environment reads through the codebase.
- Tests use fakes for the camera, detector, vision provider, TTS, and Cast
  device. Never call real devices or paid providers from tests.
- Privacy: never log API keys, full RTSP URLs, or image bytes. Keep
  `VISION_FALLBACK_PROVIDER=none` and low-detail frames as the defaults.
- Ruff targets Python 3.11 with line length 100; pytest, ruff, and mypy settings
  live in `pyproject.toml`.
- Add user-visible changes to `CHANGELOG.md` under "Unreleased"; record
  architectural decisions in `docs/adr/`.

## Working efficiently

- Do not read generated or runtime data unless the task requires it: `logs/`,
  `images/`, `temp/`, `events.db*`, `events.json`, `.coverage`, `.venv/`, and
  caches.
- Prefer targeted file ranges and grep over loading whole files; run tests with
  `-q` and keep command output short when reporting results.
- `runtime_settings.json` is local runtime state, not source configuration.
