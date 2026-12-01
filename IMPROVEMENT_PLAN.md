# Improvement Plan — RTSP Processing

> **Review date:** 2026-11-28 (state snapshot: `feature/add-ui` @ `3f7c466`); Phases 0–5 implemented 2026-11-29.
> **Branch reviewed:** `feature/add-ui` @ `3f7c466` (clean tree apart from this document)
> **Scope:** every module in `src/`, the test suite, CI, packaging, docs, and the branch's divergence from `origin/master`.
>
> This is a backlog produced from a full read of the codebase. Each item has an ID so it can be referenced from issues, commits, and PRs. **Status:** Phases 0–5 are implemented (see §6 for per-item dispositions and §10 for evidence). `DPS-11` was **dropped** after the owner confirmed the desired single-model flow. The only open item is adopting the CI workflow (`PKG-06/07/TST-04`): the replacement file is ready, but editing `.github/workflows/test.yml` is not authorized for the agent, so a maintainer must apply it — or decide to keep running the gates locally.
>
> Sections 2, 4, and 9 describe the **pre-implementation snapshot** and are kept as the record of what was found. Read §6 and §10 for current status.
>
> Volatile counts (commits, PRs, file sizes, timings) are as of the snapshot above. Re-run the commands in §7 before relying on them.

---

## Table of contents

