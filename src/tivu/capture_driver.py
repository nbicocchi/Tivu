"""FFmpeg capture processes and recording paths."""

import logging
import math
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import FFMPEG_COMMAND, Status
from .probe_driver import MediaProbe

_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
_MUXERS = {"ts": "mpegts", "mkv": "matroska"}
_CLEAN_EXIT = 0
_FAILED_EXIT = 1
_PROBE_ENTRIES = "stream=codec_type,width,height,duration:format=duration"
_DURATION_TOLERANCE = 2
_DURATION_RATIO = 0.05
_LOG = logging.getLogger(__name__)


class Capture:
    def __init__(self, process, output, duration):
        self._process = process
        self._output = output
        self._duration = duration
        self._reason = None
        self._stop_time = None
        self._probe = None
        self._result = None

    @property
    def reason(self):
        return self._reason

    def stop(self, reason):
        # Cancellation overrides a completed capture while metadata is still pending.
        if self._reason and (
            reason == Status.COMPLETED or self._reason in (Status.CANCELLED, Status.INTERRUPTED)
        ):
            return

        self._reason = reason
        self._stop_time = time.monotonic()

        if self._probe is not None and reason != Status.COMPLETED:
            self._probe.stop()
            self._probe = None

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

        if code != _CLEAN_EXIT or self._reason in (Status.CANCELLED, Status.INTERRUPTED):
            return code

        # Probe asynchronously; other captures must still start and stop on time.
        try:
            if self._probe is None:
                if self._output.stat().st_size == 0:
                    raise ValueError("FFmpeg produced no recording data")

                self._probe = MediaProbe(self._output, _PROBE_ENTRIES)

            info = self._probe.poll()

            if info is None:
                return None

            self._check_output(info)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            _LOG.error("Invalid recording %s: %s", self._output.name, error)
            self._result = _FAILED_EXIT
            return self._result

        self._result = code
        return self._result

    def _check_output(self, info):
        videos = [stream for stream in info["streams"] if stream.get("codec_type") == "video"]

        if not videos or any(not stream.get("width") or not stream.get("height") for stream in videos):
            raise ValueError("Recording contains no readable video")

        # Some containers omit stream durations; always check the container too.
        durations = [float(info["format"]["duration"])]
        durations.extend(
            float(stream["duration"]) for stream in videos
            if stream.get("duration") not in (None, "N/A")
        )
        tolerance = min(_DURATION_TOLERANCE, self._duration * _DURATION_RATIO)

        for duration in durations:
            if not math.isfinite(duration) or duration <= 0 or abs(duration - self._duration) > tolerance:
                raise ValueError(f"Recorded duration {duration}s; expected {self._duration:.2f}s")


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

        return Capture(process, output, duration)

    def discard(self, filename):
        # Remove failed attempts and their logs without following external links.
        path = self._directory / filename

        if Path(filename).name != filename or path.is_symlink() or path.resolve().parent != self._directory.resolve():
            raise PermissionError("Recording is outside the configured folder")

        path.unlink(missing_ok=True)
        log = path.with_suffix(path.suffix + ".log")

        if not log.is_symlink():
            log.unlink(missing_ok=True)
