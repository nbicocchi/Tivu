# Structure

```text
cli / __main__
      |
   runtime -------- desktop / HTTP transport
      |                    |
      +----- Recorder <----+
                |
       +--------+---------+
       |                  |
  GuideService        Scheduler
       |                  |
 recommendations      capture lifecycle
 genres                retention
       |                  |
       +------ Store -----+
                |
       SQLite / AI planning policy

ChatGPTSession --> OAuthDriver / CredentialStore
SourceReader   --> HTTP / source cache
CaptureDriver  --> FFmpeg / recording paths
LibraryDriver  --> video files / PlaybackDriver
StorageDriver  --> disk usage / retention

browser app -------> RecorderService --> RecorderAPI --> HTTP
      |
      +--> view ---> service filters
```

- `runtime.py` owns signals, threads, and startup.
- `recorder.py` is the application facade; it owns input validation.
- `guide.py` serializes guide refreshes and AI scheduling.
- `scheduler.py` owns capture state, retries, and shutdown draining.
- `storage.py` owns SQL and transactions. `planning.py` reconciles AI
  candidates through domain queries within the same transaction.
- Driver modules encapsulate network, process, and filesystem operations.
- `web/app.js` owns interactions and requests; `web/view.js` renders
  controller snapshots. Filtering belongs to `web/service.js`.

## Concurrency

Guide refreshes, query saves, queue clears, and resets share one source
lock. Reset then takes the capture lock, matching the existing lock order.
Capture startup and file deletion share that capture lock. Cancellation
retains protection until FFmpeg exits. AI reconciliation uses one SQLite
transaction; a failed batch rolls back completely.

## Checks

```sh
PYTHONPATH=src python -m unittest discover -s tests
node --test tests/*.mjs
ruff check .
```
