"""Application facade for recording, guide, and library operations."""

import logging
import math
import threading
import time
from importlib.metadata import version
from urllib.parse import urlparse

from .archive import ArchiveService
from .archive_driver import ArchiveDriver
from .capture_driver import CaptureDriver
from .configuration import CONFIG_TEXT_KEY
from .domain import (
    CAPTURE_SUFFIXES,
    HTTP_SCHEMES,
    MAX_NAME_LENGTH,
    SECONDS_PER_MINUTE,
    ChannelState,
    RecordingGroup,
    RecordingMode,
)
from .encoding import EncodingService
from .encoding_driver import EncodingDriver
from .guide import GuideService
from .library_driver import LibraryDriver, PlaybackDriver, StorageDriver
from .llm import LlmDriver
from .scheduler import Scheduler
from .source_driver import SourceReader
from .storage import Store

_LOG = logging.getLogger(__name__)


class Recorder:
    def __init__(self, config, store=None, reader=None, captures=None):
        self._config = config
        self._llm = LlmDriver(config["llm"])
        self._store = store if store is not None else Store(config["storage"]["database"])
        self._reader = reader if reader is not None else SourceReader(
            config["sources"], config["storage"]["cache_directory"],
        )
        self._captures = captures if captures is not None else CaptureDriver(
            config["recording"], config["storage"]["recordings_directory"],
        )
        self._stop_event = threading.Event()
        self._cycle_ready = threading.Condition()
        self._cycle_busy = False
        self._archive_requested = False
        self._player = PlaybackDriver(config["playback"]["command"])
        self._library = LibraryDriver(self._player, config["storage"]["recordings_directory"])
        self._storage = StorageDriver(
            config["storage"]["recordings_directory"], config["storage"]["max_recordings_gb"],
        )
        self._source_lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._encoding = EncodingService(
            config["encoding"], self._store,
            EncodingDriver(config["storage"]["recordings_directory"]),
        )
        self._archive = ArchiveService(
            ArchiveDriver(self._library, self._stop_event), self._encoding,
            self._file_lock, self._stop_event,
        )
        self._guide = GuideService(
            config, self._store, self._reader, self._llm, self._source_lock, self._stop_event,
        )
        self._scheduler = Scheduler(
            config["recording"], self._store, self._captures, self._storage,
            self._file_lock, self._stop_event, self._encoding,
        )

        # Report login availability before starting background workers.
        _LOG.info("AI service: %s", "enabled" if self._llm.available() else "disabled")

    def stop(self):
        self._stop_event.set()
        with self._cycle_ready:
            self._cycle_ready.notify_all()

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
            series_id = self._store.add_series(name, payload.get("channel"), padding, time.time())
            _LOG.info("Series scheduled: id=%s", series_id)
            return series_id

        recording_id = self._store.add_recording(name, url, start, end, time.time())
        _LOG.info("Recording scheduled: id=%s start=%s end=%s", recording_id, start, end)
        return recording_id

    def delete_series(self, series_id):
        self._store.delete_series(series_id)
        _LOG.info("Series deleted: id=%s", series_id)

    def clear_recordings(self, payload):
        group = RecordingGroup(payload.get("group"))

        # Finish any ongoing recommendation update before clearing its queue.
        with self._source_lock:
            self._store.clear_recordings(group)
            _LOG.info("Recordings cleared: group=%s", group.value)

    def cancel(self, recording_id):
        with self._file_lock:
            self._store.cancel(recording_id)
        _LOG.info("Recording cancelled: id=%s", recording_id)

    def stop_recording(self, payload):
        recording_id = payload.get("id")
        source = payload.get("source")

        if recording_id is not None and (
            not isinstance(recording_id, int) or isinstance(recording_id, bool) or recording_id <= 0
        ):
            raise ValueError("Invalid recording ID")

        if source is not None and (
            not isinstance(source, str) or not source.endswith(CAPTURE_SUFFIXES)
            or any(character in source for character in ("/", "\\", "\0"))
        ):
            raise ValueError("Invalid recording filename")

        if recording_id is None and source is None:
            raise ValueError("Choose a recording to stop")

        self._scheduler.stop_recording(recording_id, source)
        _LOG.info("Recording stop requested: id=%s source=%s", recording_id, source)

    def save_ai_query(self, payload):
        query = payload.get("query")

        if not isinstance(query, str):
            raise ValueError("Enter an AI query")

        with self._source_lock:
            self._store.save_ai_query(query)
            _LOG.info("AI preferences saved")

    def run_ai(self):
        self._guide.run_ai()

    def discover_ai(self, payload):
        query = payload.get("query")

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Enter an AI query")

        # Return a request-local snapshot; discovery never changes preferences or schedules.
        return self._guide.discover(query)

    def set_channel_state(self, payload):
        name = payload.get("channel")

        if not isinstance(name, str) or not name:
            raise ValueError("Choose a channel")

        state = ChannelState(payload.get("state"))
        self._store.set_channel_state(name, state, time.time())
        _LOG.info("Channel state changed: channel=%s state=%s", name, state.value)

    def play(self, payload):
        filename = payload.get("name")

        if not isinstance(filename, str) or not filename:
            raise ValueError("Enter a video filename")

        self._library.play(filename)
        _LOG.info("Recording playback started: file=%s", filename)

    def play_live(self, payload):
        name = payload.get("channel")

        if not isinstance(name, str) or not name:
            raise ValueError("Choose a channel")

        # Resolve against the playlist instead of accepting arbitrary playback URLs.
        channel = next((row for row in self._store.channels() if row["name"] == name), None)

        if channel is None or channel["state"] == ChannelState.DISABLED:
            raise ValueError("Channel unavailable")

        self._player.play(channel["url"])
        _LOG.info("Live playback started: channel=%s", name)

    def delete_file(self, payload):
        filename = payload.get("name")

        if not isinstance(filename, str) or not filename:
            raise ValueError("Enter a video filename")

        # Serialize deletion with capture startup and active-file checks.
        with self._file_lock:
            if filename in self._scheduler.protected_files():
                raise ValueError("Stop the recording or wait for encoding before deleting its file")

            self._library.delete(filename)
            _LOG.info("Recording file deleted: file=%s", filename)

    def refresh_sources(self):
        self._guide.refresh_sources()

    def reset_guide(self):
        # Finish guide updates before taking the capture reset lock.
        with self._source_lock:
            self._scheduler.reset()
            _LOG.info("Guide reset")

    def refresh_loop(self):
        minutes = self._config["sources"]["refresh_minutes"]
        interval = SECONDS_PER_MINUTE * minutes
        _LOG.info("Periodic guide and archive processing: interval=%s min", minutes)
        due = time.monotonic() + interval

        # Warm the guide on this worker without starting archive processing.
        try:
            self._guide.refresh_sources(stale_after=interval)
        except Exception:
            _LOG.exception("Startup guide refresh failed")

        while True:
            with self._cycle_ready:
                self._cycle_ready.wait_for(self._wake_cycle, max(0, due - time.monotonic()))
                if self._stop_event.is_set():
                    return

                manual = self._archive_requested
                self._archive_requested = False
                self._cycle_busy = True

            try:
                if manual:
                    self._process_archive()
                else:
                    self._periodic_cycle()
            finally:
                with self._cycle_ready:
                    self._cycle_busy = False

            if manual:
                continue

            # Keep the cadence, skipping ticks missed during a long cycle.
            elapsed = max(0, time.monotonic() - due)
            due += (elapsed // interval + 1) * interval

    def _wake_cycle(self):
        return self._archive_requested or self._stop_event.is_set()

    def process_files(self):
        # Send a manual request to the same worker that handles periodic jobs.
        with self._cycle_ready:
            if self._cycle_busy or self._wake_cycle():
                return False

            self._archive_requested = True
            self._cycle_ready.notify()

        _LOG.info("Manual archive processing requested")
        return True

    def _process_archive(self):
        if self._stop_event.is_set():
            return

        try:
            self._archive.run()
        except Exception:
            _LOG.exception("Archive processing failed")

    def _periodic_cycle(self):
        _LOG.info("Periodic cycle started")
        try:
            self._guide.refresh_sources()
        except Exception:
            _LOG.exception("Periodic guide refresh failed")

        self._process_archive()
        _LOG.info("Periodic cycle finished")

    def scheduler_loop(self):
        self._scheduler.scheduler_loop()

    def state(self):
        # Read in-memory progress under the same lock used to advance encoding jobs.
        with self._file_lock:
            encoding = self._archive.jobs()

        return {
            "version": version("tivu"),
            "configuration": self._config.get(CONFIG_TEXT_KEY, ""),
            "timezone": self._config["time"]["timezone"],
            "recordings_directory": self._captures.directory,
            "storage": self._storage.usage(),
            "recordings": self._store.recordings(),
            "encoding": encoding,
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
