"""Mandatory H.264/AAC/MP4 encoding with progress and output validation."""

import logging
import subprocess
import tempfile
from enum import Enum
from os import read, set_blocking
from pathlib import Path

from .domain import (
    ENCODING_INPUT,
    ENCODING_OUTPUT,
    FFMPEG_COMMAND,
    EncoderVariant,
)
from .probe_driver import MediaProbe, check_output, is_faststart, media_duration

_LOG = logging.getLogger(__name__)
_CLEAN_EXIT = 0
_STOP_TIMEOUT = 5
_PROGRESS_READ_BYTES = 65_536
_MICROSECONDS_PER_SECOND = 1_000_000
_PERCENT_MAX = 100
# Hold the initial filter layout when HLS sources switch resolution mid-stream.
_COMMON = [
    "-hide_banner", "-loglevel", "warning", "-nostdin", "-n",
    "-reinit_filter", "0", "-protocol_whitelist", "file",
]
_AUDIO = ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
_MP4 = ["-movflags", "+faststart", "-f", "mp4"]
_VAAPI_DEVICE = "/dev/dri/renderD128"
_VAAPI_ENCODE = ["-c:v", "h264_vaapi", "-qp", "28"]
# Decode on VAAPI too; fall back to software decode when resolution switches mid-stream.
_VAAPI_HARDWARE_DECODE = [
    "-init_hw_device", f"vaapi=va:{_VAAPI_DEVICE}",
    "-filter_hw_device", "va",
    "-hwaccel", "vaapi",
    "-hwaccel_device", "va",
    "-hwaccel_output_format", "vaapi",
]
_CHECK_TIMEOUT = 15


class _DecodeMode(str, Enum):
    HARDWARE = "hardware"
    SOFTWARE = "software"


def encoder_args(variant, decode=_DecodeMode.HARDWARE):
    """Return the fixed variant-specific argument template."""
    mapping = ["-map", "0:v:0", "-map", "0:a:0?"]
    if variant == EncoderVariant.VAAPI:
        if decode == _DecodeMode.HARDWARE:
            return [
                FFMPEG_COMMAND, *_COMMON, *_VAAPI_HARDWARE_DECODE,
                "-i", ENCODING_INPUT, *mapping,
                *_VAAPI_ENCODE, "-vf", "scale_vaapi=format=nv12",
                *_AUDIO, *_MP4, ENCODING_OUTPUT,
            ]
        return [
            FFMPEG_COMMAND, *_COMMON, "-vaapi_device", _VAAPI_DEVICE, "-i", ENCODING_INPUT, *mapping,
            *_VAAPI_ENCODE, "-vf", "format=nv12,hwupload",
            *_AUDIO, *_MP4, ENCODING_OUTPUT,
        ]
    if variant == EncoderVariant.NVIDIA:
        return [
            FFMPEG_COMMAND, *_COMMON, "-i", ENCODING_INPUT, *mapping,
            "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "28", "-pix_fmt", "yuv420p",
            *_AUDIO, *_MP4, ENCODING_OUTPUT,
        ]
    return [
        FFMPEG_COMMAND, *_COMMON, "-i", ENCODING_INPUT, *mapping,
        "-c:v", "libx264", "-preset", "medium", "-crf", "28", "-pix_fmt", "yuv420p",
        *_AUDIO, *_MP4, ENCODING_OUTPUT,
    ]


