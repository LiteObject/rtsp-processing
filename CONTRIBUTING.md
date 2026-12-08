# Contributing

Thanks for helping improve the RTSP processing pipeline. This guide covers the
local setup, the checks CI would run, and the privacy rules the project follows.

## 1. Set up

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # or: source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env           # then edit .env
```

`requirements-dev.txt` includes the runtime dependencies plus pytest, pytest-cov,
ruff, and mypy. `requirements.lock` is a constraints file captured from a known
working environment; install it with
`python -m pip install -r requirements-dev.txt -c requirements.lock` if you need
byte-for-byte reproducibility.

The project is also installable as a package: `pip install -e ".[dev]"`. That
gives you the `rtsp-processing` console command, which is equivalent to
`python -m src.app`.

## 2. Run it

```powershell
python -m src.app                 # capture + detect + analyze + announce
python -m src.app --with-ui       # same, plus the Streamlit dashboard
python -m src.app --discover      # list Chromecast devices on the LAN
python -m src.app --health-check  # validate config and dependencies
```

The dashboard can also run on its own with
`python -m streamlit run src/ui_dashboard.py`; it reads `events.db` read-only and
falls back to `events.json` when the store does not exist yet.

Demo scripts live in `scripts/` and are not part of the library:

```powershell
python -m scripts.analysis_demo
python -m scripts.notify_demo
python -m scripts.tts_smoke
python -m scripts.eval_vision samples/door --expect-present
python -m scripts.benchmark_pipeline --frames 30 --events 1000
```

## 3. Checks

Run these before opening a pull request; they mirror the intended CI steps:

```powershell
python -m pytest -q
python -m pytest -q --cov=src --cov-report=term-missing
python -m ruff check src tests scripts
python -m mypy
```

- Tests use fakes for the camera, detector, vision provider, TTS, and Cast
  device. `tests/test_integration_pipeline.py` is the end-to-end wiring test.
- Do not add tests that call a real provider or device: they are flaky and cost
  money. Use `scripts/eval_vision.py` for manual quality runs.
- `ruff` and `mypy` settings live in [pyproject.toml](pyproject.toml).

> **CI status:** the GitHub Actions workflow still runs only `pytest`. A reviewed
> replacement (Python 3.11/3.12/3.13 matrix, ruff, mypy, coverage, pip cache, OpenCV
> system libraries) is ready at [docs/ci/quality-gates.yml](docs/ci/quality-gates.yml);
> adopting it is a maintainer decision:
>
> ```powershell
> Copy-Item docs/ci/quality-gates.yml .github/workflows/test.yml -Force
> ```
>
> Until then, run the commands above locally — they are the same gates and take
> about 15 seconds.

## 4. Code layout

| Path | Purpose |
|------|---------|
| `src/app.py` | CLI entry point, signal handling, single `run_pipeline` loop |
| `src/services.py` | Frame pipeline, throttling, announcements, typed events |
| `src/stream_reader.py` | Persistent, bounded RTSP reader |
| `src/computer_vision.py` | YOLO person boxes |
| `src/motion.py` | Burst direction classifier (box growth + feet drift) |
| `src/image_analysis.py` | Vision prompt, fallback chain, circuit breaker |
| `src/llm_factory.py` | Provider registry, vision allowlist, DeepSeek client |
| `src/notification_dispatcher.py` | Local speaker and Cast providers |
| `src/runtime_settings.py` | Live global/per-camera switches, volume, templates, ROI overrides |
| `src/event_broadcaster.py` | `events.json` + SQLite fan-out |
| `src/event_store.py` | SQLite schema, queries, retention |
| `src/dashboard/` | Streamlit theme, data helpers, pages |
| `src/config.py` | Every setting, defaults, and validation |
| `tests/` | Unit, async, and integration tests |

## 5. Privacy rules

The pipeline sends captured frames to a vision model. Treat that as the most
sensitive part of the system:

- Never send a frame to a provider that the user has not configured.
  `VISION_FALLBACK_PROVIDER` defaults to `none` on purpose.
- Keep `detail: low` (or lower resolution) as the default; it reduces both cost
  and the amount of personal data leaving the host.
- Prefer `VISION_PROVIDER=ollama` for fully local deployments.
- `CAST_AUDIO_SOURCE=local` keeps the announcement text on the LAN; the default
  `google_tts` sends the text to Google Translate TTS.
- Do not log API keys, full RTSP URLs, or image bytes. The dashboard masks
  secrets in `src/dashboard/data.py`; keep it that way.
- Captures are pruned by `MAX_IMAGES` and `MAX_IMAGE_BYTES`; events by
  `EVENTS_RETENTION_DAYS` and `EVENTS_MAX_ROWS`.

## 6. Commit conventions

- Keep changes focused; update tests and docs in the same change.
- Reference the finding ID from [IMPROVEMENT_PLAN.md](IMPROVEMENT_PLAN.md)
  (for example `DPS-12`) when a commit addresses a known gap.
- Add an entry to [CHANGELOG.md](CHANGELOG.md) under "Unreleased" for
  user-visible changes.
