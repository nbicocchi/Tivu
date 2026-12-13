"""FFmpeg encoding and verified, crash-safe output publication."""

import json
import math
import subprocess
from fractions import Fraction
from os import SEEK_END, read, set_blocking
from pathlib import Path

from .domain import (
    ENCODED_SUFFIX,
    FFMPEG_COMMAND,
    FFPROBE_COMMAND,
    PERCENT_MAX,
    EncodingPhase,
)

_CLEAN_EXIT = 0
_PROBE_TIMEOUT = 15
_STOP_TIMEOUT = 5
_DURATION_TOLERANCE = 2
_DURATION_RATIO = 0.01
_TEMP_SUFFIX = ".encoding"
_LOG_SUFFIX = ".encoding.log"
_PROGRESSIVE_FIELDS = {"progressive", "unknown"}
_ERROR_TAIL_BYTES = 4096
_PROGRESS_READ_BYTES = 65_536
_MICROSECONDS_PER_SECOND = 1_000_000
_PROGRESS_TARGET = "pipe:1"


class EncodingDriver:
    def __init__(self, directory):
        self._directory = Path(directory).resolve()
        self._process = None
        self._source_info = None
        self._verifying = False
        self._pipe = None
        self._buffer = b""
        self._elapsed = 0

    def _path(self, name):
        path = self._directory / name

        if Path(name).name != name or path.is_symlink() or path.resolve().parent != self._directory:
            raise PermissionError("Encoding file is outside the recording folder")

        return path

    def _probe(self, path):
        result = subprocess.run(
            [FFPROBE_COMMAND, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=_PROBE_TIMEOUT,
        )
        return json.loads(result.stdout)

    def _spawn(self, source, command):
        self._elapsed = 0
        self._buffer = b""

        with self._path(source + _LOG_SUFFIX).open("ab") as log:
            self._process = subprocess.Popen(
                [*command[:1], "-progress", _PROGRESS_TARGET, "-nostats", *command[1:]],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
            )

        self._pipe = self._process.stdout
        set_blocking(self._pipe.fileno(), False)

    def _read_progress(self):
        if self._pipe is None:
            return

        # Drain FFmpeg's pipe without delaying capture scheduling or HTTP requests.
        while True:
            try:
                data = read(self._pipe.fileno(), _PROGRESS_READ_BYTES)
            except BlockingIOError:
                return

            if not data:
                return

            lines = (self._buffer + data).split(b"\n")
            self._buffer = lines.pop()

            for line in lines:
                key, _, value = line.partition(b"=")

                if key != b"out_time_us":
                    continue

                try:
                    self._elapsed = int(value) / _MICROSECONDS_PER_SECOND
                except ValueError:
                    continue

    def _close_pipe(self):
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = None

    def progress(self):
        percent = None

        try:
            duration = float(self._source_info["format"]["duration"])
        except (KeyError, TypeError, ValueError):
            duration = 0

        if math.isfinite(duration) and duration > 0:
            percent = round(max(0, min(PERCENT_MAX, PERCENT_MAX * self._elapsed / duration)), 1)

        return {
            "phase": EncodingPhase.VERIFYING if self._verifying else EncodingPhase.ENCODING,
            "progress": percent,
        }

    def start(self, job):
        source = job["source"]
        path = self._path(source)

        if self._path(source + ENCODED_SUFFIX).exists():
            raise FileExistsError("Encoded output already exists")

        self.discard(source)
        self._source_info = self._probe(path)
        videos = self._streams(self._source_info, "video")

        if not videos:
            raise ValueError("Recording contains no video")

        # Refuse unsupported interlacing rather than silently changing scan type.
        if any(video.get("field_order", "unknown") not in _PROGRESSIVE_FIELDS for video in videos):
            raise ValueError("Interlaced encoding is not supported; original retained")

        encoder = job["encoder"]
        quality = str(job["quality"])
        options = ["-crf", quality]

        if encoder.endswith("_nvenc"):
            options = ["-rc", "vbr", "-cq", quality, "-b:v", "0"]

        self._verifying = False
        self._spawn(source, [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-nostdin", "-n",
            "-i", str(path), "-map", "0:v", "-map", "0:a?",
            "-c:v", encoder, *options, "-c:a", "copy", "-fps_mode", "passthrough",
            "-f", "matroska", str(self._path(source + _TEMP_SUFFIX)),
        ])

    def _streams(self, info, kind):
        return [stream for stream in info["streams"] if stream["codec_type"] == kind]

    def _check_metadata(self, source):
        output = self._probe(self._path(source + _TEMP_SUFFIX))
        original = self._source_info

        for kind in ("video", "audio"):
            before = self._streams(original, kind)
            after = self._streams(output, kind)

            if len(before) != len(after):
                raise ValueError("Encoded stream count changed")

            for first, second in zip(before, after):
                keys = ("width", "height") if kind == "video" else (
                    "codec_name", "sample_rate", "channels",
                )

                if any(first.get(key) != second.get(key) for key in keys):
                    raise ValueError("Encoded stream properties changed")

                if kind == "video":
                    fps = Fraction(first["avg_frame_rate"])
                    encoded_fps = Fraction(second["avg_frame_rate"])

                    if fps != encoded_fps:
                        raise ValueError("Encoded frame rate changed")

        before = float(original["format"]["duration"])
        after = float(output["format"]["duration"])
        tolerance = max(_DURATION_TOLERANCE, before * _DURATION_RATIO)

        if not all(map(math.isfinite, (before, after))) or before <= 0 or abs(before - after) > tolerance:
            raise ValueError("Encoded duration changed")

    def poll(self, job):
        self._read_progress()
        code = self._process.poll()

        if code is None:
            return None

        self._read_progress()
        self._close_pipe()
        self._process = None

        if code != _CLEAN_EXIT:
            with self._path(job["source"] + _LOG_SUFFIX).open("rb") as log:
                log.seek(0, SEEK_END)
                log.seek(max(0, log.tell() - _ERROR_TAIL_BYTES))
                detail = log.read().decode("utf-8", errors="replace").strip()

            raise RuntimeError(f"FFmpeg encoding/verification failed ({code}): {detail}")

        if self._verifying:
            return True

        source = job["source"]
        self._check_metadata(source)
        self._verifying = True
        # Decode every output stream before publishing and deleting the original.
        self._spawn(source, [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
            "-i", str(self._path(source + _TEMP_SUFFIX)), "-map", "0:v", "-map", "0:a?",
            "-f", "null", "-",
        ])
        return None

    def publish(self, source):
        temporary = self._path(source + _TEMP_SUFFIX)
        output = self._path(source + ENCODED_SUFFIX)

        # Persisted READY jobs can resume publication and either unlink after a crash.
        if not output.exists():
            output.hardlink_to(temporary)

        temporary.unlink(missing_ok=True)
        self._path(source).unlink(missing_ok=True)
        self._path(source + ".log").unlink(missing_ok=True)
        self._path(source + _LOG_SUFFIX).unlink(missing_ok=True)

    def discard(self, source):
        self._path(source + _TEMP_SUFFIX).unlink(missing_ok=True)
        self._path(source + _LOG_SUFFIX).unlink(missing_ok=True)

    def stop(self):
        if self._process is None:
            self._close_pipe()
            return

        self._process.terminate()

        try:
            self._process.wait(timeout=_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

        self._process = None
        self._close_pipe()
