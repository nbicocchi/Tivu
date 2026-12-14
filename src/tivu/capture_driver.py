"""FFmpeg capture processes and recording paths."""

import logging
import re
import subprocess
import time
from pathlib import Path

from .domain import (
    CAPTURE_EXTENSION,
    FFMPEG_COMMAND,
    MATROSKA,
    RecordingFolder,
    Status,
)
from .pipeline_driver import PipelineDriver

_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_CLEAN_EXIT = 0
_ERROR_TAIL_BYTES = 4096
_LOG_SUFFIX = ".log"
_LOG = logging.getLogger(__name__)


class Capture:
    def __init__(self, process, output, queue, recording):
        self._process = process
        self._output = output
        self._queue = queue
        self._recording = recording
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

        name = self._output.name
        self._queue.accept(name, self._recording)

        # Diagnostics are auxiliary; a failed move cannot undo publication.
        log = self._output.with_suffix(self._output.suffix + _LOG_SUFFIX)
        try:
            log.replace(self._queue.path(RecordingFolder.TO_VERIFY, log.name))
        except OSError:
            _LOG.warning("Could not move capture log: %s", log.name)

    def _log_failure(self, code):
        # Preserve the last diagnostic before the scheduler removes the attempt.
        path = self._output.with_suffix(self._output.suffix + _LOG_SUFFIX)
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
    def __init__(self, directory):
        self._directory = Path(directory)
        self._queue = PipelineDriver(directory)

    @property
    def directory(self):
        return str(self._directory)

    def filename(self, recording):
        slug = re.sub(r"[^\w.-]+", "_", recording["name"])[:_SLUG_LENGTH]
        # Leave room for timestamp, state and sidecars on byte-limited filesystems.
        slug = slug.encode()[:_SLUG_LENGTH].decode(errors="ignore")
        slug = slug.strip("._") or "recording"
        return f"{slug}_{time.time_ns()}{CAPTURE_EXTENSION}"

    def discard_parts(self):
        self._queue.reset_downloads()

    def start(self, recording, filename):
        output = self._queue.path(RecordingFolder.DOWNLOADING, filename)
        log_file = output.with_suffix(output.suffix + _LOG_SUFFIX)
        duration = max(_MIN_DURATION, recording["end"] - time.time())
        command = [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-n",
            "-rw_timeout", str(_STREAM_TIMEOUT_US), "-i", recording["url"],
            "-t", str(duration), "-map", "0:v?", "-map", "0:a?",
            "-c", "copy", "-f", MATROSKA, str(output),
        ]

        # Preserve partial output and a separate log for every attempt.
        with log_file.open("ab") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
            )

        return Capture(process, output, self._queue, recording)

    def discard(self, filename):
        self._queue.discard_download(filename)