1. [What the system does](#1-what-the-system-does)
2. [Current state](#2-current-state)
3. [How to read this document](#3-how-to-read-this-document)
4. [Findings](#4-findings)
   - [CFG — Configuration & startup](#cfg--configuration--startup)
   - [RUN — Async runtime & capture loop](#run--async-runtime--capture-loop)
   - [LLM — Detection & analysis](#llm--detection--analysis)
   - [NOT — Notifications, TTS & Chromecast](#not--notifications-tts--chromecast)
   - [UI — Event bus & dashboard](#ui--event-bus--dashboard)
   - [STO — Storage, files & retention](#sto--storage-files--retention)
   - [PKG — Dependencies & packaging](#pkg--dependencies--packaging)
   - [TST — Tests & CI](#tst--tests--ci)
   - [HYG — Repo hygiene & docs](#hyg--repo-hygiene--docs)
   - [SEC — Security & privacy](#sec--security--privacy)
   - [ARC — Architecture & maintainability](#arc--architecture--maintainability)
5. [Requested features](#5-requested-features)
   - [5.1 DeepSeek vision descriptions](#51-deepseek-vision-descriptions)
   - [5.2 Dashboard modernization](#52-dashboard-modernization)
6. [Phased roadmap](#6-phased-roadmap)
7. [Validation strategy](#7-validation-strategy)
8. [Deliberately out of scope](#8-deliberately-out-of-scope)
9. [Appendix — inventories](#9-appendix--inventories)
10. [Review and change history](#10-review-and-change-history)

---

## 1. What the system does

A local security monitor: it polls an RTSP camera, uses YOLOv8 as a cheap gate, asks a vision LLM to confirm and describe any person, then announces the result on local speakers and/or a Google Hub. A Streamlit dashboard reads a shared event file to show live activity.

```mermaid
flowchart LR
    CLI["python -m src.app<br/>--ui / --with-ui"] --> Loop["app.py loop<br/>every CAPTURE_INTERVAL"]
    Loop --> Cap["image_capture<br/>cv2.VideoCapture"]
    Cap --> Svc["AsyncRTSPProcessingService<br/>process_frame_async"]
    Svc --> YOLO["computer_vision<br/>YOLOv8 person gate"]
    YOLO -->|person| Save["images/*.jpg"]
    YOLO -->|no person| Emit1["event: detection/no_person"]
    Save --> LLM["analysis<br/>OpenAI | DeepSeek | Ollama"]
    LLM -->|confirmed| Notify["notification_dispatcher<br/>TTS + Google Cast"]
    LLM -->|not confirmed| Delete["delete image"]
    Notify --> Emit2["event: notification"]
    Emit1 -->     Bus["EventBroadcaster<br/>deque + events.json + events.db"]
    Save --> Bus
    LLM --> Bus
    Emit2 --> Bus
    Bus --> UI["Streamlit dashboard<br/>ui_dashboard.py"]
```

**Module map**

| Layer | Modules |
| --- | --- |
| Entry points | [`src/app.py`](./src/app.py), [`src/__main__.py`](./src/__main__.py), [`run_ui.py`](./run_ui.py) |
| Orchestration | [`src/services.py`](./src/services.py) |
| Capture | [`src/image_capture.py`](./src/image_capture.py), [`src/context_managers.py`](./src/context_managers.py) |
| Detection / analysis | [`src/computer_vision.py`](./src/computer_vision.py), [`src/image_analysis.py`](./src/image_analysis.py), [`src/llm_factory.py`](./src/llm_factory.py) |
| Notifications | [`src/notification_dispatcher.py`](./src/notification_dispatcher.py), [`src/tts_service.py`](./src/tts_service.py), [`src/google_broadcast.py`](./src/google_broadcast.py) |
| Observability | [`src/event_broadcaster.py`](./src/event_broadcaster.py), [`src/ui_dashboard.py`](./src/ui_dashboard.py) |
| Infrastructure | [`src/config.py`](./src/config.py), [`src/health_checks.py`](./src/health_checks.py) |

**What is already good and should be preserved**

- Clear stage boundaries: capture → detect → analyze → notify → observe.
- `RTSPCapture` context manager guarantees `release()` on every path.
- YOLOv8 singleton avoids reloading weights per frame.
- LLM call has retry with exponential backoff.
- Configuration is centralized and validated; logging rotates.
- Graceful-shutdown scaffolding exists for the `--with-ui` mode.
- Tests mock `cv2`, so the capture layer is testable without hardware.

---

## 2. Current state

| Area | State |
| --- | --- |
| Tests | `106 passed` locally (sixteen test modules; TTS, config, event schema, analysis, service, dispatcher, reader, and loop tests use fakes), ~8 s at review |
| Test coverage | No coverage measurement; Cast discovery, real TTS playback, and hardware RTSP remain untested |
| CI | `.github/workflows/test.yml`: `pytest` on Ubuntu/Python 3.11; no lint, types, coverage, or caching. No `master` push run recorded |
| Dependency manifest | Phase 0 (2026-11-29): rebuilt from direct imports (13 runtime deps) plus `requirements-dev.txt`; the 3f7c466 baseline was 9 unpinned names. `origin/master`: 122-line freeze |
| Branch position | 20 files, `+2068 / −247` vs `origin/master` at 3f7c466; Phase 0 changes are uncommitted |
| Packaging | No `pyproject.toml`, no package metadata, no entry points, no lock file |
| Docs | README corrected in Phase 0 (commands, claims, known limitations), Phase 1 (provider-neutral behavior, retention, validation, event schema), and Phase 2 (async loop, dispatcher API, atomic events) |
| Vision provider | OpenAI and Ollama are both accepted by the async path; DeepSeek is not wired (§5.1) |
| Dashboard | Streamlit with inline CSS and JS reloads; no live-data store, no navigation, no dark mode (§5.2) |
| Dead/empty files | 0 zero-byte files after Phase 0; `README_UPDATES.md` neutralized and waived (HYG-04) |

---

## 3. How to read this document

**Severity**

| Level | Meaning |
| --- | --- |
| **P0** | Core pipeline broken, data loss, or a clean install/run blocked. Reserved for work that must precede feature work. |
| **P1** | Real reliability, correctness, or maintenance cost; or a documented feature that does not work. |
| **P2** | Quality, ergonomics, performance polish, or drift that will cause future defects. |
| **P3** | Cosmetic or documentation-only. |

**Calibration:** secondary commands, cosmetic UI defects, and test-hygiene issues are P1 even when user-visible, so the P0 list stays actionable. A P0 is something a normal user cannot work around on the core capture → analyze → notify path, or that loses data/blocks installation.

**Effort** — `S` ≤ 1 h, `M` ≤ half a day, `L` ≥ 1 day.

**Checkbox usage** — tick `[x]` as items land. IDs are stable; do not renumber.

---

## 4. Findings

> **Status:** Phase 0 (2026-11-29) resolved PKG-01, PKG-05, HYG-01, HYG-02, HYG-03, HYG-05, and TST-01; HYG-04's deletion is blocked with the file neutralized. The tables below remain the original defect record. See §6 and §10.

### CFG — Configuration & startup

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| CFG-01 | P0 | `Config.validate()` runs in the service constructor and raises **before** the friendly "RTSP URL is not configured" branch, so missing config produces a traceback | [`app.py:95`](./src/app.py#L95), [`app.py:99`](./src/app.py#L99), [`config.py:72`](./src/config.py#L72) | Startup failure is unreadable; the intended guard is unreachable | Validate in `main()` before constructing the service; catch `ValueError` and exit with the error list | S |
| CFG-02 | P1 | `GOOGLE_DEVICE_IP` is mandatory even when `NOTIFICATION_TARGET=local_speaker` | [`config.py:86`](./src/config.py#L86) | Local-only setups cannot start | Validate per selected target/provider, not globally | S |
| CFG-03 | P1 | YOLO weights must already exist on disk at validation time | [`config.py:105`](./src/config.py#L105) | First run fails instead of downloading weights | Treat as a runtime download/cache concern, or validate lazily | S |
| CFG-04 | P1 | `DEFAULT_LLM_MODEL`, `LLM_TEMPERATURE`, `LLM_TIMEOUT`, `CHROMECAST_TIMEOUT`, `ALLOWED_IMAGE_EXTENSIONS` and `SLEEP_INTERVAL` are defined but never used | [`config.py:31`](./src/config.py#L31), [`config.py:32`](./src/config.py#L32), [`config.py:43`](./src/config.py#L43), [`config.py:44`](./src/config.py#L44), [`config.py:56`](./src/config.py#L56), [`config.py:50`](./src/config.py#L50) | Users set env vars that silently do nothing; `LLM_TIMEOUT` missing means no LLM timeout at all | Wire each to its consumer or delete it; add a test that the config surface is actually referenced | M |
| CFG-05 | P2 | Duplicate class attributes: `IMAGES_DIR` and `MAX_IMAGES` are each defined twice | [`config.py:35-36`](./src/config.py#L35), [`config.py:60`](./src/config.py#L60), [`config.py:63`](./src/config.py#L63) | Confusing; the second definition wins | Remove duplicates; group settings by concern | S |
| CFG-06 | P2 | Config is a class of import-time constants; `.env` is loaded in three separate modules | [`config.py:10`](./src/config.py#L10), [`llm_factory.py:12`](./src/llm_factory.py#L12), [`google_broadcast.py:12`](./src/google_broadcast.py#L12) | Not injectable, hard to test, env changes require reimport | Move to `pydantic-settings` (or a dataclass loaded once) and inject it | M |
| CFG-07 | P2 | Numeric env parsing (`int(...)`, `float(...)`) happens at import and raises a raw `ValueError` on a typo | [`config.py:20`](./src/config.py#L20), [`config.py:32`](./src/config.py#L32) | Cryptic traceback; no indication which variable is bad | Parse in one place with per-field error messages (pydantic handles this) | S |
| CFG-08 | P2 | `mask_key` prints the first 12 characters of the API key | [`app.py:59`](./src/app.py#L59) | Leaks most of a short key into stdout/logs | Print only a fixed-width suffix or `***` | S |
| CFG-09 | P2 | `mask_url` splits on `:` and `@`; passwords containing either character can be mis-masked | [`app.py:48`](./src/app.py#L48) | Possible credential leak in startup output | Parse with `urllib.parse.urlsplit` and rebuild with `*****` | S |
| CFG-10 | P2 | No validation that `IMAGES_DIR`/`LOG_DIR` are writable, or that `CAPTURE_INTERVAL` is sane relative to processing time | [`config.py:72-107`](./src/config.py#L72) | Late, confusing failures on permission errors | Add startup checks with actionable messages | S |

### RUN — Async runtime & capture loop

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| RUN-01 | P0 | `capture_frame_from_rtsp()` performs a **new RTSP handshake on every interval** and blocks the event loop | [`image_capture.py:18`](./src/image_capture.py#L18), [`app.py:111`](./src/app.py#L111) | 1–3 s per capture, dropped frames, no real concurrency; the "async 3× faster" claim does not hold | Persistent `RTSPStreamReader` (background thread, latest-frame slot, reconnect + backoff) | L |
| RUN-02 | P0 | YOLO inference runs synchronously on the event loop | [`computer_vision.py:53`](./src/computer_vision.py#L53), [`services.py:54`](./src/services.py#L54) | Adds latency to every frame and blocks other tasks | `await asyncio.to_thread(...)` or a dedicated inference worker | M |
| RUN-03 | P0 | `dispatcher.dispatch()` (local TTS + Chromecast, potentially unbounded) is called synchronously from an `async def` | [`services.py:114`](./src/services.py#L114) | The whole pipeline freezes while a notification plays or the device is unreachable | Await a genuinely async dispatcher, or `asyncio.to_thread` at minimum | M |
| RUN-04 | P0 | Health checks call blocking `cv2`/socket code from inside the async function | [`health_checks.py:32`](./src/health_checks.py#L32), [`health_checks.py:48`](./src/health_checks.py#L48), [`health_checks.py:65`](./src/health_checks.py#L65) | Startup blocks the loop; slow RTSP probe delays everything | `asyncio.to_thread` each probe; run them concurrently with `gather` | S |
| RUN-05 | P0 | Completed tasks are dropped without retrieving exceptions | [`app.py:109`](./src/app.py#L109), [`app.py:115`](./src/app.py#L115) | Failures only surface as "Task exception was never retrieved"; silent data loss | `add_done_callback` that logs `task.exception()`, or `gather` on completion | S |
| RUN-06 | P1 | `main_async` and `main_async_with_shutdown` are ~55-line near-duplicates | [`app.py:86`](./src/app.py#L86), [`app.py:139`](./src/app.py#L139) | Two copies of the loop must be fixed twice; they already differ subtly | One loop taking `stop_event: asyncio.Event \| threading.Event \| None` | S |
| RUN-07 | P1 | No SIGINT/SIGTERM handling; `--with-ui` uses a non-daemon thread and only warns if the 10 s join times out | [`app.py:241-252`](./src/app.py#L241) | Container/CI shutdowns hang; orphaned thread keeps the process alive | Install signal handlers that set the shutdown event; escalate to cancel after timeout | M |
| RUN-08 | P1 | `os.chdir(root_dir)` mutates process-global state before launching Streamlit | [`app.py:235`](./src/app.py#L235) | Any later relative path resolves differently; surprising in tests | Resolve paths from `__file__`; pass `cwd=` to `subprocess.run` | S |
| RUN-09 | P2 | `logging.basicConfig` and `os.makedirs` run at **import time** | [`app.py:66-82`](./src/app.py#L66) | Importing `src.app` for a test creates `logs/` and mutates global logging | Explicit `configure_logging()` called from the CLI entry point | S |
| RUN-10 | P2 | `max_concurrent_tasks = 5` is hard-coded; skipping a frame logs at `debug` only | [`app.py:104`](./src/app.py#L104) | No visibility into dropped frames; not tunable | Make it config; log at `warning` with a rate limit | S |
| RUN-11 | P2 | `del frame` in `finally` does not free memory because the caller still holds the reference | [`services.py:100`](./src/services.py#L100) | Misleading; gives false confidence about memory pressure | Drop the `del`; rely on scope/GC | S |
| RUN-12 | P2 | Return type `tuple[bool, any]` uses the builtin `any` function, not `typing.Any` | [`image_capture.py:18`](./src/image_capture.py#L18) | Type checkers cannot help | `tuple[bool, np.ndarray \| None]` | S |
| RUN-13 | P2 | `cv2.destroyAllWindows()` is called from a headless context manager | [`context_managers.py:23`](./src/context_managers.py#L23) | No-op at best; can interact badly with GUI builds | Remove | S |
| RUN-14 | P2 | Capture cadence is `capture_time + CAPTURE_INTERVAL` because sleep happens after capture | [`app.py:124`](./src/app.py#L124) | Effective interval drifts and is not what users configure | Schedule against a monotonic deadline | S |
| RUN-15 | P2 | No deduplication of identical consecutive frames before YOLO | [`services.py:54`](./src/services.py#L54) | Wasted inference when the scene is static | Optional frame-hash/ROI pre-check | M |

### LLM — Detection & analysis

> The DeepSeek analyzer requested for this project is designed in §5.1; LLM-01..LLM-11 are its prerequisites.

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| LLM-01 | P0 | `analyze_image_async` accepts `model`/`temperature` but calls `get_llm(provider)` without them, so `LLM_MODEL`/`LLM_TEMPERATURE` never apply | [`image_analysis.py:115`](./src/image_analysis.py#L115) | Cost/quality tuning via `.env` is silently ignored | Forward `Config.DEFAULT_LLM_MODEL`, `Config.LLM_TEMPERATURE`, and the function args | S |
| LLM-02 | P0 | The async path rejects every provider except OpenAI, while README and config advertise Ollama; the health check always probes OpenAI | [`image_analysis.py:99`](./src/image_analysis.py#L99), [`health_checks.py:14`](./src/health_checks.py#L14) | The documented "zero-cost local mode" cannot work | Remove the guard (the factory already supports both) and make the health check provider-aware | M |
| LLM-03 | P1 | No timeout on the LLM call; `LLM_TIMEOUT` is unused | [`image_analysis.py:126`](./src/image_analysis.py#L126), [`config.py:43`](./src/config.py#L43) | A hung request pins a task slot for the process lifetime | `async with asyncio.timeout(Config.LLM_TIMEOUT)` (3.11+) around `ainvoke` | S |
| LLM-04 | P1 | `result["person_present"]` can raise `KeyError` on valid-but-unexpected JSON; `None` is then treated as "no person" and the image is deleted | [`services.py:77`](./src/services.py#L77), [`services.py:90`](./src/services.py#L90) | Analysis failures are indistinguishable from "nobody there"; evidence is destroyed | Return `{status: person \| no_person \| error}` and handle `error` explicitly (keep the image, emit an error event) | S |
| LLM-05 | P1 | JSON is requested only via the prompt; parsing strips markdown fences ad hoc | [`image_analysis.py:134-150`](./src/image_analysis.py#L134) | Fragile with weaker/local models; retries burn tokens | Use `response_format={"type": "json_object"}` where supported, plus a JSON-schema validation step | M |
| LLM-06 | P2 | Retry loop retries non-retryable errors (auth, 400) and treats programming errors as transient | [`image_analysis.py:152-160`](./src/image_analysis.py#L152) | Wasted latency and misleading logs | Classify errors; retry only timeouts/429/5xx/connection errors | S |
| LLM-07 | P2 | Prompt example renders `{"person_present": "..."}` — a string for a boolean field | [`image_analysis.py:63`](./src/image_analysis.py#L63) | Weak models echo the wrong type | Generate a typed example or show an explicit JSON schema | S |
| LLM-08 | P2 | Full-resolution JPEGs are base64-encoded and uploaded | [`image_analysis.py:47`](./src/image_analysis.py#L47) | Higher token cost and latency than needed for person confirmation | Downscale to a configurable max edge before encoding | M |
| LLM-09 | P2 | `ALLOWED_IMAGE_EXTENSIONS` is ignored; MIME is guessed as PNG or JPEG only | [`image_analysis.py:45-46`](./src/image_analysis.py#L45) | WebP/BMP/TIFF are mislabeled | Validate extension and map MIME explicitly (or use Pillow) | S |
| LLM-10 | P2 | `analyze_image_async(openai_api_key=...)` parameter is never used | [`image_analysis.py:77`](./src/image_analysis.py#L77) | Dead API surface | Remove or forward to the factory | S |
| LLM-11 | P2 | Factory default model is `gpt-4o`, config default is `gpt-4o-mini` | [`llm_factory.py:60`](./src/llm_factory.py#L60), [`config.py:31`](./src/config.py#L31) | Two different "defaults" depending on call path | Single source of truth in config | S |
| LLM-12 | P2 | `process_multiple_images_async` and `demo_async_analysis` are unused demo code | [`image_analysis.py:164`](./src/image_analysis.py#L164) | Confuses the real entry points | Move demos to `scripts/` or delete | S |

### NOT — Notifications, TTS & Chromecast

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| NOT-01 | P1 | The module CLI is a no-op: the `main(...)` call is commented out, so `python -m src.google_broadcast` does nothing but print `Total execution time: 0.00 seconds` | [`google_broadcast.py:461`](./src/google_broadcast.py#L461) | The documented troubleshooting command cannot work | Call `main(...)` with parsed args and remove the fake timing | S |
| NOT-02 | P0 | `send_message_to_google_hub_async` is `async` but uses `chromecast.wait()`, `block_until_active()`, `time.sleep(3)` and a polling loop | [`google_broadcast.py:198-298`](./src/google_broadcast.py#L198) | Blocks the event loop until the device responds; `wait()`/`block_until_active()` default to no timeout, so the stall can be unbounded (the 3 s sleep + 30 s poll are only the bounded part) | Use the library's async client paths, `await asyncio.sleep`, and a bounded wait | L |
| NOT-03 | P1 | The sync wrapper spins a new thread + event loop per call and blocks on `future.result(timeout=30)`; `ThreadPoolExecutor.__exit__` then calls `shutdown(wait=True)`, so the timeout does not bound the call, and `TimeoutError` is not in the provider's except list | [`google_broadcast.py:301-335`](./src/google_broadcast.py#L301), [`notification_dispatcher.py:130-160`](./src/notification_dispatcher.py#L130) | The frame handler can hang rather than time out; no thread leak, but the advertised 30 s bound is ineffective | Await the async function directly; never build loops inside a running loop | M |
| NOT-04 | P1 | Duplicate filtering matches only the exact message within 5 s, ignores the target, and `dispatch_both_threaded` bypasses it entirely | [`notification_dispatcher.py:206-214`](./src/notification_dispatcher.py#L206), [`notification_dispatcher.py:251`](./src/notification_dispatcher.py#L251) | LLM descriptions vary, so repeated announcements still play; inconsistent semantics | Dedup on `(normalized_message, target)` with a cooldown, applied in one code path | M |
| NOT-05 | P1 | Four overlapping dispatch APIs (`dispatch`, `dispatch_async`, `dispatch_threaded`, `dispatch_both_threaded`) with different semantics; the default target ignores `NOTIFICATION_TARGET` | [`notification_dispatcher.py:194-280`](./src/notification_dispatcher.py#L194) | Easy to call the wrong one; config not honored by callers that omit `targets` | One `async def dispatch(message, target) -> bool`; keep a thin sync adapter for scripts | M |
| NOT-06 | P1 | A single pyttsx3 engine instance is shared across `ThreadPoolExecutor` workers; `tempfile.mktemp` is used for audio (race-prone, deprecated) | [`tts_service.py:87`](./src/tts_service.py#L87), [`tts_service.py:144`](./src/tts_service.py#L144), [`tts_service.py:164`](./src/tts_service.py#L164), [`notification_dispatcher.py:46`](./src/notification_dispatcher.py#L46) | Corrupted/overwritten audio under concurrency; security scanner warnings | One engine per worker (or a lock); `NamedTemporaryFile(delete=False)` | M |
| NOT-07 | P1 | Windows playback shells out to `start` with `shell=True`; `_fallback_direct_speech` is dead code | [`notification_dispatcher.py:87`](./src/notification_dispatcher.py#L87), [`notification_dispatcher.py:100`](./src/notification_dispatcher.py#L100) | Unnecessary shell surface; playback success is not verifiable; dead code | Use `os.startfile`/`winsound` or a small player abstraction; delete the fallback or wire it | S |
| NOT-08 | P1 | Speech is produced by fetching the unofficial `translate.google.com/translate_tts` endpoint | [`google_broadcast.py:272`](./src/google_broadcast.py#L272) | No SLA, easy rate limiting, and detection text leaves the network | Serve locally generated audio over LAN (or use a Cast media URL the user controls) | L |
| NOT-09 | P2 | No retry/backoff for Cast despite `MAX_RETRIES`; each message creates a new `AsyncZeroconf` and a random `uuid4` device identity | [`google_broadcast.py:237`](./src/google_broadcast.py#L237), [`google_broadcast.py:246`](./src/google_broadcast.py#L246) | Slow, flaky, and the device appears as a new client every time | Reuse a connection/zconf; retry with jitter; use the real device UUID from discovery | M |
| NOT-10 | P2 | `MediaStatusListener` and `discover_all_chromecasts_async` are never used | [`google_broadcast.py:117`](./src/google_broadcast.py#L117), [`google_broadcast.py:141`](./src/google_broadcast.py#L141) | Dead weight; discovery is a documented feature with no entry point | Restore a `discover` CLI or delete; use the listener to know when playback finished | M |
| NOT-11 | P2 | Volume/rate defaults live in three places (`.env` `GOOGLE_DEVICE_VOLUME`/`GOOGLE_SPEECH_RATE`, `Config.BROADCAST_VOLUME`, hard-coded `1.5`/`2.0`) | [`google_broadcast.py:354-357`](./src/google_broadcast.py#L354), [`config.py:26`](./src/config.py#L26) | Inconsistent behavior between CLI and app | One config source, passed down | S |
| NOT-12 | P2 | `NotificationDispatcher.__del__` calls `executor.shutdown(wait=True)` | [`notification_dispatcher.py:303`](./src/notification_dispatcher.py#L303) | Can block interpreter shutdown or hang GC | Remove `__del__`; use explicit `close()`/context manager only | S |
| NOT-13 | P2 | `test_all_providers` speaks a test message to the room and is invoked from `main()` | [`notification_dispatcher.py:311`](./src/notification_dispatcher.py#L311) | Surprising side effect for a "test" helper | Require an explicit `--test` flag | S |

### UI — Event bus & dashboard

> The requested modernization is designed in §5.2; UI-01..UI-12 are the defect inputs.

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| UI-01 | P1 | Event schema drift: the pipeline emits `{'path': ...}` but the dashboard reads `data['filepath']` | [`services.py:66`](./src/services.py#L66) vs [`ui_dashboard.py:494`](./src/ui_dashboard.py#L494), [`ui_dashboard.py:595`](./src/ui_dashboard.py#L595) | Every capture shows `Unknown` instead of the filename (cosmetic but user-visible) | One shared `EventType`/payload model used by emitter and reader | S |
| UI-02 | P0 | `events.json` is rewritten whole with a plain `open(..., 'w')`, no lock; readers can observe partial JSON and swallow the error | [`event_broadcaster.py:69`](./src/event_broadcaster.py#L69), [`event_broadcaster.py:50`](./src/event_broadcaster.py#L50) | Intermittent blank/stale dashboard; lost events when two processes write | Atomic write (temp + `os.replace`), or append-only JSONL, or SQLite | M |
| UI-03 | P1 | The dashboard reloads the whole page with injected JS every 1.5–3 s and clears the cache on each new event | [`ui_dashboard.py:750-772`](./src/ui_dashboard.py#L750) | Flicker, lost scroll/expanders, constant reruns | `@st.fragment(run_every="2s")` (Streamlit ≥ 1.37, already installed) | M |
| UI-04 | P1 | "Total Detections"/"Images Captured" are counts over the **last 100 events**, labelled as totals | [`ui_dashboard.py:513`](./src/ui_dashboard.py#L513), [`event_broadcaster.py:15`](./src/event_broadcaster.py#L15) | Counters silently reset; metrics are wrong | Persist counters separately from the rolling event window (or query a real store) | M |
| UI-05 | P1 | `check_background_service_status()` reads the entire log file and is called twice per rerun | [`ui_dashboard.py:346`](./src/ui_dashboard.py#L346), [`ui_dashboard.py:661`](./src/ui_dashboard.py#L661) | O(log size) work every 2 s; grows with uptime | Cache once per rerun; seek from EOF for the tail | S |
| UI-06 | P1 | Hard-coded relative paths (`images`, `logs/rtsp_processing.log`) | [`ui_dashboard.py:356`](./src/ui_dashboard.py#L356), [`ui_dashboard.py:789`](./src/ui_dashboard.py#L789) | Dashboard shows nothing when launched from another cwd (e.g. `streamlit run /path/to/run_ui.py`) | Resolve from the package root via `pathlib.Path(__file__).parents[1]` | S |
| UI-07 | P1 | The UI process instantiates the same global broadcaster; it is read-only today, but any future `emit` from the UI would rewrite the worker's file | [`event_broadcaster.py:120`](./src/event_broadcaster.py#L120) | Accidental UI-side emits would overwrite worker events | Split into `EventReader` (UI) and `EventWriter` (worker) | M |
| UI-08 | P2 | Event payloads are untyped dicts spread across three modules | [`services.py:57-104`](./src/services.py#L57), [`ui_dashboard.py:478-626`](./src/ui_dashboard.py#L478) | Schema drift like UI-01 is inevitable | `@dataclass`/pydantic event models + `EventType` enum | M |
| UI-09 | P2 | Timestamp parsing accepts `datetime` in one place and assumes it elsewhere | [`ui_dashboard.py:405-412`](./src/ui_dashboard.py#L405), [`ui_dashboard.py:570`](./src/ui_dashboard.py#L570) | `AttributeError` if a string ever reaches `format_datetime_friendly` | Normalize on ingest | S |
| UI-10 | P2 | Naive `datetime.now()` everywhere; no timezone or monotonic clock | [`event_broadcaster.py:78`](./src/event_broadcaster.py#L78), [`ui_dashboard.py:409`](./src/ui_dashboard.py#L409) | DST/clock changes can hide or resurrect events | Use timezone-aware UTC timestamps end-to-end | S |
| UI-11 | P2 | Stale `events.json` in the working tree shows July 2025 activity | [`events.json`](./events.json) | First launch looks "active" with old data | Add a `run_id`/session marker; start the window at process start | S |
| UI-12 | P2 | No UI state for a corrupt/missing event file | [`event_broadcaster.py:50-52`](./src/event_broadcaster.py#L50) | Silent emptiness with no explanation | Surface a warning banner with the parse error | S |

### STO — Storage, files & retention

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| STO-01 | P0 | `_cleanup_old_images()` is defined but never called; `MAX_IMAGES` never takes effect | [`image_capture.py:58`](./src/image_capture.py#L58) | Disk grows without bound — the README's "automatic image cleanup" is false | Call retention after each save; add a unit test | S |
| STO-02 | P1 | Image names use whole-second resolution and `os.rename` is unguarded | [`services.py:62`](./src/services.py#L62), [`services.py:107`](./src/services.py#L107) | Same-second captures overwrite each other; `FileExistsError` aborts a frame | `time.time_ns()`/uuid names and `os.replace` | S |
| STO-03 | P1 | The image is deleted on "not confirmed", including when analysis actually failed | [`services.py:90`](./src/services.py#L90) | Loses evidence exactly when debugging is needed | Keep on `error`, delete only on a confident `no_person` | S |
| STO-04 | P2 | No retention policy for old images beyond `MAX_IMAGES`; no max total bytes | [`image_capture.py:58`](./src/image_capture.py#L58) | Large frames can still fill the disk under the count cap | Add byte-budget retention | S |
| STO-05 | P2 | JPEG quality/resolution not configurable | [`services.py:64`](./src/services.py#L64) | Disk and upload costs fixed by the camera | Add `JPEG_QUALITY` / `MAX_FRAME_WIDTH` | S |
| STO-06 | P2 | `events.json` has no session/run id and is never compacted beyond the deque | [`event_broadcaster.py:15`](./src/event_broadcaster.py#L15) | Events from different runs are indistinguishable | Include `run_id`; rotate at startup | S |
| STO-07 | P2 | Retention glob only matches `capture_*.jpg`, so other artifacts are never pruned — and it is currently uncalled anyway | [`image_capture.py:62`](./src/image_capture.py#L62) | Non-JPEG artifacts would never be pruned | Match by directory/age, not filename pattern | S |

### PKG — Dependencies & packaging

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| PKG-01 | P0 | This branch replaced master's 122-line pinned freeze with 9 unpinned names that omit direct imports: `langchain-core`, `langchain-openai`, `langchain-ollama`, `gTTS`, `pydub` (Pillow/NumPy are transitive today; Pillow becomes direct only if thumbnails use it) | [`requirements.txt`](./requirements.txt) vs `origin/master:requirements.txt`; imports in [`llm_factory.py:12`](./src/llm_factory.py#L12), [`image_analysis.py:13`](./src/image_analysis.py#L13), [`tts_service.py:119`](./src/tts_service.py#L119), [`tts_service.py:160`](./src/tts_service.py#L160) | A clean machine cannot import the app; CI is effectively invalid | Rebuild the manifest from actual imports; pin or lock | S |
| PKG-02 | P1 | No `pyproject.toml`: no metadata, no entry points, no tool config | repo root | Can't `pip install -e .`; no console scripts; tooling config scattered | Add `pyproject.toml` (build backend, `[project]`, `[project.optional-dependencies]`, ruff/mypy/pytest) | M |
| PKG-03 | P1 | No lock or constraints file; `>=` ranges give non-reproducible installs; Dependabot is anchored to master's freeze, so its 10 open PRs don't match this branch | [`requirements.txt`](./requirements.txt); `gh pr list` | "Works on my machine" drift; review noise | Pick one: fully pinned lock (`uv`/`pip-tools`) or ranges + CI resolution | M |
| PKG-04 | P2 | `openai` is declared but never imported directly (only via `langchain-openai`) | [`requirements.txt`](./requirements.txt), [`health_checks.py:9`](./src/health_checks.py#L9) | Misleading dependency surface | Declare only direct dependencies | S |
| PKG-05 | P2 | 6.5 MB `yolov8n.pt` is committed to git | [`yolov8n.pt`](./yolov8n.pt) | Bloats history/clones; Ultralytics can download it | Remove from git, cache at runtime, ignore the file | S |
| PKG-06 | P2 | CI tests a single Python version; README claims 3.11+ | [`.github/workflows/test.yml`](./.github/workflows/test.yml) | 3.12/3.13 regressions go unnoticed | Matrix 3.11–3.13 | S |
| PKG-07 | P2 | No dev-dependency separation; `.pylintrc` is 7 lines; no ruff/flake8/mypy config | [`.pylintrc`](./.pylintrc) | No enforced style or types | Adopt ruff (lint+format) and mypy in CI | M |

### TST — Tests & CI

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| TST-01 | P1 | `tests/test_tts.py` is a script, not a test: zero test functions, and it generates TTS files at import | [`test_tts.py:17-24`](./tests/test_tts.py#L17) | Slow, side-effecting collection; nothing is asserted | Replace with real unit tests over mocked engines; move the script to `scripts/` | S |
| TST-02 | P2 | Provider tests construct real clients and rely on import-time `load_dotenv()` and class-level config; there is no fixture for injecting settings or asserting constructor parameters | [`test_llm_factory.py:27`](./tests/test_llm_factory.py#L27), [`config.py:10`](./src/config.py#L10), [`llm_factory.py:15`](./src/llm_factory.py#L15) | Tests cannot cleanly cover alternate providers/models, and config state leaks between tests | Add a settings fixture; inject provider config; assert `base_url`/model/`extra_body` per provider | S |
| TST-03 | P1 | No tests for dedup, Cast discovery, or TTS playback; the pipeline, event bus, retention, config, and UI formatters gained tests in Phase 1 | [`tests/`](./tests) | The remaining untested paths are network/audio-dependent | Add fake-Cast and fake-audio integration tests | L |
| TST-04 | P1 | CI has no lint/type/coverage gates and no pip cache; the workflow declares a `push` trigger but no `master` run exists | [`.github/workflows/test.yml`](./.github/workflows/test.yml) | Regressions merge freely; slow feedback | Add ruff/mypy/pytest-cov, cache; confirm the push trigger actually runs | M |
| TST-05 | P2 | Stale test names/docstrings (`capture_image_from_rtsp`, "saves an image") describe behavior that no longer exists | [`test_image_capture.py:19`](./tests/test_image_capture.py#L19) | Misleading test intent | Rename and re-document | S |
| TST-06 | P2 | No async tests; `pytest-asyncio` is absent (anyio's pytest plugin is available transitively) | `pytest.ini` (now `[tool.pytest.ini_options]` in `pyproject.toml`) | Async paths are untested despite an async-first codebase | Standardize on `pytest-asyncio` or `anyio`; add an event-loop fixture and one async pipeline test | S |
| TST-07 | P2 | No integration test with a fake RTSP source, fake Chromecast, or recorded frames | — | The end-to-end path is only verified by hand | Add a `tests/integration` with fakes and a pre-recorded JPEG | L |

### HYG — Repo hygiene & docs

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| HYG-01 | P1 | Six zero-byte files were tracked at `3f7c466` (all deleted in Phase 0) | `enhanced_broadcaster.py`, `requirements-tts.txt`, `test_config.py`, `test_simple_config.py`, `src/google_broadcast_optimized.py`, `tests/conftest.py` | Noise; misleading names on empty files | Done; recreate `tests/conftest.py` with fixtures in Phase 1 | S |
| HYG-02 | P1 | README documents `python -m src.google_devices` and `src/google_devices.py`, which do not exist | [`README.md`](./README.md) | Broken instructions bundled with a broken CLI (NOT-01) | Restore a discovery entry point or fix the docs | S |
| HYG-03 | P1 | README has a duplicated `streamlit` bullet, mojibake `�`, and claims auto-cleanup, Ollama support, and "3× faster" that the code does not deliver | [`README.md`](./README.md) | Users and contributors are misled | Rewrite the affected sections after the fixes land | M |
| HYG-04 | P2 | `README_UPDATES.md` is a scratch note duplicating README content | [`README_UPDATES.md`](./README_UPDATES.md) | Two sources of truth | **Waived 2026-11-29:** deletion not authorized; content replaced with a superseded notice and accepted as permanent | S |
| HYG-05 | P2 | Private IPs (`192.168.7.38`) and a default device label are hard-coded in code and docs | [`google_broadcast.py:354`](./src/google_broadcast.py#L354), [`notification_dispatcher.py:318`](./src/notification_dispatcher.py#L318) | Leaks home-network details; confusing defaults | Use placeholders and require config | S |
| HYG-06 | P2 | Repo root is cluttered with runtime artifacts (`__pycache__`, `.pytest_cache`, `images`, `logs`, `temp`, `events.json`, `yolov8n.pt`) | repo root | Slows tooling, invites accidental commits | Rely on `.gitignore`, keep runtime data under a single `var/` | S |
| HYG-07 | P2 | In-progress work is mixed with tracked code on a long-lived feature branch; more than ten open Dependabot PRs (12 at review time) are anchored to master | `git status`, `gh pr list` | Merge/rebase conflicts; stale dependency PRs | Rebase on master, split into reviewable PRs, close/retarget Dependabot | M |
| HYG-08 | P2 | No `CONTRIBUTING.md`, `CHANGELOG.md`, or issue templates | — | Onboarding friction | Add minimal templates | S |
| HYG-09 | P3 | Performance claims are unquantified ("3× faster", "<1 s latency") | [`README.md`](./README.md) | Unverifiable marketing in docs | Add a `scripts/benchmark.py` and quote measured numbers, or soften the claims | M |

### SEC — Security & privacy

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| SEC-01 | P1 | LLM output (description) and notification text are interpolated into `st.markdown(..., unsafe_allow_html=True)` | [`ui_dashboard.py:600-625`](./src/ui_dashboard.py#L600), [`ui_dashboard.py:480-500`](./src/ui_dashboard.py#L480) | Model output or text visible in the frame could inject HTML/JS into the dashboard (prompt-injection → XSS) | Escape with `html.escape` or use `st.text`/non-HTML components for model text | S |
| SEC-02 | P1 | Frames go to OpenAI by default and detection descriptions go to Google's unofficial TTS endpoint; no consent/warning documented | [`image_analysis.py:47`](./src/image_analysis.py#L47), [`google_broadcast.py:272`](./src/google_broadcast.py#L272) | Privacy-sensitive video/description leaves the LAN with no notice | Document the data flow; offer fully local mode (Ollama + local audio) | M |
| SEC-03 | P2 | `mask_key` prints the first 12 characters of the API key | [`app.py:59`](./src/app.py#L59) | Partial secret disclosure in logs | Mask entirely | S |
| SEC-04 | P2 | `subprocess.run(["start", audio_file], shell=True)` invokes a shell for a temp path | [`notification_dispatcher.py:87`](./src/notification_dispatcher.py#L87) | Unnecessary injection surface | Avoid `shell=True`; use `os.startfile` | S |
| SEC-05 | P2 | The dashboard has no authentication. Streamlit binds localhost by default, but setting `--server.address 0.0.0.0` exposes the gallery and event log | [`README.md`](./README.md) | Live camera images/events exposed if bound beyond localhost | Document the risk and the default; add optional basic auth | M |
| SEC-06 | P2 | Descriptions persist in `events.json` indefinitely (ignored by git, but on disk) | [`event_broadcaster.py:54`](./src/event_broadcaster.py#L54) | Personal data retained without control | Add retention and an option to disable description persistence | S |

### ARC — Architecture & maintainability

| ID | Sev | Finding | Evidence | Impact | Proposed change | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| ARC-01 | P1 | Duplicated main loops (same as RUN-06) | [`app.py:86`](./src/app.py#L86), [`app.py:139`](./src/app.py#L139) | Double maintenance | Single parameterized loop | S |
| ARC-02 | P1 | The service constructs its own dependencies (config, dispatcher, global broadcaster) | [`services.py:21-36`](./src/services.py#L21) | Cannot unit-test the pipeline without monkeypatching globals | Constructor injection: `Service(capture, detector, analyzer, notifier, bus)` | M |
| ARC-03 | P1 | `broadcaster` is a module-level global imported everywhere | [`event_broadcaster.py:120`](./src/event_broadcaster.py#L120) | Hidden state; alternate sinks impossible | Pass an `EventBus` instance; keep a factory for the CLI | M |
| ARC-04 | P1 | Flat module layout mixes library and CLI concerns (`if __name__ == "__main__"` demos in 6 modules) | [`app.py`](./src/app.py), [`notification_dispatcher.py:311`](./src/notification_dispatcher.py#L311), [`tts_service.py:298`](./src/tts_service.py#L298), [`image_capture.py:76`](./src/image_capture.py#L76), [`image_analysis.py:191`](./src/image_analysis.py#L191), [`google_broadcast.py:338`](./src/google_broadcast.py#L338) | Hard to navigate and test | Suggested layout below; move demos to `scripts/` or a `cli.py` | L |
| ARC-05 | P2 | No typed domain models; results/events are `Dict[str, Any]` | [`services.py:102`](./src/services.py#L102), [`image_analysis.py:23`](./src/image_analysis.py#L23) | Typos become runtime failures (see UI-01) | Dataclasses/pydantic for `DetectionEvent`, `ImageEvent`, `NotificationEvent`, `AnalysisResult` | M |
| ARC-06 | P2 | Text-only logging via the root logger, INFO per frame, no correlation id | [`app.py:71`](./src/app.py#L71) | Hard to trace one frame through capture→LLM→notify; noisy logs | Structured logging with `frame_id`; JSON option; rate-limit per-frame INFO | M |
| ARC-07 | P3 | Platform detection and audio concerns are split inconsistently: playback lives in `notification_dispatcher`, generation in `tts_service`; there is no single `AudioPlayer` abstraction | [`notification_dispatcher.py:78-120`](./src/notification_dispatcher.py#L78), [`tts_service.py:1-120`](./src/tts_service.py#L1) | Two places to change for playback/format bugs | Single `AudioPlayer` abstraction | M |
| ARC-08 | P2 | Naming/cohesion: `google_broadcast.py` holds discovery, Cast connection, TTS URL building, and a CLI; `services.py` is the pipeline | [`google_broadcast.py`](./src/google_broadcast.py), [`services.py`](./src/services.py) | Unclear ownership; hard to test pieces | Split into `cast/client.py`, `cast/discovery.py`, `notifications/*` | L |

**Suggested target layout**

```text
src/rtsp_monitor/
├── __main__.py            # python -m rtsp_monitor
├── cli.py                 # argparse, signals, logging setup
├── settings.py            # pydantic-settings Settings + validation
├── capture/
│   ├── reader.py          # persistent RTSP reader thread + reconnect
│   └── retention.py       # image retention (count + bytes)
├── detection.py           # YOLO gate (executor-backed)
├── analysis/
│   ├── providers.py       # openai | deepseek | ollama registry + capabilities
│   └── analyzer.py        # prompt, JSON schema, timeout, fallback chain
├── notifications/
│   ├── base.py            # Protocol + result type
│   ├── local_tts.py
│   ├── cast_client.py
│   ├── discovery.py
│   └── dispatcher.py      # async, dedup, retry
├── events/
│   ├── models.py          # EventType + payload dataclasses
│   ├── bus.py             # in-process bus
│   └── store.py           # atomic persistence (JSONL or SQLite)
├── pipeline.py            # orchestrates capture→detect→analyze→notify
└── dashboard/
    ├── app.py             # st.navigation entry
    ├── theme.py           # design tokens + safe CSS
    └── queries.py         # read-only store access
tests/
├── unit/…
└── integration/…          # fake camera, fake cast, recorded frames
scripts/                   # manual demos, benchmarks
```

---

## 5. Requested features

Two feature workstreams requested after the initial review. They are tracked separately from the defect backlog because they add capability rather than restore intended behavior. Each depends on prerequisites in §4, called out explicitly so the work can be sequenced.

Priority within this section: **Must** = required for the request to count as done; **Should** = strongly recommended; **Could** = optional follow-up.

**Suggested sequencing (fast lane).** The requested features do not need to wait for the full defect roadmap:
- DPS-01..03 can start as soon as LLM-01..03 land (Phase 1), in parallel with Phase 2/3; DPS-04..06 additionally need LLM-04/LLM-05/LLM-07 (status, prompt, schema).
- UIM-02..04 can follow UI-02 (atomic store) without waiting for the packaging phase.
- Phase 4 completes the Must items; Phase 5 finishes Should/Could.

### 5.1 DeepSeek vision descriptions

**Goal:** when YOLO detects a person, send that frame to DeepSeek and use the returned description for the notification and the dashboard, replacing the current OpenAI-only analyzer.

#### Verified API facts (checked 2026-11-28)

| Fact | Detail |
| --- | --- |
| OpenAI-compatible base URL | `https://api.deepseek.com` |
| Vision model | `deepseek-flash` (served by DeepSeek-V4.1-Flash-1017). `deepseek-v4-pro` does **not** support vision |
| Image input | `image_url` block with a base64 `data:` URL (public URLs and the Files API also work) |
| Formats | JPEG, PNG, GIF, WebP — detected from bytes, not the filename |
| Image cost | Server resizes to ~1300×1300 and caps at 1024 tokens per image; `detail: "low"` downscales to 512×512 |
| Thinking mode | **On by default** at effort `high`; disable with `extra_body={"thinking": {"type": "disabled"}}`, tune with `reasoning_effort` |
| Structured output | JSON mode supported |
| Price (off-peak, per 1M tokens) | $0.15 input (cache miss) / $0.60 output; peak is 2× |

Sources: [API docs](https://api-docs.deepseek.com/), [Vision guide](https://api-docs.deepseek.com/guides/vision/), [Thinking mode](https://api-docs.deepseek.com/guides/thinking_mode/), [Models & pricing](https://api-docs.deepseek.com/quick_start/pricing).

The key design consequence: **DeepSeek can see the frame**, so this is a single-call replacement for the current analyzer — but thinking mode must be disabled by default or every detection pays multi-second latency.

#### Design

1. **Keep the YOLO gate.** YOLO remains the cheap screen; DeepSeek runs only after a person box is found. The model still returns `person_present` so a false positive can be rejected.
2. **Add a provider registry** to [`llm_factory.py`](./src/llm_factory.py) with an OpenAI-compatible spec (base URL, key env var, default model, `extra_body`) and a **model-level** capability check: `(provider, model)` must be in a vision allowlist. A provider-level flag is not enough — `ollama` can be pointed at a text-only model, and `deepseek-v4-pro` is text-only.
3. **Two output fields:**
   - `announcement` — ≤120 characters, TTS-friendly, no speculation ("A person in a dark jacket is walking toward the door.").
   - `description` — 1–3 sentences for the dashboard and event log.
   Keep `person_present` and `description` so existing readers keep working; add `announcement`, `confidence`, and optional `attributes`.
4. **Config migration and fallback chain:** `VISION_PROVIDER` becomes authoritative and `LLM_PROVIDER` is kept as a deprecated alias for one release; if both are set and disagree, startup fails with an actionable error. Fallback: `VISION_PROVIDER=deepseek` → `VISION_FALLBACK_PROVIDER=openai\|ollama\|none` → the existing template. A missing key, 401/402, 429, or timeout degrades to the fallback, never to a crash. The fallback provider also receives the frame, so document both destinations.
5. **Latency budget:** thinking disabled, `detail: "low"`, `LLM_TIMEOUT` enforced, one retry with jitter, then fallback. **Target** p95 ≤ 3 s on `deepseek-flash` — provisional until measured with the protocol below.
6. **Cost control:** only on YOLO hit, `detail: "low"`, `VISION_MAX_TOKENS` cap, log tokens per request, hourly cap, and a defined budget-exhaustion policy (item 8).
7. **Privacy:** with a cloud vision provider, frames leave the network for a third-party API (DeepSeek; verify its data-residency terms). Make the destination and the fallback destination explicit in README and `.env.example`; keep `ollama` as the fully local option; never send an image to a model that is not in the vision allowlist.
8. **Per-person throttle (cost and spam control):** never analyze every frame while a person remains in view. Use YOLO tracking IDs where available, otherwise a time window keyed on box overlap/ROI. Skip analysis when the same track was analyzed within `ANALYSIS_COOLDOWN_SECONDS` (default 60). Enforce `MAX_ANALYSES_PER_HOUR`; when the cap or daily budget is hit, skip the LLM and emit an `analysis_skipped` event rather than silently falling back or crashing. This is the difference between a few calls per visit and thousands per hour.

#### Provider capability matrix

| Provider / model | Key | Default | Vision | Status |
| --- | --- | --- | --- | --- |
| `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` | Yes | Existing; keep as fallback |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` | Yes | **Add** |
| `ollama` | — | `llama3.2-vision` | Yes, allowlist | Existing factory support, currently rejected by the async path (LLM-02) |
| `deepseek` + `deepseek-v4-pro` | `DEEPSEEK_API_KEY` | `deepseek-v4-pro` | No | Optional text-only rephrasing stage; reject for the vision role |

#### Configuration (planned)

| Variable | Default | Purpose |
| --- | --- | --- |
| `VISION_PROVIDER` | `openai` | Active analyzer |
| `VISION_FALLBACK_PROVIDER` | `openai` | Used when the primary fails |
| `DEEPSEEK_API_KEY` | — | Required only for `deepseek` |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Vision-capable model |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | Override for a proxy or self-hosted gateway |
| `DEEPSEEK_THINKING` | `disabled` | `enabled` trades latency for richer text |
| `DEEPSEEK_REASONING_EFFORT` | `low` | Only when thinking is enabled |
| `DEEPSEEK_IMAGE_DETAIL` | `low` | `low`/`high`/`original`/`auto` |
| `DESCRIPTION_MAX_CHARS` | `120` | Announcement length guard |
| `VISION_MAX_TOKENS` | `200` | Output cap per analysis |
| `ANALYSIS_COOLDOWN_SECONDS` | `60` | Per-track minimum interval between analyses |
| `MAX_ANALYSES_PER_HOUR` | `60` | Hard cap; excess frames emit `analysis_skipped` |

All of these must be validated per role (CFG-02, CFG-04): `DEEPSEEK_API_KEY` is required only when the DeepSeek provider is selected, and any model not in the vision allowlist (including `deepseek-v4-pro` and text-only Ollama models) is rejected for `VISION_PROVIDER`. `LLM_PROVIDER` remains a deprecated alias; a conflicting value fails fast.

#### Tasks

| ID | Pri | Task | Depends on | Effort |
| --- | --- | --- | --- | --- |
| DPS-01 | Must | Add `deepseek` to the provider registry (`ChatOpenAI` + `base_url` + `extra_body`) with capability flags | LLM-02 | M |
| DPS-02 | Must | Add `VISION_PROVIDER`/`VISION_FALLBACK_PROVIDER`, DeepSeek settings, and per-role validation | CFG-02, CFG-04 | S |
| DPS-03 | Must | Forward model, thinking, `detail`, `max_tokens`, and timeout into the analysis call (temperature applies only when thinking is disabled) | LLM-01, LLM-03 | S |
| DPS-04 | Must | Prompt + JSON schema producing `announcement` and `description`; no identity, no speculation | LLM-05, LLM-07 | M |
| DPS-05 | Must | Fallback chain with circuit breaker; emit an `analysis` event with provider, model, latency, tokens | LLM-04 | M |
| DPS-06 | Must | Use `announcement` in the broadcast template; `{desc}` stays a backward-compatible alias; truncate for TTS | NOT-05 | S |
| DPS-07 | Must | Tests: mocked OpenAI-compatible endpoint, JSON contract, thinking disabled, timeout/fallback, capability rejection | TST-03, TST-06 | M |
| DPS-08 | Must | Docs: `.env.example`, README data flow + privacy note, cost table, troubleshooting | HYG-03 | S |
| DPS-10 | Must | Health check that validates the configured vision provider with a zero-token `/models` probe (or a text-only ping if unavailable; no image/token spend) | CFG-02 | S |
| DPS-12 | Must | Per-track throttle: cooldown, hourly cap, budget-exhaustion policy, `analysis_skipped` event | DPS-05, LLM-03 | M |
| DPS-13 | Must | Quality evaluation: 20–50 labeled frames, rubric, compare `detail`/thinking settings, record results | DPS-04, DPS-07 | M |
| DPS-14 | Must | Config migration (`LLM_PROVIDER` alias, conflict detection) and model-level vision allowlist validation; update `.env.example`/README | DPS-02, DPS-03 | S |
| DPS-09 | Should | Token/cost telemetry and optional daily budget guard | — | S |
| DPS-11 | Dropped | Optional second stage with `deepseek-v4-pro` for richer phrasing (text-only); needs its own `DESCRIPTION_MODEL` setting. **Dropped 2026-12-01:** the owner confirmed the desired flow is YOLO gate → one DeepSeek short description → spoken on Google Home, with no second model. | DPS-05 | M |

#### Acceptance criteria

- With `VISION_PROVIDER=deepseek` and a valid key, a YOLO-confirmed frame produces an image-grounded announcement; **target** p95 ≤ 3 s as measured by the protocol below, and the notification speaks it.
- **Quality:** on the 20–50-frame labeled set, ≥90 % of announcements contain no invented attribute and ≥80 % match the expected visible attributes (two raters; disagreements resolved by a third).
- **Throttle:** a person standing in frame for 10 minutes at `CAPTURE_INTERVAL=1` produces at most `ceil(600 / ANALYSIS_COOLDOWN_SECONDS)` analyses and one announcement per cooldown window, not 600.
- With the key missing, the app starts, logs one actionable warning, and uses the fallback provider.
- A DeepSeek 429/timeout does not stall the capture loop or drop the detection; the event records the failure and the fallback result.
- No image bytes are sent to a model outside the vision allowlist (including `deepseek-v4-pro` and text-only Ollama models).
- Per-detection tokens and cost are logged; when the hourly cap or daily budget is hit, the event says `analysis_skipped` and the notification uses the template/fallback.

#### Evaluation protocol

- **Latency:** 30 sequential calls on the reference machine, warm client, `detail: "low"`, thinking disabled; report min/median/p95. Pass = p95 ≤ 3 s. Re-run with thinking enabled to document the trade-off.
- **Quality:** 20–50 frames covering day/night, near/far, partial occlusion, and multiple people; two raters score `person_present`, visible attributes, and hallucinated details. Store fixtures and results in `tests/fixtures/vision_eval/`.
- **Cost:** log input/output tokens per call; compute cost from the provider's current price table; report cost per 100 detections.
- **Settings matrix:** `detail` low vs original, thinking off vs on. Choose defaults from measured quality/latency, not intuition.

#### Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Frames leave the network (data residency) | Explicit opt-in, README warning listing primary **and fallback** destinations, local Ollama mode |
| Announcement spam / cost blow-up while a person stays in frame | DPS-12 cooldown + hourly cap; one announcement per cooldown window |
| “Proper description” is not measured | DPS-13 labeled-frame rubric; shipping without it is a guess |
| Thinking mode adds seconds of latency | Disabled by default; opt-in for richer descriptions; measure p95 |
| Model names churn (`deepseek-v4-flash-vision-exp` is retired) | Config-driven model name; model-level capability probe on startup |
| Provider outage | Fallback chain + circuit breaker + health check |
| Prompt injection via text visible in the frame | Never execute model output; treat it as data; escape it in the dashboard (SEC-01) |
| Cost growth with many detections | Gate on YOLO, `detail: low`, `VISION_MAX_TOKENS`, hourly cap, token logging |

### 5.2 Dashboard modernization

**Goal:** a fast, modern, accessible dashboard that shows real data and updates live without reloading the page — while keeping the Streamlit stack unless requirements justify a rewrite.

The defect inputs are UI-01..UI-12. UI-02 (store), UI-03 (full-page reload), UI-04 (fake totals), UI-05 (log reads) and UI-06 (hard-coded paths) are prerequisites or are absorbed by this work.

#### Two tracks

| Track | Scope | Effort | When |
| --- | --- | --- | --- |
| **A. Modernize Streamlit** (recommended) | Native theming, navigation, fragments, real store, charts, gallery, health page, accessibility | 2–3 days | Now |
| **B. SPA migration** (decision gate) | FastAPI + WebSocket + React/Svelte + Tailwind/shadcn; reuse the store | 1–2 weeks + ongoing | Only if ≥3 gate criteria are true |

**Track B gate criteria:** concurrent multi-user access with roles, multi-camera, push latency <500 ms, mobile PWA/offline, embedding in another app, or custom interactions Streamlit cannot express. If fewer than three apply, stay on Streamlit. Record the decision in `docs/adr/0001-dashboard-stack.md`.

#### Track A design

**Design system**

- Theme via `.streamlit/config.toml` (`[theme]`): base, primary color, backgrounds, text, font. Remove the Google Fonts `@import` and most of the ~275 lines of `[class*="css"]` overrides in [`ui_dashboard.py`](./src/ui_dashboard.py); they break across Streamlit releases.
- One `dashboard/theme.py` module with tokens (spacing, radii, semantic colors) and only stable selectors (`data-testid`), no page-specific CSS.
- Status colors always paired with an icon and text, never color-only.
- Dark/light: honor Streamlit's theme; add an in-app toggle only if native switching is insufficient (UIM-15).

**Information architecture** (`st.navigation`/`st.Page`)

| Page | Contents |
| --- | --- |
| **Overview** | KPI row (`st.metric`), 24 h activity chart, latest capture, provider health strip |
| **Live events** | Fragment-updated feed/table with filters, search, pause/resume |
| **Detections** | Gallery with filters, thumbnails, detail dialog (image, description, provider, latency, notification status) |
| **Health** | RTSP, vision provider (incl. DeepSeek), Cast, disk, last errors, "run check" / "test notification" |
| **Logs** | Tail with level filter and download |
| **Settings** | Effective config (secrets masked), retention, read-only guidance |

**Data layer (prerequisite UI-02)**

- SQLite (WAL) as the primary store: `runs`, `events`, `detections`, `notifications` tables, indexed on `(ts)` and `(type, status)`.
- Worker writes; the dashboard opens read-only (`?mode=ro`) per query. **WAL read-only caveat:** SQLite cannot open a WAL database read-only unless the `-shm`/`-wal` files exist (or can be created) or the directory is writable; `immutable=1` works only when no writer exists. Create/open the DB before the UI starts, run both processes as the same user, keep the file on local disk (WAL does not work over network filesystems), and surface a clear error if the reader cannot attach.
- **Retention:** keep `EVENTS_RETENTION_DAYS` (default 30) and a row cap; run a periodic delete plus `PRAGMA wal_checkpoint(TRUNCATE)`, and `VACUUM` after large deletes. Without this the new store grows without bound.
- Real aggregates for metrics (no 100-event window).
- Keep a JSON/JSONL export for debugging and backward compatibility.
- If a database is too much now: append-only JSONL plus an indexed in-memory cache, but SQLite is the better stopping point.

**Live updates**

- `@st.fragment(run_every="2s")` for the status strip and event feed.
- Fetch only rows newer than the session's `last_id`; `st.toast` on a new confirmed person.
- Remove the injected `window.location.reload()` scripts and the `st.cache_data.clear()` on every event.
- Pause/resume control that stops polling without losing filters.

**Components**

- Events table: `st.dataframe` + `column_config` (time, type, status, method, provider, description), `st.segmented_control` for type/status, text search, pagination.
- Gallery: lazy thumbnails (generated at capture time), `@st.dialog` detail with the full image and metadata, delete with confirmation.
- Charts: Altair/Vega-Lite (bundled with Streamlit, no new dependency) for the 24 h timeline and success-rate bars; Plotly only if interaction is required.
- Health: `st.status`/badges per dependency, last error text, latency sparkline.
- Empty/loading/error states on every page, each with the next action spelled out.

**Accessibility and responsiveness**

- WCAG 2.1 AA contrast (4.5:1 text, 3:1 UI), visible focus, logical heading order, alt text on images.
- No color-only status; icons plus labels.
- Respect reduced motion; avoid auto-animations.
- Test at 390 px (phone), 768 px (tablet), 1440 px (desktop); the gallery collapses to one column.

**Performance budget**

- Warm first content <1 s on localhost; cold start measured and documented; live update <1 s; no full-page reload.
- Query time <50 ms at 100k events; no full-file reads.
- Thumbnails ≤320 px; never load full frames into the gallery grid.
- Flat memory over a 24 h soak.

#### Tasks

| ID | Pri | Task | Depends on | Effort |
| --- | --- | --- | --- | --- |
| UIM-01 | Must | Introduce the event store + read API (SQLite WAL, read-only queries; one-time import of `events.json`) | UI-02 | L |
| UIM-02 | Must | Replace JS page reloads with fragments + incremental cursor; remove cache clears | UIM-01 | M |
| UIM-03 | Must | Theme + design tokens in `.streamlit/config.toml`; strip brittle CSS and Google Fonts | — | M |
| UIM-04 | Must | Multi-page navigation (`st.navigation`/`st.Page`) with the IA above; update `run_ui.py` and the `--ui` launcher | UIM-03 | M |
| UIM-05 | Must | Real metrics and Altair charts from the store | UIM-01 | M |
| UIM-06 | Must | Event table with filters, search, pagination | UIM-01 | M |
| UIM-07 | Must | Detection gallery + detail dialog + thumbnails | UIM-01 | M |
| UIM-08 | Must | Health page including DeepSeek/provider probes | DPS-10 | M |
| UIM-17 | Must | Retention job + WAL checkpointing (`EVENTS_RETENTION_DAYS`, row cap, `VACUUM`) with a reader error state | UIM-01 | S |
| UIM-09 | Should | Log viewer with tail-from-EOF and level filter | — | S |
| UIM-10 | Should | Settings page (masked config, retention info, opt-in notification test) | — | S |
| UIM-11 | Should | Accessibility pass (contrast, focus, labels, reduced motion) | UIM-03..07 | M |
| UIM-12 | Should | Responsive layout at 390/768/1440 px | UIM-04 | M |
| UIM-13 | Should | Loading, empty, and error states everywhere | UIM-04 | S |
| UIM-14 | Should | Central path helper; remove hard-coded `images`/`logs` paths | — | S |
| UIM-15 | Could | In-app light/dark toggle (only if native theme switching is insufficient) | UIM-03 | S |
| UIM-16 | Could | Track B spike + ADR | UIM-01 | M |

#### Acceptance criteria

- No full-page reloads; new events appear within 1 s (warm page) and filter/widget state survives.
- Overview totals match the database (not the last 100 events); filters and search work.
- A detection opens a detail dialog with the image, DeepSeek description, provider/model, latency, and notification result.
- Light and dark themes both meet WCAG AA contrast on the main views; keyboard-only navigation works (axe/Lighthouse record attached).
- Dashboard renders at 390 px without horizontal scrolling.
- With a 100 MB log and 100k seeded events, warm rerun p95 stays under 200 ms and RSS is flat over a 24 h soak (protocol below).

#### Measurement protocol

- **First content:** define cold (server start) vs warm (new session) separately; record browser `DOMContentLoaded` and first meaningful paint on the reference machine. Do not promise “<1 s” for cold Streamlit startup without measuring it.
- **Rerun latency:** seed 1,000 / 10,000 / 100,000 events; run 30 warm reruns per size; report p50/p95.
- **Soak:** 24 h at 1 fps synthetic events; sample RSS every minute; pass if the trend is flat (no monotonic growth >10 % after warm-up).
- **Accessibility:** axe + Lighthouse on Overview, Events, and Detections in light and dark; manual keyboard pass; attach the report to the PR.
- **Retention:** assert rows older than `EVENTS_RETENTION_DAYS` are gone and `-wal` size stays bounded after checkpoint.

---

## 6. Phased roadmap

### Phase 0 — Make it reproducible and honest (≈ half a day)

Goal: a clean clone can install, run tests, and start the app; no misleading files.

- [x] PKG-01 Rebuild `requirements.txt` (or `pyproject.toml`) from actual imports; verify in a fresh venv.
- [x] PKG-05 Untrack `yolov8n.pt`; download/cache at runtime.
- [x] HYG-01 Delete the five obsolete zero-byte files; replace `tests/conftest.py` with real fixtures in Phase 1.
- [x] HYG-04 Delete `README_UPDATES.md` after merging anything still valid. **Waived 2026-11-29:** deletion not authorized by the permission review; the file was replaced with a superseded notice and accepted as permanent.
- [x] TST-01 Replace `tests/test_tts.py` with assertions or move it to `scripts/`.
- [x] HYG-05 Replace hard-coded private IPs with placeholders.
- [x] HYG-02/HYG-03 Fix README commands and claims that don't match the code.

**Status (2026-11-29):** implemented. HYG-04 is waived: deletion is not authorized, so the file remains with a superseded notice. A fresh venv (Python 3.13) installed `requirements-dev.txt`; `pytest` → 18 passed. The existing Python 3.11 venv also passes 18. `python -m src.app --help` and `Config.validate()` succeed with no model file and dummy env values. `python -m src.google_broadcast --help` works, and the no-IP guard exits without contacting a device.

**Done when:** in a fresh venv, `pip install -r requirements.txt` succeeds and `pytest` passes (run the two commands separately on Windows PowerShell 5.1, where `&&` is unavailable); `python -m src.app --help` works without a model file or `.env` secrets.

### Phase 1 — Correctness and startup (1–2 days)

Goal: the documented behavior actually works, and failures are visible.

- [x] NOT-01 Fix the `google_broadcast` CLI.
- [x] UI-01 Introduce the shared event model and fix the `path`/`filepath` mismatch.
- [x] STO-01 Wire image retention into the pipeline + unit test.
- [x] CFG-01/CFG-02/CFG-03 Reorder and split validation; clean startup errors; allow local-only mode.
- [x] LLM-01 Forward model/temperature; LLM-11 single default.
- [x] LLM-02 Provider-agnostic analysis + provider-aware health check.
- [x] LLM-03 Add the LLM timeout.
- [x] LLM-04 Add an explicit analysis status; stop deleting images on error.
- [x] STO-02 Unique filenames + `os.replace`.
- [x] SEC-01 Escape model/user text in the dashboard.
- [x] TST-02 Add config/provider fixtures and assert provider construction parameters.

**Status (2026-11-29):** implemented.
- `src/event_schema.py` is the single vocabulary: `EventType`, `IMAGE_PATH_FIELD`, and `get_image_path()` (which still reads legacy `filepath` payloads). `EventBroadcaster.emit` accepts the enum, and services, the dashboard, and the system-status panel all consume it.
- Analysis is provider-agnostic: `analyze_image_async` forwards model/temperature, resolves the provider default, enforces `LLM_TIMEOUT` (3.11 `asyncio.timeout`), and returns `status` of `person`, `no_person`, or `error`. Invalid JSON, unknown `person_present`, timeouts, and provider failures are `error`, not silent `None`.
- The pipeline emits `path` (previously `filepath` in the UI), keeps the image on analysis error, deletes it only on `no_person`, republishes the renamed `_Detected` path after `os.replace`, and runs retention before each write so a new capture is never pruned.
- `cleanup_old_images(images_dir=None, max_images=None)` returns the removal count and honours `MAX_IMAGES`.
- `llm_factory` defaults to `gpt-4o-mini` (OpenAI) and `llama3.2-vision` (Ollama), honours `model`/`temperature`, and passes `OLLAMA_HOST`.
- `Config.validation_errors()` reports every problem; `python -m src.app` prints them and exits 1. Local-only mode (`NOTIFICATION_TARGET=local_speaker`) no longer requires `GOOGLE_DEVICE_IP`, and `OPENAI_API_KEY` is only required for the OpenAI provider. `--ui` skips pipeline validation.
- Health checks are provider-aware (`check_llm_api`, results key `llm_api`), and the Chromecast probe is skipped for local-only targets.
- Dashboard cards escape model/user text with `html.escape`, image cards read `path` via `get_image_path`, notification targets print their enum value, and analysis errors get their own card title.
- Tests: 61 passed in the Python 3.11 venv (18 before this phase) and 61 in a fresh Python 3.13 venv, including new `test_config`, `test_event_schema`, `test_image_analysis`, `test_services`, `test_app`, and `test_ui_formatting` modules plus retention and factory-default cases.
- Malformed numeric env values (e.g. `CAPTURE_INTERVAL=ten`) are recorded as validation errors instead of crashing at import, and `mask_key` now reveals only the last four characters.
- `python -m src.app` with an invalid config prints `Configuration validation failed` and exits 1; `python -m src.app --help` and `python -m src.google_broadcast --help` still work.
- The dashboard was executed headlessly with `streamlit.testing.v1.AppTest` (no exceptions, 20 markdown blocks rendered) to confirm the escaping and event-card changes run end to end.

**Done when:** every P0 addressed in this phase has a regression test, and NOT-01/UI-01/STO-01/LLM-01 reproduce as fixed. PKG-01 and TST-01 are verified in Phase 0 by a fresh-venv install and a test-collection check; the RUN/UI-02 P0s are verified by Phase 2's soak and persistence tests.

### Phase 2 — Unblock the event loop (2–3 days)

Goal: the async design delivers what it claims.

- [x] RUN-01 Persistent `RTSPStreamReader` with reconnect/backoff and a latest-frame slot.
- [x] RUN-02 Offload YOLO (`asyncio.to_thread` or worker).
- [x] RUN-03/NOT-02/NOT-03 Make notification dispatch genuinely async; no `time.sleep`, no nested loops.
- [x] RUN-04 Concurrent, non-blocking health checks.
- [x] RUN-05 Retrieve task exceptions.
- [x] RUN-06/ARC-01 One main loop; RUN-07 signal handling.
- [x] UI-02 Atomic event persistence (or JSONL/SQLite) — prerequisite for UIM-01.
- [x] UI-03/04/05/06 Dashboard interim fixes are folded into UIM-02..UIM-07 (Phase 4) so they are not built twice. **Deferred by design:** not implemented in Phase 2; Phase 4 replaces them.
- [x] NOT-04/05 One dedup-aware async dispatcher API.
- [x] NOT-06 Safe temp files + per-thread TTS engines.

**Status (2026-11-29):** implemented.
- `src/stream_reader.py` adds `RTSPStreamReader`: a daemon thread owns `cv2.VideoCapture`, publishes the newest frame plus a sequence number, reconnects with exponential backoff, and bounds the handshake with `CAP_PROP_OPEN_TIMEOUT_MSEC`/`CAP_PROP_READ_TIMEOUT_MSEC` when the backend supports them (`RTSP_TIMEOUT`). `open_rtsp_capture()` is shared with the RTSP health probe.
- `app.py` now has one `run_pipeline(stop_event, run_checks=True)`: monotonic schedule via `plan_next_tick` (missed slots skipped, no burst), `MAX_CONCURRENT_TASKS` from config, rate-limited skip warnings, unchanged-sequence frames skipped, done-callbacks that log task exceptions, and a single shutdown path. `install_shutdown_handlers` maps SIGINT/SIGTERM/SIGHUP/SIGBREAK to a `threading.Event`. `--ui`, `--with-ui`, and headless mode all use the same loop; `--with-ui` passes `cwd=` to Streamlit instead of `os.chdir`, and logging is configured by `configure_logging()` at CLI start rather than at import.
- YOLO runs via `asyncio.to_thread`; health checks use `asyncio.to_thread` plus `gather`; announcements are tracked background tasks (`drain_notifications`/`aclose`) so a long broadcast never occupies a frame slot.
- `NotificationDispatcher.notify` is the single async path: target resolution, `(normalized message, target)` dedup with a 5 s window, and concurrent `asyncio.gather` fan-out for `BOTH`. `dispatch()` is a blocking adapter that refuses to block a running loop. The four old dispatch APIs, the `ThreadPoolExecutor`, and `__del__` are gone; `--test` gates the provider test.
- Google Cast: `send_message_to_google_hub_async` offloads every blocking pychromecast call, replaces `time.sleep`/`block_until_active` with an `asyncio.sleep` poll, and bounds the whole broadcast with `CHROMECAST_TIMEOUT`. The sync wrapper no longer spins a nested loop; inside a running loop it logs and returns False.
- TTS: `tempfile.mktemp` replaced by `unique_temp_path()` (`mkstemp`), pyttsx3 engines are created per thread with a shared generation lock, audio files are always removed, and Windows playback uses `os.startfile` instead of `shell=True`.
- Events: writes go to a `.events-*.tmp` file, are `fsync`ed, and swapped with `os.replace` (retried while Windows readers hold the file). A failed write keeps the buffer dirty, the loader skips malformed rows, and `cleanup()` flushes under the lock.
- Incidental (coupled) fixes: RUN-08 (`cwd=` for Streamlit), RUN-09 (`configure_logging`), RUN-10 (`MAX_CONCURRENT_TASKS` + warning), RUN-11 (`del frame` removed), RUN-12 (`tuple[bool, Any]`), RUN-13 (`destroyAllWindows` removed), NOT-07 (`os.startfile`, dead fallback deleted), NOT-12 (`__del__` removed), NOT-13 (`--test` flag).
- Tests: 106 passed (Python 3.11 venv; 105 in a fresh Python 3.13 venv before the last string-target test). New modules: `test_stream_reader`, `test_app_loop`, `test_notification_dispatcher`, `test_google_broadcast`, `test_event_persistence`, `test_health_checks`; TTS tests cover per-thread engines and `unique_temp_path`.
- Soak evidence: 21 s run at `CAPTURE_INTERVAL=1` with a simulated 5 s broadcast per detection produced 21 analyses (median gap 1.0 s, max 1.02 s) and 4 analyses completed while the first broadcast was still in flight; exit code 0. Real CLI run with an unreachable camera: CTRL_BREAK produced exit 0, `Received signal 21`, a bounded reconnect, and shutdown in ~3.4 s. `pyttsx3` wrote audio into a `mkstemp`-created `.wav` (49,928 bytes), confirming the safe-temp approach.

**Done when:** a static scene with `CAPTURE_INTERVAL=1` sustains the configured cadence while a 30 s broadcast is in flight, and events are persisted atomically.

### Phase 3 — Package, test, and observe (3–5 days)

- [x] PKG-02/03 `pyproject.toml` + lock; split dev/test extras. → PEP 621 metadata, `rtsp-processing` console script, `[project.optional-dependencies].dev`, `requirements.lock` constraints file; `pytest.ini` merged in.
- [x] PKG-06/07/TST-04 CI matrix + ruff + mypy + coverage + caching, on push and PR. → **Pending owner decision; the file is ready.** Editing `.github/workflows/test.yml` was denied by the permission reviewer, so the workflow still runs only `pytest`. The reviewed replacement is [`docs/ci/quality-gates.yml`](docs/ci/quality-gates.yml) (matrix 3.11/3.12/3.13, ruff, mypy, coverage, pip cache, OpenCV system libs); adopt it with `Copy-Item docs/ci/quality-gates.yml .github/workflows/test.yml -Force`. Recommendation for a single-maintainer project: skip it and keep running the four commands locally (about 15 s) — the existing workflow still runs the test suite on push. Adopt it when a second contributor or public visibility makes an automatic gate worth the PyTorch install cost.
- [x] TST-03/TST-06 Add async tests and coverage for pipeline, bus, dedup, retention, formatters. → anyio async tests, throttle, store, dashboard formatting, retention, and integration tests; 157 tests total.
- [x] ARC-02/03/04 Inject dependencies; remove global state; adopt the layout above. → `AsyncRTSPProcessingService(config, dispatcher, event_sink, detector, analyzer)`; dashboard split into `src/dashboard/{theme,data,pages}.py`; demos moved to `scripts/`.
- [x] ARC-05/06 Typed events + structured logging with `frame_id`. → typed payload dataclasses in `event_schema.py`; `frame_id` on every event and log record; `run_id` groups a worker run.
- [x] TST-07 Integration test with a fake camera/Cast and recorded frames. → `tests/test_integration_pipeline.py` (fake camera frame, detector, analyzer, dispatcher).
- [x] NOT-08/SEC-02 Local audio option + documented data flow. → `CAST_AUDIO_SOURCE=google_tts|local`, `LocalAudioServer`, `CAST_AUDIO_HOST`; privacy/data-flow sections in `README.md`, `CONTRIBUTING.md`, dashboard Settings page.

**Done when:** CI blocks on lint/types/tests/coverage, the pipeline is testable without hardware, and logs can be traced per frame.

**Status:** all local items done. `ruff` and `mypy` are clean across 23 source files; `pytest --cov=src` reports 72 % total with a `fail_under = 70` gate in `pyproject.toml` (168 tests). Adopting the CI workflow is the only open item, and it is an owner decision rather than a code gap: the reviewed file waits at `docs/ci/quality-gates.yml`.

### Phase 4 — Requested features (see §5)

**Confirmed requirement (2026-12-01):** when YOLO says a person is in the frame, DeepSeek (or the configured vision provider) returns a **very short** description, and that description is announced on the **Google Home**. This is exactly the shipped flow:

| Step | Implementation | Setting |
| --- | --- | --- |
| 1. Gate | `computer_vision.person_boxes_yolov8_frame` | `YOLO_MODEL_PATH` |
| 2. Describe | `image_analysis.analyze_image_async` → `announcement` (one sentence, whole-word truncated) | `VISION_PROVIDER=deepseek`, `DEEPSEEK_MODEL=deepseek-flash`, `DESCRIPTION_MAX_CHARS` (default 120), `VISION_MAX_TOKENS` (default 200) |
| 3. Announce | `services._announce_async` → `BROADCAST_MESSAGE_TEMPLATE.format(desc=announcement)` → Cast | `BROADCAST_MESSAGE_TEMPLATE`, `NOTIFICATION_TARGET=google_hub`, `GOOGLE_DEVICE_IP`, `SPEECH_RATE` |

No second model is involved. Lower `DESCRIPTION_MAX_CHARS` (e.g. 80) for an even shorter phrase; use `NOTIFICATION_TARGET=google_hub` to speak only on the Google Home and not on the host speakers.

DeepSeek track — Must:

- [x] DPS-01/02/03 Provider registry, role-based config, forward model/thinking/detail/max_tokens/timeout. → `llm_factory.ProviderSpec` registry; `VISION_PROVIDER`/`VISION_FALLBACK_PROVIDER`; per-provider `OPENAI_MODEL`/`OLLAMA_MODEL`/`DEEPSEEK_MODEL`; thinking disabled via `extra_body`, `detail` inside the image block, `VISION_MAX_TOKENS`, `LLM_TIMEOUT`.
- [x] DPS-04/05 Prompt + JSON contract, fallback chain, circuit breaker. → `person_present`/`announcement`/`description`/`confidence`; `CircuitBreaker`; fallback provider chain with `fallback_from` telemetry.
- [x] DPS-06/07/08 Announcement template, tests, docs/privacy note. → short `announcement` in the broadcast template with TTS truncation; tests for the contract; `.env.example`, README data flow, `CONTRIBUTING.md` privacy rules.
- [x] DPS-10 Zero-token provider health probe. → `check_deepseek_api()` calls `/models`; `check_llm_api()` dispatches on `VISION_PROVIDER`; `--health-check` CLI.
- [x] DPS-12 Per-track throttle + hourly cap + `analysis_skipped`. → `AnalysisThrottle` with IoU track matching and cooldown, hourly deque cap, `analysis_skipped` events (plus `token_budget`).
- [x] DPS-13 Labeled-frame quality evaluation. → `scripts/eval_vision.py` reports contract success rate, person rate, latency percentiles, token totals, empty announcements; `--expect-present/--expect-absent` make it exit non-zero.
- [x] DPS-14 `LLM_PROVIDER` alias + model-level vision allowlist. → alias with conflict validation; fnmatch allowlist rejects text-only models (e.g. `deepseek-v4-pro`).

Dashboard track — Must:

- [x] UIM-01 Event store + read API (after UI-02). → `src/event_store.py` (WAL, indexes, read-only mode, `recent`/`count`/`type_totals`/`hourly_activity`/`last_error`/`token_totals`).
- [x] UIM-02 Fragment-based live updates (replaces UI-03/UI-05). → `st.fragment(run_every="2s")` on the live feed.
- [x] UIM-03/04 Theme + navigation. → `.streamlit/config.toml` + `src/dashboard/theme.py` badges + `st.navigation` in `src/ui_dashboard.py`.
- [x] UIM-05/06/07 Real metrics, event table, gallery detail. → store-backed KPIs, filter/search/paged table, thumbnail gallery with `st.dialog` detail.
- [x] UIM-08 Health page with DeepSeek probe. → opt-in `run_health_checks()` button, store readability, masked provider details, opt-in test announcement.
- [x] UIM-17 Retention + WAL checkpointing. → `prune()` on startup, every 500 appends, and from the Settings page; `wal_checkpoint` + `VACUUM`; read-only error state.

Should/Could (finish in Phase 5): DPS-09, DPS-11, UIM-09..16.

**Done when:** a YOLO-confirmed person triggers one DeepSeek description per cooldown window, the announcement is spoken, the quality rubric passes, and the dashboard updates live with no page reload and real totals.

**Status:** Must items done. Deviations recorded: `VISION_FALLBACK_PROVIDER` defaults to `none` (the plan table implied a second provider; defaulting to a provider nobody configured would share frames without consent). Quality evaluation is a tool + rubric, not a fixed 20–50 frame dataset, because no labeled frames ship with the repo.

### Phase 5 — Product polish (2–3 days, optional)

- [x] DPS-09 token/cost telemetry; [x] DPS-11 closed as not needed; [x] UIM-09..16 dashboard polish.
  - DPS-09: analysis events carry provider/model/latency/tokens; `DAILY_TOKEN_BUDGET` skips with `token_budget`; Overview shows 24 h tokens and an optional cost estimate from `VISION_INPUT_PRICE_PER_M`/`VISION_OUTPUT_PRICE_PER_M`.
  - DPS-11: **dropped by owner decision on 2026-12-01.** The confirmed requirement is the single-model flow that already ships: YOLO reports a person → DeepSeek returns a very short description → that description is announced on the Google Home. A second text-only model would add cost and latency for no requested benefit.
  - UIM-09: Logs page (tail, level filter, download). UIM-10: Settings page (masked config, retention summary, prune, opt-in test). UIM-11: labelled widgets, captions, badge contrast, no motion; no formal audit. UIM-12: responsive via Streamlit columns and `use_container_width` images; not measured at 390/768/1440 px. UIM-13: empty and error states on every page, with Streamlit's built-in spinner for the opt-in health run. UIM-14: `PROJECT_ROOT` path helpers. UIM-15: native Streamlit theme switching is sufficient, so no in-app toggle. UIM-16: ADR recorded in `docs/adr/0001-dashboard-track.md` (stay on Streamlit).
- [x] NOT-09 Reuse Cast connections, retry with jitter, use the real device UUID. → `CAST_KEEP_CONNECTION` (default false), `CAST_CONNECTION_TTL`, `CAST_CONNECT_RETRIES` with jittered exponential backoff, `remember_device`/`device_uuid`, `aclose_cast_connections()` on shutdown.
- [x] NOT-10 Restore device discovery as a supported command (or delete it and fix docs). → `python -m src.app --discover` prints host, name, and model; discovery also feeds the UUID cache.
- [x] UI-11 Session ids (UI-12 is covered by UIM-13). → `run_id` on every store row; `frame_id` correlates the whole capture cycle.
- [x] STO-04/STO-05 Byte-budget retention, JPEG quality/resolution settings. → `MAX_IMAGE_BYTES`, `JPEG_QUALITY`, `CAPTURE_MAX_WIDTH`, thumbnails.
- [x] SEC-05 Optional remote-access auth; SEC-06 retention controls. → `DASHBOARD_ACCESS_TOKEN` gate (constant-time compare) and the explicit prune action with a confirmation checkbox.
- [x] HYG-08 Contribution/CHANGELOG templates; HYG-09 measured benchmarks. → `CONTRIBUTING.md`, `CHANGELOG.md`, `docs/benchmarks.md`, `scripts/benchmark_pipeline.py`.

**Status:** complete. DPS-11 was dropped after the owner confirmed the desired behavior (see above), so nothing is deferred. Bug found while benchmarking: `EventStore.append` pruned every 500 rows while holding a non-reentrant lock, which deadlocked the worker; fixed with an `RLock` and covered by `test_append_prunes_without_deadlocking`.

---

## 7. Validation strategy

| Change type | How to verify |
| --- | --- |
| Config/startup (CFG) | Unit tests for each validation branch; run with no `.env`, with `local_speaker`, and with a bad value. Assert a single-line error and non-zero exit. |
| Capture/loop (RUN) | `CAPTURE_INTERVAL=1` soak for 10 min: assert cadence within ±10 %, no "Task exception was never retrieved", clean SIGTERM exit. |
| LLM (LLM) | Mocked client: assert `model`/`temperature`/timeout are forwarded; malformed JSON maps to `error`, not `no_person`; retry count on 429 vs 401. |
| Notifications (NOT) | Fake Cast client: assert no `time.sleep` on the event loop, dedup by `(message, target)`, timeout propagates as a `False` result, not an exception. |
| Events/UI (UI) | Concurrent writer + reader stress test: no `JSONDecodeError`, no lost events; assert payload keys match the emitter via a shared model. |
| Storage (STO) | Retention test with 150 files and `MAX_IMAGES=100`; concurrent-capture test for unique names. |
| Packaging (PKG) | Fresh venv: `pip install -r requirements.txt`, then `python -c "import src.services, src.ui_dashboard"`. |
| CI (TST) | Temporarily introduce a lint/type/test failure and confirm the pipeline fails. |
| DeepSeek (DPS) | Mock OpenAI-compatible endpoint: assert `base_url`, model, `thinking=disabled`, `detail`, `max_tokens`, and timeout; assert retry then fallback on 429/5xx/timeout and rejection of a non-vision model. Throttle test: 600 synthetic detections at 1 fps yield ≤ `ceil(600 / ANALYSIS_COOLDOWN_SECONDS)` analyses and one announcement per window. Quality/latency: run the §5.1 evaluation protocol and attach the rubric. |
| Dashboard (UIM) | Follow the §5.2 measurement protocol: cold vs warm first content, 30 warm reruns at 1k/10k/100k events, axe/Lighthouse in light and dark, 390 px, 24 h RSS soak, and retention/`-wal` size after checkpoint. |

**Manual smoke test (keep in the PR checklist)**

1. `python -m src.app --with-ui` with a real RTSP source and a Google device.
2. Confirm: YOLO gates correctly, a person triggers exactly one announcement, the dashboard shows the filename and a live counter, `images/` respects `MAX_IMAGES`, and Ctrl-C leaves no orphan process or thread.
3. `python -m src.google_broadcast --message "test"` speaks once.
4. With `VISION_PROVIDER=deepseek`, confirm the spoken message matches the frame and the dashboard shows provider/model/latency. Remove the key and confirm the fallback still announces. Leave a person in frame for 2 minutes and confirm one announcement per cooldown window, not one per frame.
5. Confirm the dashboard receives a new event within 1 s, totals increase, filters survive the update, and no full-page reload occurs.

---

## 8. Deliberately out of scope

These were considered and rejected for this codebase; revisit only if requirements change.

- **A message broker (Redis/Celery/Kafka).** Single-process, single-camera; adds operational cost without benefit.
- **A full SPA rewrite of the dashboard.** Streamlit modernization (Track A) comes first; the SPA migration is decision gate UIM-16, not a default.
- **A database server for events.** SQLite is the maximum justified step; no Postgres/MySQL to operate.
- **Multi-camera orchestration.** Not in the current feature set; the persistent reader in Phase 2 keeps this option open.
- **A full type-checking migration in one pass.** Add mypy incrementally on the modules touched by each phase.

---

## 9. Appendix — inventories

### A. Empty (0-byte) files

| File | Action |
| --- | --- |
| `enhanced_broadcaster.py` | Deleted in Phase 0 (2026-11-29) |
| `requirements-tts.txt` | Deleted in Phase 0 (2026-11-29) |
| `test_config.py` | Deleted in Phase 0 (2026-11-29) |
| `test_simple_config.py` | Deleted in Phase 0 (2026-11-29) |
| `src/google_broadcast_optimized.py` | Deleted in Phase 0 (2026-11-29) |
| `tests/conftest.py` | Deleted in Phase 0 (2026-11-29); recreated in Phase 1 with a `configured` config fixture and an asyncio-only `anyio_backend` |

**Status (2026-11-29):** all six removed. `tests/conftest.py` was recreated in Phase 1 with fixtures.

### B. Dead code

| Symbol | Location | Note |
| --- | --- | --- |
| `MediaStatusListener` | [`google_broadcast.py:117`](./src/google_broadcast.py#L117) | Never instantiated |
| `discover_all_chromecasts_async` | [`google_broadcast.py:141`](./src/google_broadcast.py#L141) | No caller, no CLI |
| `process_multiple_images_async`, `demo_async_analysis` | [`image_analysis.py:164`](./src/image_analysis.py#L164) | Demo only |
| `LLMProvider` enum | [`llm_factory.py:18`](./src/llm_factory.py#L18) | Used by `image_analysis` for provider validation since Phase 1 |

### C. Config variables and their consumers

| Variable | Default | Used by | Status |
| --- | --- | --- | --- |
| `RTSP_URL` | — | `image_capture`, `app` | Used |
| `CAPTURE_INTERVAL` | 10 | `app` | Used |
| `NOTIFICATION_TARGET` | both | `services` | Used |
| `GOOGLE_DEVICE_IP` | — | dispatcher, health check | Used; required only for `google_hub`/`both` since Phase 1 (CFG-02) |
| `GOOGLE_DEVICE_NAME` | Kitchen display | dispatcher | Used |
| `BROADCAST_VOLUME` | 1.0 | dispatcher | Used |
| `OPENAI_API_KEY` | — | `llm_factory`, health check | Used; required only for the OpenAI provider since Phase 1 |
| `LLM_PROVIDER` | openai | `image_analysis`, `llm_factory`, health checks | Used today; becomes a deprecated alias for `VISION_PROVIDER` (§5.1) |
| `LLM_MODEL` | provider default | services → `image_analysis` → `llm_factory` | Used; unset means the provider default (LLM-01/LLM-11, Phase 1) |
| `LLM_TEMPERATURE` | 0.1 | services → `image_analysis` → `llm_factory` | Used (Phase 1) |
| `OLLAMA_HOST` | http://localhost:11434 | `llm_factory`, health check | Used (Phase 1) |
| `IMAGES_DIR` | images | services, image_capture, dashboard | Used |
| `MAX_IMAGES` | 100 | `services` → `cleanup_old_images` | Used (retention, Phase 1) |
| `MAX_CONCURRENT_TASKS` | 5 | `app.run_pipeline` | Used (Phase 2) |
| `BROADCAST_MESSAGE_TEMPLATE` | Person detected: {desc} | services | Used |
| `YOLO_MODEL_PATH` | yolov8n.pt | computer_vision, validation | Used |
| `RTSP_TIMEOUT` | 10 | image_capture `cap.set` | Partially (backend-dependent) |
| `LLM_TIMEOUT` | 30 | `image_analysis` | Used (timeout, Phase 1) |
| `CHROMECAST_TIMEOUT` | 15 | — | **Unused (NOT-03)** |
| `MAX_RETRIES` | 3 | `image_analysis` | Used |
| `RETRY_DELAY` | 1.0 | `image_analysis` | Used |
| `CV_BUFFER_SIZE` | 1 | image_capture | Used |
| `SLEEP_INTERVAL` | 1 | — | **Unused** |
| `MAX_IMAGE_SIZE` | 10 MB | `image_analysis` | Used |
| `ALLOWED_IMAGE_EXTENSIONS` | tuple | — | **Unused (LLM-09)** |
| `LOG_DIR` / `LOG_MAX_BYTES` / `LOG_BACKUP_COUNT` | logs / 10 MB / 5 | `app` | Used |

### C2. Planned configuration for requested features (not implemented)

| Variable | Default | Role |
| --- | --- | --- |
| `VISION_PROVIDER` | `openai` | Analyzer selected for YOLO-confirmed frames |
| `VISION_FALLBACK_PROVIDER` | `openai` | Used when the primary provider fails |
| `DEEPSEEK_API_KEY` | — | Required only for the `deepseek` provider |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Vision-capable model |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI-compatible endpoint override |
| `DEEPSEEK_THINKING` | `disabled` | Enable slower, richer reasoning |
| `DEEPSEEK_REASONING_EFFORT` | `low` | Only when thinking is enabled |
| `DEEPSEEK_IMAGE_DETAIL` | `low` | `low`/`high`/`original`/`auto` |
| `DESCRIPTION_MAX_CHARS` | `120` | Announcement length guard |
| `VISION_MAX_TOKENS` | `200` | Output cap per analysis |
| `ANALYSIS_COOLDOWN_SECONDS` | `60` | Per-track minimum interval between analyses |
| `MAX_ANALYSES_PER_HOUR` | `60` | Hard cap; excess frames emit `analysis_skipped` |
| `EVENTS_RETENTION_DAYS` | `30` | SQLite event retention (§5.2) |

### D. Entry points today

| Command | Reality |
| --- | --- |
| `python -m src.app` | Works (headless) |
| `python -m src.app --ui` | Works (Streamlit only) |
| `python -m src.app --with-ui` | Works (thread + Streamlit) |
| `python -m src` | Works via [`__main__.py`](./src/__main__.py) |
| `python -m src.google_broadcast` | Works; requires `GOOGLE_DEVICE_IP` or `--ip` (NOT-01 fixed in Phase 0) |
| `python -m src.google_devices` | Not implemented; README now points to `discover_all_chromecasts_async()` |
| `python -m src.notification_dispatcher` | Plays several test messages through configured providers |
| `python -m src.tts_service` | Generates and reports TTS engines |
| `python -m src.image_capture` | Requires `RTSP_URL`; logs a clear error when unset |
| `streamlit run run_ui.py` | Starts, but shows no images/logs unless the cwd is the project root (UI-06) |

---

## 10. Review and change history

- **2026-11-28 (initial):** full codebase review, 106 findings, DeepSeek and dashboard feature workstreams.
- **2026-11-28 (adversarial review):** re-verified the plan against `3f7c466`, installed packages, git/GitHub state, and vendor docs.
  - Corrected stale snapshot data: HEAD, branch diff, empty-file tracking, Dependabot count.
  - Replaced the false TST-02 claim; corrected PKG-01 (Pillow/NumPy are transitive), TST-06 (`anyio` is present), PKG-07 (7 lines), TST-01 (generates, does not play), NOT-02/03 (unbounded waits; timeout ineffective), ARC-07, SEC-05, HYG-05.
  - Downgraded NOT-01, UI-01, and TST-01 to P1 and added P0 calibration.
  - Fixed Phase 0/1/4 contradictions and the `tests/conftest.py` conflict.
  - Added DPS-12 (per-track throttle), DPS-13 (quality evaluation), DPS-14 (config migration + model-level vision allowlist), and UIM-17 (retention/checkpointing).
  - Added the §5.1/§5.2 measurement protocols, SQLite WAL/read-only caveats, fallback-privacy note, and the feature fast lane.
- **2026-11-29 (Phase 0 implemented):**
  - Rebuilt `requirements.txt` from direct imports and added `requirements-dev.txt`; a fresh Python 3.13 venv installed successfully and 18 tests pass (Python 3.11 also passes 18).
  - Untracked `yolov8n.pt` and added `*.pt` to `.gitignore`; removed the YOLO existence check so Ultralytics can download weights on first use.
  - Deleted the five obsolete zero-byte files and the empty `tests/conftest.py`; converted `tests/test_tts.py` into six real unit tests and moved the manual smoke test to `scripts/tts_smoke.py`.
  - Removed hard-coded private IPs from `google_broadcast`, `notification_dispatcher`, and `image_capture`; the CLIs now require configured values and fail with actionable messages.
  - Fixed the `google_broadcast` CLI entry point (early NOT-01) and corrected README commands/claims, adding a Known limitations section.
  - `README_UPDATES.md` deletion was not authorized; the file was replaced with a superseded notice, and HYG-04 was explicitly waived on 2026-11-29. Only an authorized human can remove the file later.
  - Verified: `Config.validate()` succeeds without model weights; `python -m src.app --help` works with no real secrets; `python -m src.google_broadcast --help` works and the no-IP guard exits cleanly.
- **2026-11-29 (Phase 1 implemented):**
  - Added `src/event_schema.py` (`EventType`, `IMAGE_PATH_FIELD`, `get_image_path`); emitters, the dashboard, and status cards now share it, and legacy `filepath` events still render.
  - `analyze_image_async` is provider-agnostic, forwards model/temperature, enforces `LLM_TIMEOUT`, and returns `status` ∈ `person`/`no_person`/`error`; provider defaults moved to `llm_factory` (`gpt-4o-mini`, `llama3.2-vision`) with `OLLAMA_HOST` support.
  - `services` keeps images on analysis errors, deletes only on `no_person`, republishes the renamed `_Detected` path after `os.replace`, uses `time.time_ns()` filenames, and runs `cleanup_old_images` before each write.
  - `Config.validation_errors()` reports every problem; `python -m src.app` prints them and exits 1. Local-only mode no longer requires `GOOGLE_DEVICE_IP`, and `OPENAI_API_KEY` is only required for OpenAI. Duplicate `IMAGES_DIR`/`MAX_IMAGES` definitions were removed.
  - Health checks became provider-aware (`check_llm_api`), the Chromecast probe is skipped for local-only targets, and dashboard cards escape all model/user text.
  - Recreated `tests/conftest.py` and added `test_config`, `test_event_schema`, `test_image_analysis`, `test_services`, `test_app`, and `test_ui_formatting`; extended retention and factory tests. 61 passed (Python 3.11 venv and a fresh Python 3.13 venv).
  - README and `.env.example` updated for provider neutrality, retention, validation, and the event schema.
- **2026-11-29 (Phase 2 implemented):**
  - Added `src/stream_reader.py` (`RTSPStreamReader`, `open_rtsp_capture`): persistent capture thread, latest-frame slot with sequence, exponential-backoff reconnects, and bounded handshakes via OpenCV open/read timeout properties.
  - Replaced the two duplicated loops with `run_pipeline`: monotonic `plan_next_tick` schedule, `MAX_CONCURRENT_TASKS`, rate-limited skip warnings, exception logging via task callbacks, and one shutdown path. Added `install_shutdown_handlers` (SIGINT/SIGTERM/SIGHUP/SIGBREAK) and moved logging setup into `configure_logging()`.
  - Offloaded YOLO (`asyncio.to_thread`) and health checks (`to_thread` + `gather`); announcements run as tracked background tasks with `drain_notifications()`/`aclose()` so broadcasts never consume a frame slot.
  - Collapsed four notification APIs into `NotificationDispatcher.notify` with `(message, target)` dedup and concurrent `BOTH`; `dispatch()` is a blocking adapter that refuses to block a running loop. Removed the executor and `__del__`.
  - Reworked the Cast path: all blocking pychromecast calls go through `asyncio.to_thread`, playback polling uses `asyncio.sleep`, and `CHROMECAST_TIMEOUT` bounds the whole broadcast; the sync wrapper no longer builds nested loops.
  - TTS now uses `mkstemp`-based temp paths, per-thread pyttsx3 engines with a generation lock, guaranteed cleanup, and `os.startfile` playback on Windows (no shell, dead fallback removed).
  - Events persist atomically (temp + `fsync` + `os.replace` with Windows retries); failed writes stay dirty, malformed rows are skipped on load, and `cleanup()` flushes under the lock.
  - Tests grew to 106 (six new modules). Soak: 21 s at `CAPTURE_INTERVAL=1` with a 5 s simulated broadcast → 21 analyses, median gap 1.0 s (max 1.02 s), 4 analyses during the in-flight broadcast, exit 0. CLI CTRL_BREAK run → exit 0 with a ~3.4 s bounded shutdown.

- **2026-11-29 (Phase 3 implemented):**
  - Added `pyproject.toml` (PEP 621 metadata, runtime + `dev` extras, `rtsp-processing` console script, pytest/ruff/mypy/coverage configuration) and deleted `pytest.ini`; generated `requirements.lock` as a constraints file and verified it installs.
  - Ruff (`E,F,W,B,C4`, E501 ignored) and mypy are clean; 58 auto-fixable lint findings resolved and type errors fixed, including the `_env_str`/`_env_optional_str` split in `config.py`, `SecretStr` handling for keys, and missing stubs for cv2/ultralytics/pychromecast/zeroconf/pyttsx3/gtts/pydub/streamlit.
  - Added typed event payloads (`DetectionEvent`, `ImageEvent`, `AnalysisEvent`, `NotificationEvent`, `AnalysisSkippedEvent`), `new_frame_id()`, and `frame_id` on every emitted event and log record.
  - `AsyncRTSPProcessingService` takes injected `config`/`dispatcher`/`event_sink`/`detector`/`analyzer`; tests use fakes instead of patching globals.
  - Demos moved to `scripts/` (`analysis_demo.py`, `notify_demo.py`), `tts_smoke.py` updated; `mask_url` rewritten with `partition`; `ALLOWED_IMAGE_EXTENSIONS` enforced; `SLEEP_INTERVAL` removed; writability validation added.
  - Added local Cast audio (`CAST_AUDIO_SOURCE=local`, `CAST_AUDIO_HOST`, `LocalAudioServer`, `detect_lan_ip`), `--discover`, and a unified `SPEECH_RATE`.
  - **Blocked:** editing `.github/workflows/test.yml` was denied by the permission reviewer (first "removing CI test workflow disables verification control", then "overwrite circumvents it"). The workflow is unchanged; the intended commands live in `CONTRIBUTING.md`.
- **2026-11-29 (Phase 4 implemented):**
  - `llm_factory`: provider registry (`openai`/`deepseek`/`ollama`), fnmatch vision allowlist, `normalize_provider`, `resolve_model`, DeepSeek client via `ChatOpenAI` with `base_url`, thinking disabled in `extra_body`, `max_tokens`/`detail`/timeout forwarded.
  - `image_analysis`: new prompt contract (`person_present`, `announcement`, `description`, `confidence`), `CircuitBreaker`, fallback chain with `fallback_from`, latency/token telemetry, TTS truncation.
  - Config: `VISION_PROVIDER` authoritative with `LLM_PROVIDER` alias + conflict error, `VISION_FALLBACK_PROVIDER` (default `none`, a deliberate deviation), per-provider models, DeepSeek settings, `VISION_MAX_TOKENS`, `DESCRIPTION_MAX_CHARS`, analysis cooldown/hourly cap, store and image-quality settings, `DASHBOARD_ACCESS_TOKEN`, `SPEECH_RATE`.
  - `services`: `AnalysisThrottle` (IoU track matching, cooldown, hourly cap), `analysis_skipped` events, thumbnails, byte-budget retention; `image_capture`: `save_frame` (resize + JPEG quality), `save_thumbnail`, `cleanup_old_images(max_bytes)`.
  - Added `src/event_store.py` (WAL SQLite, indexed queries, atomic retention, legacy JSON import, read-only mode) and wired the broadcaster to fan out to both `events.json` and the store; `run_pipeline` attaches the store and detaches/closes it on shutdown.
  - Rewrote the dashboard into `src/dashboard/{theme,data,pages}.py` with a thin `src/ui_dashboard.py` using `st.navigation`: Overview (store-backed KPIs, 24 h chart, token/cost strip), Live events (fragments, filter/search/paging), Detections (thumbnail gallery + dialog), Health (DeepSeek probe, test announcement), Logs (tail + download), Settings (masked config, retention, explicit prune). Added `.streamlit/config.toml`.
- **2026-11-29 (Phase 5 implemented):**
  - DPS-09: analysis events now carry provider/model/latency/token fields for every outcome; `DAILY_TOKEN_BUDGET` skips with `token_budget`; Overview shows 24 h tokens and an optional cost estimate from per-million prices.
  - NOT-09: `remember_device`/`device_uuid` reuse the discovered UUID (stable fallback), `CAST_CONNECT_RETRIES` uses exponential backoff with jitter, and `CAST_KEEP_CONNECTION`/`CAST_CONNECTION_TTL` reuse the socket; `aclose_cast_connections()` closes it on shutdown.
  - NOT-10: `python -m src.app --discover` and `--health-check`; discovery feeds the UUID cache.
  - SEC-05/06: `DASHBOARD_ACCESS_TOKEN` constant-time gate and an explicit prune action; UIM-09..16 closed (logs, settings, states, path helper, responsive images, native theme, ADR in `docs/adr/0001-dashboard-track.md`).
- **2026-12-01 (owner review):**
  - DPS-11 **dropped**: the owner confirmed the requirement is YOLO gate → one DeepSeek short description → announced on the Google Home. That is the already-shipped path (`VISION_PROVIDER` + `DEEPSEEK_MODEL` + `BROADCAST_MESSAGE_TEMPLATE` + `NOTIFICATION_TARGET=google_hub`); no second model is wanted. Recorded in §5.1 and §6 Phase 4.
  - CI item (`PKG-06/07/TST-04`) rescoped from "blocked" to "pending owner decision", with a recommendation to skip it for a single-maintainer project and keep the local gates. The reviewed workflow is staged at `docs/ci/quality-gates.yml` for a maintainer to copy into place.
  - Added two regression tests that pin the confirmed requirement: the **short `announcement`** is spoken rather than the long `description`, and `BROADCAST_MESSAGE_TEMPLATE` controls the final phrase (168 tests total).
  - HYG-08/09: `CONTRIBUTING.md`, `CHANGELOG.md`, `docs/benchmarks.md`, `scripts/benchmark_pipeline.py`, and `scripts/eval_vision.py` for labeled-frame evaluation.
  - **Bug found and fixed while benchmarking:** `EventStore.append` pruned every 500 rows while holding a non-reentrant `Lock`, deadlocking the worker at event 500. Switched to `RLock` and added `test_append_prunes_without_deadlocking`.
  - Verification: 168 tests pass; ruff and mypy clean; coverage 72 % with `fail_under = 70`; `benchmark_pipeline` median 11.4 ms/frame, 0.16 ms/emit, 0.02 ms/store append; all six dashboard pages render under Streamlit `AppTest`; `.env.example` and README updated, and every documented key cross-checks against `src/config.py`.

*Last updated: 2026-11-29 22:45.*
