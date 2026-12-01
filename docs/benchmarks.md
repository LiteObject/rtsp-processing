# Benchmarks

Measured local overhead for the code paths this project controls. Camera
capture and vision-provider latency are excluded because they depend on your
hardware and network, and they dominate real end-to-end time.

## How to reproduce

```powershell
python -m scripts.benchmark_pipeline --frames 30 --events 1000
```

The script patches in a fake camera frame, detector, analyzer, and notification
dispatcher, and writes every artifact to a temporary directory, so it never
touches your captures, `events.db`, or a real device.

## Results

Environment: Windows, Python 3.11.9, 32 logical CPUs, local SSD.

| Path | Iterations | Median ms | p95 ms | Max ms |
|------|-----------:|----------:|-------:|-------:|
| `process_frame_async` (fake detector + analyzer) | 30 | 11.44 | 13.70 | 14.09 |
| `EventBroadcaster.emit` (memory + SQLite) | 1000 | 0.16 | 0.25 | 3.02 |
| `EventStore.append` (WAL, commit per row) | 1000 | 0.02 | 0.06 | 2.22 |

Reading the table:

- ~11 ms of per-frame overhead leaves the event loop free for the capture
  interval, which defaults to 10 s.
- The broadcaster and store add well under a millisecond per event, so the
  SQLite dashboard store is not a throughput concern at the default cadence
  (one capture per 10 s, at most `MAX_ANALYSES_PER_HOUR` = 60 analyses/hour).

## Pipeline soak test (Phase 2)

Run with a fake camera at a 1 s interval while a 5 s broadcast was in flight:

| Metric | Result |
|--------|--------|
| Analyses completed | 21 in 21 s |
| Median gap between analyses | 1.0 s (cadence preserved) |
| Analyses during a 5 s in-flight broadcast | 4 |
| Shutdown (Ctrl+Break) | exit code 0 in ~3.4 s |

The cadence and the broadcast-overlap numbers are the point: a slow Cast device
does not stall capture, and the loop keeps its schedule instead of drifting.

## Dashboard render check

All six pages (Overview, Live events, Detections, Health, Logs, Settings) were
rendered with `streamlit.testing.v1.AppTest` on Streamlit 1.46 against a store
with ~40 events and ~17 captures: no exceptions, metrics and tables populated.

## Test suite

`pytest -q` runs 166 tests (unit, async, Streamlit AppTest, and integration) in
about 13 s on the same machine. Coverage is 72 % with a `fail_under = 70` gate
configured in [pyproject.toml](../pyproject.toml); run
`pytest --cov=src --cov-report=term-missing` to see the breakdown.

## Caveats

- Numbers are machine-specific. Rerun on the host you deploy on.
- The benchmark deliberately excludes YOLO inference and provider calls. A
  DeepSeek vision call is typically hundreds of milliseconds to a few seconds;
  see the latency fields on `analysis` events or run
  `python -m scripts.eval_vision` on labeled frames.
- SQLite commits per row for durability. If you batch thousands of events per
  second, revisit this path before blaming the store.
