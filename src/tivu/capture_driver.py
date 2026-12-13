"""FFmpeg capture processes and recording paths."""

import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import FFMPEG_COMMAND

_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
_MUXERS = {"ts": "mpegts", "mkv": "matroska"}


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
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-n",
            "-rw_timeout", str(_STREAM_TIMEOUT_US), "-i", recording["url"],
            "-t", str(duration), "-map", "0:v?", "-map", "0:a?",
            "-c", "copy", "-f", _MUXERS[self._settings["container"]], str(output),
        ]

        # Preserve partial output and a separate log for every attempt.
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

    def discard(self, filename):
        # Remove failed attempts and their logs without following external links.
        path = self._directory / filename

        if Path(filename).name != filename or path.is_symlink() or path.resolve().parent != self._directory.resolve():
            raise PermissionError("Recording is outside the configured folder")

        path.unlink(missing_ok=True)
        log = path.with_suffix(path.suffix + ".log")

        if not log.is_symlink():
            log.unlink(missing_ok=True)
