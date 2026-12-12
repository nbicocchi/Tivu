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
LlmDriver      --> OpenAICompatibleDriver / OpenAIDriver
OpenAIDriver   --> ChatGPTSession / Responses HTTP
SourceReader   --> HTTP / source cache
CaptureDriver  --> FFmpeg / recording paths
LibraryDriver  --> video files / PlaybackDriver
StorageDriver  --> disk usage / retention

browser app -------> RecorderService --> RecorderAPI --> HTTP
      |
      +--> view ---> service filters
```

- `tivu` and `python -m tivu` enter through `cli.py`; `runtime.py` composes
  dependencies and owns signals, threads, and startup.
- `recorder.py` is the application facade; it owns input validation.
- `guide.py` serializes guide refreshes and AI scheduling.
- `scheduler.py` owns capture state, retries, and shutdown draining.
- `storage.py` owns SQL and transactions. `planning.py` reconciles AI
  candidates through domain queries within the same transaction.
- Driver modules encapsulate network, process, and filesystem operations.
- `llm.py` owns structured tasks and ordered fallback; `openai_compatible_driver.py`
  handles Chat Completions. `openai_driver.py` owns ChatGPT Responses transport;
  `chatgpt.py` owns login and session renewal.
  Each endpoint selects `driver = "openai"` or `"openai-compatible"`; repeated drivers
  retain their configured endpoint order.
  Endpoint input budgets split guide selection into batches and ranking rounds.
  A temporary failure restarts the task, never mixes partial endpoint results.
- `web/app.js` owns interactions and requests; `web/view.js` renders
  controller snapshots. Filtering belongs to `web/service.js`.

Configuration uses `[llm]` and ordered `[[llm.endpoints]]` tables only.
Missing or empty endpoints disable AI. Unknown sections and settings are
rejected. Imports name the implementation module, without compatibility
re-exports. Logs use the `tivu` module hierarchy.

## Concurrency

Guide refreshes, query saves, queue clears, and resets share one source
lock. Reset then takes the capture lock, matching the existing lock order.
Capture startup and file deletion share that capture lock. Cancellation
retains protection until FFmpeg exits. AI reconciliation uses one SQLite
transaction; a failed batch rolls back completely.

## Checks

Install Python 3.11+, Node.js, FFmpeg and tzdata, then:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
PYTHONPATH=src python -m unittest discover -s tests
node --test tests/*.mjs
ruff check .
```

The suite builds and installs the wheel and checks an FFmpeg capture.
Structural tests guard function names, boolean defaults and service/transport
boundaries.

Parser, refresh-loop and retention tests live in `test_sources.py`,
`test_guide.py` and `test_storage_driver.py`. OpenAI transport tests live in
`test_openai_driver.py`. HTTP routing uses table-driven contracts; the
recorder suite keeps a real HTTP/SQLite round trip. Assertions target behavior
and contracts, not exact HTML, CSS or prompt wording.
