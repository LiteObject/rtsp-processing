# ADR 0002: Monitor multiple RTSP cameras from one worker

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** maintainers
- **Related:** [README: Multiple Cameras](../../README.md#multiple-cameras), [CHANGELOG](../../CHANGELOG.md)

## Context

Through 0.2.0 the system assumed exactly one stream end to end: a single
`RTSP_URL`, one `RTSPStreamReader`, one `AsyncRTSPProcessingService`, a
module-level broadcaster, and an event store with no notion of which camera
produced a row. The dashboard, health checks, and settings page all read that
single URL.

Operators want several cameras (for example front door and back yard) watched by
the same deployment. The expensive pieces are already reusable:
`RTSPStreamReader` takes a URL and owns its thread and backoff, and
`process_frame_async()` is stateless per frame. The single-stream assumption is
concentrated in configuration, the capture loop, and the event schema.

Two directions were available:

- run one worker process per camera, or
- run one worker process that serves every camera.

A per-process deployment needs no code changes but fragments the operator
experience: a separate `events.db`, images folder, log, token budget, throttles,
and duplicate filter per process, plus one dashboard per process. It also loses
cross-camera duplicate suppression, so the same person at two cameras can be
announced twice.

## Decision

Serve multiple cameras from **one worker process**.

1. **Configuration.** `CAMERAS` is a JSON list of `{"name", "url"}` objects.
   `RTSP_URL` remains the single-camera fallback with the name `default`.
   Names are folder-safe (`[A-Za-z0-9][A-Za-z0-9._-]*`), unique
   case-insensitively, and are used as the event identifier, the capture
   sub-folder, and the `{camera}` announcement token.
2. **Pipeline.** One `RTSPStreamReader` and one
   `AsyncRTSPProcessingService` per camera, each with its own monotonic
   deadline. A single event loop wakes for the earliest deadline and dispatches
   every camera that is due.
3. **Events.** `camera` lives on the event envelope, not inside per-type
   payloads, so one field covers all five event types. The SQLite store gains a
   `camera` column and `(camera, ts)` index; existing databases are migrated in
   place with `ALTER TABLE ... ADD COLUMN`. Legacy rows read as `unknown`/`—`.
4. **Per-camera state.** Capture schedule, `AnalysisThrottle` (cooldown and
   hourly cap), and image folder/retention are per camera. A person at one
   camera must not suppress analysis at another.
5. **Process-wide state.** `DAILY_TOKEN_BUDGET` (shared `TokenBudget`),
   `MAX_CONCURRENT_TASKS`, and the `NotificationDispatcher` are shared. The
   budget is a spend cap, not a rate limit; the concurrency bound protects CPU
   and provider limits; one dispatcher preserves the 5 s duplicate filter across
   cameras and reuses one Cast connection.
6. **Dashboard.** One store, one dashboard: camera filter on Live events and
   Detections, camera series in the 24 h chart, masked camera list in Settings,
   and per-camera `rtsp_stream:<name>` health checks.

The default announcement template gains the camera name only when more than one
camera is configured and the template is still the built-in default; an explicit
`BROADCAST_MESSAGE_TEMPLATE` is never rewritten.

## Consequences

- Throughput is bounded by CPU: one YOLO pass runs per camera per tick. A
  handful of cameras per host is realistic; more requires frame sampling or a
  separate detector worker.
- `MAX_ANALYSES_PER_HOUR` is per camera, so N cameras raise the process-wide
  hourly ceiling to N × the configured value. `DAILY_TOKEN_BUDGET` remains the
  global guardrail against that.
- A single slow camera can consume shared frame slots; the global
  `MAX_CONCURRENT_TASKS` trades fairness for a hard resource bound.
- The store migration is additive and one-way; downgrading keeps the column and
  older code ignores it.
- `events_for_image()` also filters by camera (derived from the capture folder)
  so identical filenames in different camera folders cannot cross-link detail
  views.

## Alternatives considered

- **One process per camera.** Rejected: fragmented dashboard, budgets, logs, and
  images, and the duplicate filter cannot suppress the same person across
  cameras. It remains a viable zero-code workaround for a quick deployment.
- **One reader per camera but a single shared service.** Rejected: the service
  owns the per-camera throttle and image folder, so it would need the same
  per-camera parameterization anyway, with less clarity about state ownership.
- **Camera name only inside payloads.** Rejected: readers would need per-type
  knowledge to filter, and the store could not index it.
- **Sampling fewer frames per camera instead of adding cameras.** Rejected:
  reduces detection latency; it is a capacity lever, not a configuration model.
