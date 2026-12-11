"""Source, process, and instance-lock I/O."""

import fcntl
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import BYTES_PER_GB, STORAGE_HIGH_WATER, STORAGE_LOW_WATER

_LOG = logging.getLogger("tv-recorder")
_DOWNLOAD_TIMEOUT = 60
_USER_AGENT = "tv-recorder/2.0"
_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
_MUXERS = {"ts": "mpegts", "mkv": "matroska"}
_VIDEO_SUFFIXES = {".ts", ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".mpeg", ".mpg"}


class SourceReader:
    def __init__(self, settings, directory):
        self._settings = settings
        self._directory = Path(directory)
        self._directory.mkdir(parents=True, exist_ok=True)

    def fetch(self, source):
        request = urllib.request.Request(
            self._settings[source.value + "_url"],
            headers={"User-Agent": _USER_AGENT},
        )

        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
            return response.read()

    def cached(self, source):
        path = self._directory / source.value
        return path.read_bytes() if path.exists() else None

    def cache(self, source, data):
        temporary = self._directory / (source.value + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(self._directory / source.value)


class Capture:
    def __init__(self, process):
        self._process = process
        self._reason = None
        self._stop_time = None

    @property
    def reason(self):
        return self._reason

    def stop(self, reason):
        if self._reason:
            return

        self._reason = reason
        self._stop_time = time.monotonic()

        try:
            self._process.stdin.write(b"q\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            pass

    def poll(self):
        if self._stop_time and time.monotonic() - self._stop_time > _STOP_TIMEOUT:
            self._process.kill()

        code = self._process.poll()

        if code is None:
            return None

        try:
            self._process.stdin.close()
        except OSError:
            pass

        return code


class CaptureDriver:
    def __init__(self, settings, directory, timezone):
        self._settings = settings
        self._directory = Path(directory)
        self._timezone = ZoneInfo(timezone)
        self._directory.mkdir(parents=True, exist_ok=True)

    @property
    def directory(self):
        return str(self._directory)

    def filename(self, recording):
        stamp = datetime.now(self._timezone).strftime(_STAMP_FORMAT)
        slug = re.sub(r"[^\w.-]+", "_", recording["name"])[:_SLUG_LENGTH]
        slug = slug.strip("._") or "recording"
        return f"{stamp}_{slug}_{recording['id']}_{time.time_ns()}.{self._settings['container']}"

    def start(self, recording, filename):
        output = self._directory / filename
        log_file = output.with_suffix(output.suffix + ".log")
        duration = max(_MIN_DURATION, recording["end"] - time.time())
        command = [
            self._settings["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-n",
            "-rw_timeout", str(_STREAM_TIMEOUT_US), "-i", recording["url"],
            "-t", str(duration), "-map", "0:v?", "-map", "0:a?",
            "-c", "copy", "-f", _MUXERS[self._settings["container"]], str(output),
        ]

        # Separate files retain each attempt without overwriting partial output.
        with log_file.open("ab") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
            )

        return Capture(process)

    def resolve(self, filename):
        path = (self._directory / filename).resolve()

        if path.parent != self._directory.resolve():
            raise PermissionError("Recording is outside the configured folder")

        if not path.is_file():
            raise FileNotFoundError("Recording file not found")

        return path


class PlaybackDriver:
    def __init__(self, command):
        self._command = command

    def play(self, target):
        # Launch files or trusted channel URLs without a shell; reap on exit.
        process = subprocess.Popen(
            [*self._command, target], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=process.wait, daemon=True).start()


class LibraryDriver:
    def __init__(self, command, directory):
        self._player = PlaybackDriver(command)
        self._directory = Path(directory).resolve()

    def _resolve(self, filename):
        path = (self._directory / filename).resolve()

        if path.parent != self._directory or Path(filename).name != filename:
            raise PermissionError("Video is outside the configured folder")

        if path.suffix.lower() not in _VIDEO_SUFFIXES or not path.is_file():
            raise FileNotFoundError("Video file not found")

        return path

    def files(self):
        # Scan disk, not SQLite: deleted files and logs must not appear.
        rows = []

        for entry in self._directory.iterdir():
            try:
                path = self._resolve(entry.name)
                stat = path.stat()
            except (OSError, ValueError):
                continue

            rows.append({"name": entry.name, "size": stat.st_size, "modified": stat.st_mtime})

        return sorted(rows, key=lambda row: row["name"].casefold())

    def play(self, filename):
        path = self._resolve(filename)

        self._player.play(str(path))

    def delete(self, filename):
        # Reuse playback validation to restrict deletion to videos in this folder.
        if (self._directory / filename).is_symlink():
            raise PermissionError("Cannot delete symbolic links")

        path = self._resolve(filename)
        path.unlink()

        log = path.with_suffix(path.suffix + ".log")

        if log.is_file() and not log.is_symlink():
            log.unlink()


class StorageDriver:
    def __init__(self, directory, maximum_gb):
        self._directory = Path(directory).resolve()
        self._maximum = maximum_gb * BYTES_PER_GB

    def _snapshot(self):
        # Count all regular files, but never follow links outside the target.
        rows = []

        for root, _, filenames in os.walk(self._directory, followlinks=False):
            for filename in filenames:
                path = Path(root) / filename

                try:
                    if path.is_symlink() or not path.is_file():
                        continue

                    stat = path.stat()
                except OSError:
                    continue

                rows.append((path, stat.st_size, stat.st_mtime))

        return rows

    def usage(self):
        return {
            "used": sum(size for _, size, _ in self._snapshot()),
            "maximum": self._maximum,
        }

    def clean(self, protected):
        rows = self._snapshot()
        used = sum(size for _, size, _ in rows)

        if used < self._maximum * STORAGE_HIGH_WATER:
            return

        sizes = {path: size for path, size, _ in rows}

        # Only prune root-level videos and their logs; preserve unrelated files.
        for path, size, _ in sorted(rows, key=lambda row: (row[2], str(row[0]))):
            if used < self._maximum * STORAGE_LOW_WATER:
                break

            if (
                path.parent != self._directory or path.name in protected
                or path.suffix.lower() not in _VIDEO_SUFFIXES
            ):
                continue

            try:
                path.unlink()
                used -= size
                log = path.with_suffix(path.suffix + ".log")

                if log in sizes:
                    log.unlink()
                    used -= sizes[log]

                _LOG.info("Removed old recording %s", path.name)
            except OSError:
                _LOG.exception("Could not remove recording %s", path.name)

        if used >= self._maximum * STORAGE_LOW_WATER:
            _LOG.warning("Storage remains above cleanup target; no removable videos left")


class InstanceLock:
    def __init__(self, database):
        self._path = Path(database + ".lock")
        self._stream = None

    def __enter__(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self._path.open("a")

        try:
            fcntl.flock(self._stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._stream.close()
            raise RuntimeError("Another daemon is already using this database")

        return self

    def __exit__(self, *args):
        self._stream.close()
