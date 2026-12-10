#!/usr/bin/env python3
"""Persistent TV recording daemon and local web dashboard."""

import argparse
import logging
import math
import shutil
import signal
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from configuration import load_config
from domain import ChannelState, HTTP_SCHEMES, MAX_NAME_LENGTH, SECONDS_PER_MINUTE, RecordingMode, Source, Status
from drivers import CaptureDriver, InstanceLock, LibraryDriver, PlaybackDriver, SourceReader, StorageDriver
from sources import parse_channels, parse_epg
from storage import Store
from webserver import make_server

_ROOT = Path(__file__).resolve().parent
_LOG = logging.getLogger("tv-recorder")
_SOURCE_POLL_SECONDS = 1
_SCHEDULER_POLL_SECONDS = 0.5
_SHUTDOWN_POLL_SECONDS = 0.1
_RETRY_DELAY_SECONDS = 5
_FINISH_TOLERANCE_SECONDS = 2
_CLEAN_EXIT = 0
_STOPPED_ERROR = "Daemon stopped; partial file preserved"
_STORAGE_POLL_SECONDS = 10


class Recorder:
    def __init__(self, config, store=None, reader=None, captures=None):
        self._config = config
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
        self._store.recover()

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

    def cancel(self, recording_id):
        self._store.cancel(recording_id)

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
            if any(
                row["file"] == filename and row["status"] == Status.RECORDING
                for row in self._store.recordings()
            ):
                raise ValueError("Stop the recording before deleting its file")

            self._library.delete(filename)

    def _source_snapshot(self, source, data, now):
        if source == Source.EPG:
            channels = self._store.channels()
            return channels, parse_epg(data, channels, now)

        channels = parse_channels(
            data.decode("utf-8-sig"), self._config["sources"]["exclude_channels"],
        )
        cached = self._reader.cached(Source.EPG)
        programmes = parse_epg(cached, channels, now) if cached is not None else []
        return channels, programmes

    def refresh(self, name):
        source = Source(name)

        with self._source_lock:
            attempted = time.time()

            try:
                data = self._reader.fetch(source)
                channels, programmes = self._source_snapshot(source, data, attempted)
                self._reader.cache(source, data)
                self._store.save_source(source, channels, programmes, attempted)
                _LOG.info("Refreshed %s", source.value)
            except Exception as error:
                _LOG.exception("Could not refresh %s", source.value)
                self._store.fail_source(source, attempted, str(error))

    def refresh_loop(self):
        due = {source: 0 for source in Source}

        while not self._stop_event.is_set():
            for source in due:
                if self._stop_event.is_set():
                    break

                if time.monotonic() < due[source]:
                    continue

                self.refresh(source)
                minutes = self._config["sources"][source.value + "_refresh_minutes"]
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
                return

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

            if self._stop_event.is_set():
                time.sleep(_SHUTDOWN_POLL_SECONDS)
                continue

            self._clean_storage()
            self._launch_due(now)
            self._stop_event.wait(_SCHEDULER_POLL_SECONDS)

    def _clean_storage(self):
        if time.monotonic() < self._storage_due:
            return

        # Cleanup runs on the capture thread so no recording starts during deletion.
        protected = {
            row["file"] for row in self._store.recordings()
            if row["status"] == Status.RECORDING and row["file"]
        }
        self._storage.clean(protected)
        self._storage_due = time.monotonic() + _STORAGE_POLL_SECONDS

    def state(self):
        return {
            "timezone": self._config["time"]["timezone"],
            "recordings_directory": self._captures.directory,
            "storage": self._storage.usage(),
            "recordings": self._store.recordings(),
            "series": self._store.series(),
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


def _serve(config):
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    # Signal handlers request shutdown; the main thread drains the workers.
    def _shutdown(signum, frame):
        recorder.stop()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    scheduler = threading.Thread(target=recorder.scheduler_loop, name="scheduler")
    threads = [
        scheduler,
        threading.Thread(target=recorder.refresh_loop, name="sources", daemon=True),
        threading.Thread(target=server.serve_forever, name="http", daemon=True),
    ]

    for thread in threads:
        thread.start()

    _LOG.info("Dashboard: http://%s:%s", config["server"]["host"], config["server"]["port"])
    recorder.wait()
    server.shutdown()
    server.server_close()
    scheduler.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=_ROOT / "config.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)

    if not shutil.which(config["recording"]["ffmpeg"]):
        parser.error("FFmpeg was not found; configure recording.ffmpeg")

    try:
        with InstanceLock(config["storage"]["database"]):
            _serve(config)
    except RuntimeError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
