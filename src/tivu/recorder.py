"""Persistent TV recording daemon and local web dashboard."""

import argparse
import logging
import math
import shutil
import signal
import threading
import time
from enum import Enum
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

from .chatgpt import ChatGPTSession
from .configuration import CONFIG_TEXT_KEY, load_config
from .domain import (
    HTTP_SCHEMES,
    MAX_NAME_LENGTH,
    SECONDS_PER_MINUTE,
    ChannelState,
    RecordingGroup,
    RecordingMode,
    Source,
    Status,
)
from .drivers import (
    CaptureDriver,
    InstanceLock,
    LibraryDriver,
    PlaybackDriver,
    SourceReader,
    StorageDriver,
)
from .genres import GenreNormalizer
from .llm import LlmDriver
from .recommendations import Recommender
from .sources import parse_channels, parse_epg
from .storage import Store
from .webserver import make_server

_LOG = logging.getLogger("tv-recorder")
_SOURCE_POLL_SECONDS = 1
_SCHEDULER_POLL_SECONDS = 0.5
_SHUTDOWN_POLL_SECONDS = 0.1
_RETRY_DELAY_SECONDS = 5
_FINISH_TOLERANCE_SECONDS = 2
_CLEAN_EXIT = 0
_STOPPED_ERROR = "Daemon stopped; partial file preserved"
_CAPACITY_ERROR = "Recording start missed: parallel recording limit reached"
_STORAGE_POLL_SECONDS = 10


class _RefreshMode(Enum):
    DELAYED = "delayed"
    IMMEDIATE = "immediate"