def check_encoder(variant):
    """Test device access and encoder initialization before starting workers."""
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "check.mp4"
        command = encoder_args(variant, _DecodeMode.SOFTWARE)
        input_index = command.index("-i")
        command[input_index:input_index + 2] = [
            "-f", "lavfi", "-i", "color=s=320x240", "-frames:v", "1",
        ]
        command[-1] = str(output)
        try:
            subprocess.run(command, capture_output=True, check=True, timeout=_CHECK_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(f"{variant.value} encoder cannot initialize: {error}") from None


class EncodingRun:
    """One deterministic encode process; verifies the output before success."""

    def __init__(self, source, output, duration, variant):
        self._source = Path(source)
        self._output = Path(output)
        self._duration = duration
        self._variant = variant
        self._process = None
        self._pipe = None
        self._buffer = b""
        self._elapsed = 0.0
        self._source_info = None
        self._probe = None
        self._log = self._output.with_suffix(self._output.suffix + ".encoding.log")
        self._validation_error = None
        self._decode = _DecodeMode.HARDWARE

    def start(self):
        if self._output.exists():
            raise FileExistsError("Encoded output already exists")
        self._output.unlink(missing_ok=True)
        self._log.unlink(missing_ok=True)
        self._probe = MediaProbe(self._source)

    def spawn(self, input_path, output_path):
        command = [
            input_path if part == ENCODING_INPUT else output_path if part == ENCODING_OUTPUT else part
            for part in encoder_args(self._variant, self._decode)
        ]
        # Insert progress reporting after the binary name.
        command = [command[0], "-progress", "pipe:1", "-nostats", *command[1:]]
        with self._log.open("ab") as log:
            self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
            )
        self._pipe = self._process.stdout
        set_blocking(self._pipe.fileno(), False)

    def poll(self):
        if self._probe is not None:
            info = self._probe.poll()
            if info is None:
                return None
            self._probe = None
            if self._source_info is None:
                self._source_info = info
                self._duration = media_duration(info) or self._duration
                temp = self._output.with_suffix(self._output.suffix + ".encoding")
                self._temp = temp
                self.spawn(str(self._source), str(temp))
                return None
            try:
                check_output(info)
                if not is_faststart(self._temp):
                    raise ValueError("Output is not fast-start MP4")
            except ValueError as error:
                self._validation_error = str(error)
                return False
            return True

        self._read_progress()
        code = self._process.poll()
        if code is None:
            return None
        self._read_progress()
        self._close_pipe()
        self._process = None
        if code != _CLEAN_EXIT:
            if self._fallback():
                return None
            detail = self._log_tail()
            self._validation_error = f"Encoding failed (code {code}){detail}"
            return False
        self._probe = MediaProbe(self._temp)
        return None

    def _fallback(self):
        if self._variant != EncoderVariant.VAAPI or self._decode == _DecodeMode.SOFTWARE:
            return False
        _LOG.warning("VAAPI hardware decode failed; retrying with software decode")
        self._decode = _DecodeMode.SOFTWARE
        Path(self._temp).unlink(missing_ok=True)
        self._elapsed = 0.0
        self._buffer = b""
        self.spawn(str(self._source), str(self._temp))
        return True

    def progress(self):
        if self._probe is not None:
            if self._source_info is None:
                return None
            return None
        if not self._duration:
            return None
        return round(max(0.0, min(_PERCENT_MAX, _PERCENT_MAX * self._elapsed / self._duration)), 1)

    def finish(self):
        """Move validated output into place; caller handles atomic publish."""
        self._temp.replace(self._output)
        self._log.unlink(missing_ok=True)

    def validation_error(self):
        return self._validation_error or "Encoding failed"

    def cleanup(self):
        temp = getattr(self, "_temp", None)
        if temp is not None:
            Path(temp).unlink(missing_ok=True)
        self._log.unlink(missing_ok=True)

    def stop(self):
        if self._probe is not None:
            self._probe.stop()
            self._probe = None
        if self._process is None:
            self._close_pipe()
            return
        try:
            self._process.terminate()
            try:
                self._process.wait(timeout=_STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        finally:
            self._process = None
            self._close_pipe()

    def _read_progress(self):
        if self._pipe is None:
            return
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

    def _log_tail(self):
        try:
            text = self._log.read_text(errors="replace")[-1000:].strip()
        except OSError:
            return ""
        return f": {text.splitlines()[-1]}" if text else ""
