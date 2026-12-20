"""FFmpeg capture processes and recording paths."""

import logging
import re
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from .domain import (
    CAPTURE_EXTENSION,
    FFMPEG_COMMAND,
    MATROSKA,
    RecordingFolder,
    Status,
)
from .pipeline_driver import PipelineDriver
from .probe_driver import MediaProbe

_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_SLUG_LENGTH = 100
_CLEAN_EXIT = 0
_FAILED_EXIT = 1
_ERROR_TAIL_BYTES = 4096
_LOG_SUFFIX = ".log"
_LOG = logging.getLogger(__name__)


def _metadata_int(value):
    # FFprobe may omit numeric fields or report them as N/A.
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _video_rank(stream):
    # HLS variants may expose bitrate as a tag rather than a stream field.
    tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
    bitrate = _metadata_int(tags.get("variant_bitrate") or stream.get("bit_rate"))

    return stream["width"] * stream["height"], bitrate


def _audio_rank(stream):
    # Prefer more channels, then compare track bitrate and sample rate.
    return (
        _metadata_int(stream.get("channels")),
        _metadata_int(stream.get("bit_rate")),
        _metadata_int(stream.get("sample_rate")),
    )


class Capture:
    def __init__(self, output, queue, recording):
        self._process = None
        self._output = output
        self._queue = queue
        self._recording = recording
        self._reason = None
        self._stop_time = None
        self._result = None
        self._probe = MediaProbe(recording["url"])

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

        if self._probe is not None:
            self._probe.stop()
            self._probe = None
            self._result = _FAILED_EXIT if reason == Status.COMPLETED else _CLEAN_EXIT
            return

        if self._process is None:
            return

        with suppress(OSError, ValueError):
            self._process.stdin.write(b"q\n")
            self._process.stdin.flush()

    def poll(self):
        if self._result is not None:
            return self._result

        if self._probe is not None:
            return self._prepare()

        if self._stop_time and time.monotonic() - self._stop_time > _STOP_TIMEOUT:
            self._process.kill()

        code = self._process.poll()

        if code is None:
            return None

        with suppress(OSError):
            self._process.stdin.close()

        if code != _CLEAN_EXIT and self._reason not in (Status.CANCELLED, Status.INTERRUPTED):
            self._log_failure(code)

        self._result = code
        return self._result

    def _prepare(self):
        # Probe asynchronously so one slow stream cannot delay other captures.
        try:
            info = self._probe.poll()
            if info is None:
                return None

            videos = [
                stream for stream in info["streams"]
                if stream.get("codec_type") == "video"
                and stream.get("width", 0) > 0 and stream.get("height", 0) > 0
                and not stream.get("disposition", {}).get("attached_pic")
            ]
            if not videos:
                raise ValueError("Stream contains no readable video")

            video = max(videos, key=_video_rank)
            audios = (stream for stream in info["streams"] if stream.get("codec_type") == "audio")
            audio = max(audios, key=_audio_rank, default=None)
            self._start(video["index"], audio["index"] if audio is not None else None)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            _LOG.error("Capture preparation failed for %s: %s", self._output.name, error)
            self._result = _FAILED_EXIT
        finally:
            if self._result is not None or self._process is not None:
                self._probe.stop()
                self._probe = None

        return self._result

    def _start(self, video_index, audio_index):
        duration = max(_MIN_DURATION, self._recording["end"] - time.time())
        command = [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-n",
            "-rw_timeout", str(_STREAM_TIMEOUT_US), "-i", self._recording["url"],
            "-t", str(duration), "-map", f"0:{video_index}",
        ]
        if audio_index is not None:
            command.extend(["-map", f"0:{audio_index}"])

        command.extend(["-c", "copy", "-f", MATROSKA, str(self._output)])

        # Preserve partial output and a separate log for every attempt.
        log_file = self._output.with_suffix(self._output.suffix + _LOG_SUFFIX)
        with log_file.open("ab") as log:
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
            )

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
        return Capture(output, self._queue, recording)

    def discard(self, filename):
        self._queue.discard_download(filename)
