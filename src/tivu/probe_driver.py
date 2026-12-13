"""Pollable FFprobe metadata without blocking capture scheduling."""

import json
import subprocess
import tempfile
import time
from os import SEEK_END

from .domain import FFPROBE_COMMAND

_CLEAN_EXIT = 0
_PROBE_TIMEOUT = 15
_ERROR_TAIL_BYTES = 4096


class MediaProbe:
    def __init__(self, path, entries=None):
        self._output = tempfile.TemporaryFile()
        self._error = tempfile.TemporaryFile()
        self._process = None
        self._deadline = time.monotonic() + _PROBE_TIMEOUT
        fields = ["-show_streams", "-show_format"]

        if entries is not None:
            fields = ["-show_entries", entries]

        try:
            self._process = subprocess.Popen(
                [FFPROBE_COMMAND, "-v", "error", *fields, "-of", "json", str(path)],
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
                raise RuntimeError(f"FFprobe failed ({code}): {detail}")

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
