"""Pollable FFprobe metadata without blocking capture scheduling."""

import json
import math
import subprocess
import tempfile
import time
from os import SEEK_END

from .domain import FFPROBE_COMMAND

_CLEAN_EXIT = 0
_PROBE_TIMEOUT = 15
_PROBE_POLL_SECONDS = 0.2
_ERROR_TAIL_BYTES = 4096


class ProbeFailed(RuntimeError):
    """FFprobe ran but rejected the input."""


class InvalidVideo(ValueError):
    """The probe completed and rejected the video."""


def verify_video(path, stop):
    probe = MediaProbe(path)

    try:
        while not stop.is_set():
            info = probe.poll()
            if info is not None:
                check_video(info)
                return True

            stop.wait(_PROBE_POLL_SECONDS)
    except (ProbeFailed, ValueError, KeyError, TypeError) as error:
        raise InvalidVideo(str(error)) from error
    finally:
        probe.stop()

    return False


def check_video(info):
    videos = [stream for stream in info["streams"] if stream.get("codec_type") == "video"]

    if not videos or any(not stream.get("width") or not stream.get("height") for stream in videos):
        raise ValueError("Recording contains no readable video")


def media_duration(info):
    # Optional metadata for progress, never a validity check.
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return 0

    return duration if math.isfinite(duration) and duration > 0 else 0


class MediaProbe:
    def __init__(self, path):
        self._output = tempfile.TemporaryFile()
        self._error = tempfile.TemporaryFile()
        self._process = None
        self._deadline = time.monotonic() + _PROBE_TIMEOUT

        try:
            self._process = subprocess.Popen(
                [
                    FFPROBE_COMMAND, "-v", "error", "-show_streams", "-show_format",
                    "-of", "json", str(path),
                ],
                stdin=subprocess.DEVNULL, stdout=self._output, stderr=self._error,
            )
        except OSError:
            self.stop()
            raise

    def poll(self):
        code = self._process.poll()

        if code is None and time.monotonic() < self._deadline:
            return None

        try:
            if code is None:
                raise RuntimeError("FFprobe timed out")

            if code != _CLEAN_EXIT:
                self._error.seek(0, SEEK_END)
                self._error.seek(max(0, self._error.tell() - _ERROR_TAIL_BYTES))
                detail = self._error.read().decode("utf-8", errors="replace").strip()
                if code < _CLEAN_EXIT:
                    raise RuntimeError(f"FFprobe was terminated ({code}): {detail}")

                raise ProbeFailed(f"FFprobe failed ({code}): {detail}")

            self._output.seek(0)
            info = json.load(self._output)

            if not isinstance(info, dict):
                raise ValueError("FFprobe returned invalid metadata")

            return info
        finally:
            self.stop()

    def stop(self):
        if self._process is not None and self._process.poll() is None:
            self._process.kill()
            self._process.wait()

        self._process = None
        self._output.close()
        self._error.close()
