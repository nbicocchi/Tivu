# Development

## Layers

```text
CLI/runtime: compose services and manage workers
    |
HTTP/dashboard or desktop
    |
Recorder: application facade
    |
Guide / Scheduler / Encoding / Recommender
    |
Repositories and drivers
    |
SQLite / files / network / FFmpeg
```

The browser uses `app.js -> service.js -> api.js -> HTTP`.
`view.js` renders snapshots and uses service queries; it performs no I/O.
Domain values and pure policies are shared dependencies.
`Store` applies the AI policy inside its transaction through domain queries.

Drivers own external processes and paths. Capture and encoding drivers poll
`MediaProbe`; metadata inspection never waits for FFprobe in the scheduler.
Probes use temporary files, avoiding pipe backpressure, and are killed after
their deadline or on cancellation.

The source lock serializes guide updates and AI queue changes.
The file lock serializes capture transitions, encoding, deletion and retention.
When both are needed, acquire the source lock first.

## Persistence

- SQLite stores the guide, preferences, recurring rules and pending work.
- Recording history is pruned; library files are discovered from disk.
- Recurring airing identities survive history pruning until their windows expire.
- Completed encoding jobs leave no history.
- Reset guide clears guide data and schedules, not video files or encoding jobs.
- No legacy configuration aliases or schema migrations are provided.

## Requirements

Python 3.11+, Node.js for browser tests, FFmpeg/FFprobe 5.1+.
The dashboard targets current browsers, including CSS `light-dark()` support.
Encoding is opt-in; NVENC requires a compatible NVIDIA GPU and drivers.

## Checks

Install development dependencies in a virtual environment:

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python scripts/check.py
```

The runner pins imports to `src`, runs Python and JavaScript tests, then Ruff.
Packaging tests also build and inspect the installed wheel and source archive.
Hardware encoding and real provider authentication require separate live checks.