class Recorder:
    def __init__(self, config, store=None, reader=None, captures=None):
        self._config = config
        self._llm = LlmDriver(config["llm"])
        self._genres = GenreNormalizer(config["llm"], llm=self._llm)
        self._store = store if store is not None else Store(config["storage"]["database"])
        self._reader = reader if reader is not None else SourceReader(
            config["sources"], config["storage"]["cache_directory"],
        )
        self._captures = captures if captures is not None else CaptureDriver(
            config["recording"], config["storage"]["recordings_directory"],
            config["time"]["timezone"],
        )
        self._stop_event = threading.Event()
        self._library = LibraryDriver(
            config["playback"]["command"], config["storage"]["recordings_directory"],
        )
        self._player = PlaybackDriver(config["playback"]["command"])
        self._storage = StorageDriver(
            config["storage"]["recordings_directory"], config["storage"]["max_recordings_gb"],
        )
        self._storage_due = 0
        self._active = {}
        self._source_lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._attempts = {}
        self._retry_at = {}
        now = time.time()
        self._store.recover(now)
        self._store.expire(now)
        self._prune_recordings()

        # Report login availability before starting background workers.
        _LOG.info("AI service: %s", "enabled" if self._llm.available() else "disabled")

    def stop(self):
        self._stop_event.set()

    def wait(self):
        self._stop_event.wait()

    def schedule(self, payload):
        mode = RecordingMode(payload.get("mode", RecordingMode.ONCE))
        name = str(payload.get("name", "")).strip()
        url = str(payload.get("url", "")).strip()

        if not name or len(name) > MAX_NAME_LENGTH:
            raise ValueError(f"Enter a name of at most {MAX_NAME_LENGTH} characters")

        address = urlparse(url)

        if address.scheme not in HTTP_SCHEMES or not address.hostname:
            raise ValueError("Enter an HTTP or HTTPS stream URL")

        try:
            start, end = float(payload["start"]), float(payload["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Enter valid start and end times")

        if not all(map(math.isfinite, (start, end))) or end <= start or end <= time.time():
            raise ValueError("The end must be in the future and after the start")

        if mode == RecordingMode.SERIES:
            padding = {
                "start": self._config["recording"]["start_padding_seconds"],
                "end": self._config["recording"]["end_padding_seconds"],
            }
            return self._store.add_series(name, payload.get("channel"), padding, time.time())

        return self._store.add_recording(name, url, start, end, time.time())

    def delete_series(self, series_id):
        self._store.delete_series(series_id)

    def clear_recordings(self, payload):
        group = RecordingGroup(payload.get("group"))

        # Finish any ongoing recommendation update before clearing its queue.
        with self._source_lock:
            self._store.clear_recordings(group)

    def cancel(self, recording_id):
        self._store.cancel(recording_id)

    def save_ai_query(self, payload):
        query = payload.get("query")

        if not isinstance(query, str):
            raise ValueError("Enter an AI query")

        with self._source_lock:
            self._store.save_ai_query(query)

    def run_ai(self):
        # Serialize manual runs with guide refreshes and queue clearing.
        with self._source_lock:
            self._schedule_ai()

    def discover_ai(self, payload):
        query = payload.get("query")

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Enter an AI query")

        # Return a request-local snapshot; discovery never changes preferences or schedules.
        return Recommender(self._config, store=self._store, llm=self._llm).select(query)

    def set_channel_state(self, payload):
        name = payload.get("channel")

        if not isinstance(name, str) or not name:
            raise ValueError("Choose a channel")

        state = ChannelState(payload.get("state"))
        self._store.set_channel_state(name, state, time.time())

    def recording_file(self, recording_id):
        row = self._store.recording(recording_id)

        if not row or not row["file"]:
            raise FileNotFoundError("Recording file not found")

        return self._captures.resolve(row["file"])

    def play(self, payload):
        filename = payload.get("name")

        if not isinstance(filename, str) or not filename:
            raise ValueError("Enter a video filename")

        self._library.play(filename)

    def play_live(self, payload):
        name = payload.get("channel")

        if not isinstance(name, str) or not name:
            raise ValueError("Choose a channel")

        # Resolve against the playlist instead of accepting arbitrary playback URLs.
        channel = next((row for row in self._store.channels() if row["name"] == name), None)

        if channel is None or channel["state"] == ChannelState.DISABLED:
            raise ValueError("Channel unavailable")

        self._player.play(channel["url"])

    def delete_file(self, payload):
        filename = payload.get("name")

        if not isinstance(filename, str) or not filename:
            raise ValueError("Enter a video filename")

        # Serialize deletion with capture startup and active-file checks.
        with self._file_lock:
            if filename in self._capture_files():
                raise ValueError("Stop the recording before deleting its file")

            self._library.delete(filename)

    def _source_snapshot(self, source, data, now):
        if source == Source.EPG:
            channels = self._store.channels()
            return channels, parse_epg(data, channels, now)

        channels = parse_channels(
            data.decode("utf-8-sig"), self._config["sources"]["disable_channels"],
        )
        cached = self._reader.cached(Source.EPG)
        programmes = parse_epg(cached, channels, now) if cached is not None else []
        return channels, programmes

    def refresh_sources(self):
        # Refresh channels first so the downloaded guide resolves against the new playlist.
        for source in Source:
            self.refresh(source)

    def reset_guide(self):
        # Serialize with refresh and capture startup; never orphan a running capture.
        with self._source_lock, self._file_lock:
            if self._active:
                raise ValueError("Stop all recordings before resetting the guide")

            self._store.reset()
            self._attempts.clear()
            self._retry_at.clear()

    def refresh(self, name):
        source = Source(name)

        with self._source_lock:
            attempted = time.time()

            try:
                data = self._reader.fetch(source)
                _LOG.info("Downloaded %s", source.value)
                channels, programmes = self._source_snapshot(source, data, attempted)
                if source == Source.EPG:
                    self._genres.normalize(programmes)

                self._reader.cache(source, data)
                self._store.save_source(source, channels, programmes, attempted)
                _LOG.info("Refreshed %s", source.value)
            except Exception as error:
                _LOG.exception("Could not refresh %s", source.value)
                self._store.fail_source(source, attempted, str(error))
                return

            if source == Source.EPG and self._llm.available():
                self._refresh_ai()

    def _refresh_ai(self):
        # Recommendation failures must not invalidate a successfully downloaded guide.
        try:
            self._schedule_ai()
        except Exception as error:
            _LOG.error("Could not refresh AI recordings: %s", error)

    def _schedule_ai(self):
        programmes = Recommender(self._config, store=self._store, llm=self._llm).select()
        recording = self._config["recording"]
        padding = {
            "start": recording["start_padding_seconds"],
            "end": recording["end_padding_seconds"],
        }
        self._store.schedule_ai(programmes, padding, time.time())

    def refresh_loop(self, mode=_RefreshMode.DELAYED):
        # Reuse saved data at startup unless a download was explicitly requested.
        delay = SECONDS_PER_MINUTE * self._config["sources"]["refresh_minutes"]
        first = time.monotonic() + delay if mode == _RefreshMode.DELAYED else 0
        due = {source: first for source in Source}

        while not self._stop_event.is_set():
            for source in due:
                if self._stop_event.is_set():
                    break

                if time.monotonic() < due[source]:
                    continue

                self.refresh(source)
                minutes = self._config["sources"]["refresh_minutes"]
                due[source] = time.monotonic() + SECONDS_PER_MINUTE * minutes

            self._stop_event.wait(_SOURCE_POLL_SECONDS)

    def _launch(self, row):
        filename = self._captures.filename(row)

        with self._file_lock, self._store.claim(row["id"], filename) as claimed:
            if not claimed:
                return

            capture = self._captures.start(row, filename)
            self._active[row["id"]] = (row["end"], capture)

    def _stop_reason(self, recording_id, end, now):
        row = self._store.recording(recording_id)

        if row["status"] == Status.CANCELLED:
            return Status.CANCELLED

        if self._stop_event.is_set():
            return Status.INTERRUPTED

        if now >= end:
            return Status.COMPLETED

        return None

    def _exit_status(self, recording_id, end, capture, code, now):
        if capture.reason:
            if code != _CLEAN_EXIT and capture.reason == Status.COMPLETED:
                return Status.FAILED

            return capture.reason

        if now >= end - _FINISH_TOLERANCE_SECONDS and code == _CLEAN_EXIT:
            return Status.COMPLETED

        self._attempts[recording_id] = self._attempts.get(recording_id, 0) + 1
        self._retry_at[recording_id] = now + _RETRY_DELAY_SECONDS
        limit = self._config["recording"]["reconnect_attempts"]

        if self._attempts[recording_id] <= limit and now < end:
            return Status.SCHEDULED

        return Status.FAILED

    def _exit_error(self, status, code):
        if status in (Status.COMPLETED, Status.CANCELLED):
            return None

        if status == Status.INTERRUPTED:
            return _STOPPED_ERROR

        return f"FFmpeg exited early (code {code}); see recording log"

    def _poll_active(self, now):
        for recording_id, (end, capture) in list(self._active.items()):
            reason = self._stop_reason(recording_id, end, now)

            if reason:
                capture.stop(reason)

            code = capture.poll()

            if code is None:
                continue

            del self._active[recording_id]
            status = self._exit_status(recording_id, end, capture, code, now)
            self._store.finish(recording_id, status, self._exit_error(status, code))

    def _launch_due(self, now):
        self._store.expire(now)

        for row in self._store.due(now):
            if len(self._active) >= self._config["recording"]["max_parallel"]:
                # Reject missed starts; reconnects already captured the beginning.
                if row["id"] not in self._attempts:
                    self._store.finish(row["id"], Status.MISSED, _CAPACITY_ERROR)

                continue

            if now < self._retry_at.get(row["id"], 0):
                continue

            try:
                self._launch(row)
            except OSError as error:
                _LOG.exception("Could not start FFmpeg")
                self._store.finish(row["id"], Status.FAILED, str(error))

    def scheduler_loop(self):
        # Drain active processes on shutdown before allowing the daemon to exit.
        while not self._stop_event.is_set() or self._active:
            now = time.time()
            self._poll_active(now)
            self._prune_recordings()

            if self._stop_event.is_set():
                time.sleep(_SHUTDOWN_POLL_SECONDS)
                continue

            self._clean_storage()
            self._launch_due(now)
            self._stop_event.wait(_SCHEDULER_POLL_SECONDS)

    def _prune_recordings(self):
        # Drop terminal rows and retry state, protecting captures still stopping.
        for recording_id in self._store.prune_recordings(tuple(self._active)):
            self._attempts.pop(recording_id, None)
            self._retry_at.pop(recording_id, None)

    def _capture_files(self):
        # Cancellation changes status before FFmpeg exits; protect stopping captures too.
        return {
            row["file"] for row in self._store.recordings()
            if row["file"] and (row["status"] == Status.RECORDING or row["id"] in self._active)
        }

    def _clean_storage(self):
        if time.monotonic() < self._storage_due:
            return

        # Cleanup runs on the capture thread so no recording starts during deletion.
        self._storage.clean(self._capture_files())
        self._storage_due = time.monotonic() + _STORAGE_POLL_SECONDS

    def state(self):
        return {
            "version": version("tivu"),
            "configuration": self._config.get(CONFIG_TEXT_KEY, ""),
            "timezone": self._config["time"]["timezone"],
            "recordings_directory": self._captures.directory,
            "storage": self._storage.usage(),
            "recordings": self._store.recordings(),
            "series": self._store.series(),
            "ai_enabled": self._llm.available(),
            "ai_query": self._store.ai_query(),
            "files": self._library.files(),
            "channels": [
                {
                    "name": row["name"], "url": row["url"],
                    "icon": row["icon"], "state": row["state"],
                }
                for row in self._store.channels()
            ],
            "programmes": self._store.programmes(time.time()),
            "sources": self._store.source_status(),
            "padding": {
                "start": self._config["recording"]["start_padding_seconds"],
                "end": self._config["recording"]["end_padding_seconds"],
            },
        }


def _serve(config, desktop=None, refresh=_RefreshMode.DELAYED):
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    # Signal handlers request shutdown; the main thread drains the workers.
    def _shutdown(signum, frame):
        recorder.stop()

        if desktop is not None:
            desktop.close()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    scheduler = threading.Thread(target=recorder.scheduler_loop, name="scheduler")
    threads = [
        scheduler,
        threading.Thread(target=recorder.refresh_loop, args=(refresh,), name="sources", daemon=True),
        threading.Thread(target=server.serve_forever, name="http", daemon=True),
    ]

    for thread in threads:
        thread.start()

    _LOG.info("Dashboard: http://%s:%s", config["server"]["host"], config["server"]["port"])
    try:
        if desktop is None:
            recorder.wait()
        else:
            desktop.run(recorder.stop)
    finally:
        recorder.stop()
        server.shutdown()
        server.server_close()
        scheduler.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, help="use a custom configuration file",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="download playlist and guide at startup",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true", help="run without the desktop tray")
    mode.add_argument(
        "--chatgpt-login", action="store_true", help="sign in with ChatGPT through the browser",
    )
    mode.add_argument("--chatgpt-logout", action="store_true", help="sign out of the active ChatGPT account")
    mode.add_argument("--chatgpt-status", action="store_true", help="list saved ChatGPT accounts")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)

    if args.chatgpt_login or args.chatgpt_logout or args.chatgpt_status:
        try:
            session = ChatGPTSession()

            if args.chatgpt_login:
                label = session.login()
                print(f"You're using your ChatGPT plan: {label}")
                print("AI enabled: guide updates may send programme metadata to OpenAI.")
                print("Manage usage: https://chatgpt.com/settings/usage")
            elif args.chatgpt_logout:
                session.logout()
                print("Signed out of ChatGPT.")
            else:
                print(session.status())
        except (RuntimeError, ValueError, OSError) as error:
            parser.error(str(error))

        return

    if not shutil.which(config["recording"]["ffmpeg"]):
        parser.error("FFmpeg was not found; configure recording.ffmpeg")

    try:
        with InstanceLock(config["storage"]["database"]):
            desktop = None

            if not args.daemon:
                from .desktop import TrayDriver, has_display

                # Headless sessions run without importing Qt.
                if has_display():
                    desktop = TrayDriver(config["server"])

            refresh = _RefreshMode.IMMEDIATE if args.refresh else _RefreshMode.DELAYED
            _serve(config, desktop, refresh)
    except RuntimeError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
