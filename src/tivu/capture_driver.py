"""FFmpeg capture processes and recording paths."""

import logging
import re
import subprocess
import time
from pathlib import Path

from .domain import (
    CAPTURE_SUFFIXES,
    COMPLETE_MARK,
    FFMPEG_COMMAND,
    PART_MARK,
    Status,
    capture_stamp,
)

_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_MUXERS = {"ts": "mpegts", "mkv": "matroska"}
_CLEAN_EXIT = 0
_ERROR_TAIL_BYTES = 4096
_LOG = logging.getLogger(__name__)


class Capture:
    def __init__(self, process, output):
        self._process = process
        self._output = output
        self._reason = None
        self._stop_time = None
        self._result = None

    @property
    def reason(self):
        return self._reason

    def stop(self, reason):
        # Cancellation overrides an in-progress graceful stop.
        if self._reason and (
            reason == Status.COMPLETED or self._reason in (Status.CANCELLED, Status.INTERRUPTED)
        ):
            return

        self._reason = reason
        self._stop_time = time.monotonic()

        try:
            self._process.stdin.write(b"q\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            pass

    def poll(self):
        if self._result is not None:
            return self._result

        if self._stop_time and time.monotonic() - self._stop_time > _STOP_TIMEOUT:
            self._process.kill()

        code = self._process.poll()

        if code is None:
            return None

        try:
            self._process.stdin.close()
        except OSError:
            pass

        if code != _CLEAN_EXIT and self._reason not in (Status.CANCELLED, Status.INTERRUPTED):
            self._log_failure(code)

        self._result = code
        return self._result

    def complete(self):
        # Expose the finished capture only after FFmpeg closes the file.
        if self._output.stat().st_size == 0:
            raise ValueError("FFmpeg produced no recording data")

        completed = self._output.with_stem(
            self._output.stem.removesuffix(PART_MARK) + COMPLETE_MARK,
        )
        self._output.replace(completed)

        # Diagnostics are auxiliary; a failed move cannot undo publication.
        log = self._output.with_suffix(self._output.suffix + ".log")
        try:
            log.replace(completed.with_suffix(completed.suffix + ".log"))
        except OSError:
            _LOG.warning("Could not move capture log: %s", log.name)

    def _log_failure(self, code):
        # Preserve the last diagnostic before the scheduler removes the attempt.
        path = self._output.with_suffix(self._output.suffix + ".log")
        try:
            with path.open("rb") as log:
                log.seek(max(0, path.stat().st_size - _ERROR_TAIL_BYTES))
                lines = log.read(_ERROR_TAIL_BYTES).decode(errors="replace").strip().splitlines()
        except OSError:
            lines = []

        _LOG.error(
            "FFmpeg failed for %s (code %s): %s", self._output.name, code,
            lines[-1] if lines else "no diagnostic available",
        )


class CaptureDriver:
    def __init__(self, settings, directory):
        self._settings = settings
        self._directory = Path(directory)
        self._directory.mkdir(parents=True, exist_ok=True)

    @property
    def directory(self):
        return str(self._directory)

    def filename(self, recording):
        slug = re.sub(r"[^\w.-]+", "_", recording["name"])[:_SLUG_LENGTH]
        # Leave room for timestamp, state and sidecars on byte-limited filesystems.
        slug = slug.encode()[:_SLUG_LENGTH].decode(errors="ignore")
        slug = slug.strip("._") or "recording"
        return f"{slug}_{time.time_ns()}{PART_MARK}.{self._settings['container']}"

    def discard_parts(self):
        # Remove unfinished captures left by a previous process.
        for path in self._directory.iterdir():
            if (
                path.suffix in CAPTURE_SUFFIXES and not path.is_symlink() and path.is_file()
                and capture_stamp(path.stem, PART_MARK) is not None
            ):
                self.discard(path.name)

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

        return Capture(process, output)

    def discard(self, filename):
        # Remove failed attempts and their logs without following external links.
        path = self._directory / filename

        if Path(filename).name != filename or path.is_symlink() or path.resolve().parent != self._directory.resolve():
            raise PermissionError("Recording is outside the configured folder")

        path.unlink(missing_ok=True)
        log = path.with_suffix(path.suffix + ".log")

        if not log.is_symlink():
            log.unlink(missing_ok=True)
