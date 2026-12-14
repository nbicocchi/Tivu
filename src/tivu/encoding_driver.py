"""FFmpeg encoding and verified, crash-safe output publication."""

import logging
import subprocess
from fractions import Fraction
from os import SEEK_END, read, set_blocking
from pathlib import Path
from signal import Signals

from .domain import (
    FFMPEG_COMMAND,
    MATROSKA,
    PERCENT_MAX,
    EncodingPhase,
)
from .probe_driver import MediaProbe, check_video, media_duration

_CLEAN_EXIT = 0
_STOP_TIMEOUT = 5
_TEMP_SUFFIX = ".encoding"
_LOG_SUFFIX = ".encoding.log"
_PROGRESSIVE_FIELDS = {"progressive", "unknown"}
_ERROR_TAIL_BYTES = 4096
_PROGRESS_READ_BYTES = 65_536
_MICROSECONDS_PER_SECOND = 1_000_000
_PROGRESS_TARGET = "pipe:1"
_LOG = logging.getLogger(__name__)


def _process_error(command, code, detail):
    status = str(code)

    if code < _CLEAN_EXIT:
        status += f", {Signals(-code).name}"

    detail = detail[-_ERROR_TAIL_BYTES:].decode("utf-8", errors="replace").strip()
    return RuntimeError(f"{command} failed ({status}): {detail}")


class EncodingDriver:
    def __init__(self, directory, *, library):
        self._directory = Path(directory).resolve()
        self._library = Path(library).resolve()
        self._process = None
        self._source_info = None
        self._pipe = None
        self._buffer = b""
        self._elapsed = 0
        self._probe = None

    def _path(self, name, directory=None):
        directory = self._directory if directory is None else directory
        path = directory / name

        if Path(name).name != name or path.is_symlink() or path.resolve().parent != directory:
            raise PermissionError("Encoding file is outside the recording folder")

        return path

    def _output(self, source):
        return self._path(source, self._library)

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
        if self._probe is not None:
            return {"phase": EncodingPhase.VERIFYING, "progress": None}

        percent = None

        duration = media_duration(self._source_info)
        if duration:
            percent = round(max(0, min(PERCENT_MAX, PERCENT_MAX * self._elapsed / duration)), 1)

        return {"phase": EncodingPhase.ENCODING, "progress": percent}

    def start(self, job):
        source = job["source"]
        path = self._path(source)

        if self._output(source).exists():
            raise FileExistsError("Encoded output already exists")

        self.discard(source)
        self._path(source + _LOG_SUFFIX).unlink(missing_ok=True)
        self._source_info = None
        self._probe = MediaProbe(path)

    def _encode(self, job):
        source = job["source"]
        path = self._path(source)
        videos = self._streams(self._source_info, "video")

        if not videos:
            raise ValueError("Recording contains no video")

        # Refuse unsupported interlacing rather than silently changing scan type.
        if any(video.get("field_order", "unknown") not in _PROGRESSIVE_FIELDS for video in videos):
            raise ValueError("Interlaced encoding is not supported")

        encoder = job["encoder"]
        quality = str(job["quality"])
        options = ["-crf", quality]

        if encoder.endswith("_nvenc"):
            options = ["-rc", "vbr", "-cq", quality, "-b:v", "0"]

        self._spawn(source, [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-nostdin", "-n",
            "-i", str(path), "-map", "0:v", "-map", "0:a?",
            "-c:v", encoder, *options, "-c:a", "copy", "-fps_mode", "passthrough",
            "-f", MATROSKA, str(self._path(source + _TEMP_SUFFIX)),
        ])
        _LOG.info("FFmpeg encoding started: source=%s encoder=%s quality=%s", source, encoder, quality)

    def _streams(self, info, kind):
        return [stream for stream in info["streams"] if stream["codec_type"] == kind]

    def _check_metadata(self, output):
        check_video(output)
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

    def poll(self, job):
        if self._probe is not None:
            info = self._probe.poll()

            if info is None:
                return None

            self._probe = None

            if self._source_info is not None:
                self._check_metadata(info)
                return True

            self._source_info = info
            self._encode(job)
            return None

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
                detail = log.read()

            raise _process_error("FFmpeg encoding", code, detail)

        source = job["source"]
        _LOG.info("Encoded video verification started: source=%s", source)
        self._probe = MediaProbe(self._path(source + _TEMP_SUFFIX))
        return None

    def publish(self, source):
        original = self._path(source)
        temporary = self._path(source + _TEMP_SUFFIX)
        output = self._output(source)

        # A retry can finish cleanup after the output link is created.
        if not output.exists():
            output.hardlink_to(temporary)
        elif original.exists() and (not temporary.exists() or not output.samefile(temporary)):
            raise FileExistsError(f"Cannot verify existing encoded output: {output.name}")

        original.unlink(missing_ok=True)
        self._path(source + ".log").unlink(missing_ok=True)
        self._path(source + _LOG_SUFFIX).unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)

    def discard(self, source):
        # Remove partial media but retain diagnostics until the next attempt.
        self._path(source + _TEMP_SUFFIX).unlink(missing_ok=True)

    def clean_orphans(self):
        # A published video may outlive cleanup of its encoding sidecars.
        for suffix in (_TEMP_SUFFIX, _LOG_SUFFIX):
            for path in self._directory.glob(f"*{suffix}"):
                name = path.name.removesuffix(suffix)
                if path.is_file() and not path.is_symlink() and not self._path(name).exists():
                    path.unlink(missing_ok=True)

    def reject(self, source):
        # Remove the queue entry last so failed cleanup can be retried.
        paths = [self._path(source + suffix) for suffix in (_TEMP_SUFFIX, ".log", _LOG_SUFFIX, "")]
        for path in paths:
            path.unlink(missing_ok=True)

    def stop(self):
        if self._probe is not None:
            self._probe.stop()
            self._probe = None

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
