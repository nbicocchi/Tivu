"""FFprobe helpers and strict browser-compatible output validation."""

import json
import math
import subprocess
import tempfile
import time
from os import SEEK_END
from pathlib import Path

from .domain import FFPROBE_COMMAND

_CLEAN_EXIT = 0
_PROBE_TIMEOUT = 15
_PROBE_POLL_SECONDS = 0.2
_ERROR_TAIL_BYTES = 4096
_REQUIRED_VIDEO_CODEC = "h264"
_REQUIRED_PIXEL_FORMAT = "yuv420p"
_REQUIRED_AUDIO_CODEC = "aac"
_REQUIRED_FORMAT = "mov,mp4,m4a,3gp,3g2,mj2"
STREAM_PROTOCOLS = "http,https,tcp,tls,crypto"


class ProbeFailed(RuntimeError):
    """FFprobe ran but rejected the input."""


class InvalidVideo(ValueError):
    """The probe completed and rejected the video."""


def verify_video(path, stop):
    """Validate that a capture contains a usable video stream."""
    probe = MediaProbe(path)
    try:
        while not stop.is_set():
            info = probe.poll()
            if info is not None:
                check_capture(info)
                return True
            stop.wait(_PROBE_POLL_SECONDS)
    except (ProbeFailed, ValueError, KeyError, TypeError) as error:
        raise InvalidVideo(str(error)) from error
    finally:
        probe.stop()
    return False


def _videos(info):
    return [
        stream for stream in info.get("streams", [])
        if stream.get("codec_type") == "video"
        and not stream.get("disposition", {}).get("attached_pic")
    ]


def _audios(info):
    return [stream for stream in info.get("streams", []) if stream.get("codec_type") == "audio"]


def check_capture(info):
    videos = _videos(info)
    if not videos or not any(
        stream.get("width") and stream.get("height") for stream in videos
    ):
        raise ValueError("Recording contains no readable video")
    if media_duration(info) <= 0:
        raise ValueError("Recording has no playable duration")


def check_output(info):
    """Enforce the mandatory H.264/AAC/MP4 8-bit 4:2:0 contract."""
    fmt = info.get("format", {})
    names = str(fmt.get("format_name", ""))
    if "mp4" not in names.split(","):
        raise ValueError("Output container is not MP4")
    videos = _videos(info)
    if not videos:
        raise ValueError("Output has no video stream")
    video = videos[0]
    if video.get("codec_name") != _REQUIRED_VIDEO_CODEC:
        raise ValueError("Output video is not H.264")
    if video.get("pix_fmt") != _REQUIRED_PIXEL_FORMAT:
        raise ValueError("Output video is not 8-bit 4:2:0")
    if not video.get("width") or not video.get("height"):
        raise ValueError("Output has invalid dimensions")
    audios = _audios(info)
    for audio in audios:
        if audio.get("codec_name") != _REQUIRED_AUDIO_CODEC:
            raise ValueError("Output audio is not AAC")
    if media_duration(info) <= 0:
        raise ValueError("Output has no playable duration")


def is_faststart(path):
    """MP4 fast-start puts the moov atom before mdat."""
    try:
        with Path(path).open("rb") as stream:
            offset = 0
            size = Path(path).stat().st_size
            while offset + 8 <= size:
                stream.seek(offset)
                header = stream.read(16)
                if len(header) < 8:
                    return False
                box_size = int.from_bytes(header[:4], "big")
                kind = header[4:8]
                if box_size == 1:
                    if len(header) < 16:
                        return False
                    box_size = int.from_bytes(header[8:16], "big")
                if box_size < 8:
                    return False
                if kind == b"moov":
                    return True
                if kind == b"mdat":
                    return False
                offset += box_size
            return False
    except OSError:
        return False


def media_duration(info):
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return 0
    return duration if math.isfinite(duration) and duration > 0 else 0


def probe_once(path):
    """Run FFprobe synchronously with a bounded timeout."""
    probe = MediaProbe(path)
    try:
        deadline = time.monotonic() + _PROBE_TIMEOUT + 1
        while time.monotonic() < deadline:
            info = probe.poll()
            if info is not None:
                return info
            time.sleep(0.02)
    finally:
        probe.stop()
    raise ProbeFailed("FFprobe timed out")


class MediaProbe:
    def __init__(self, path):
        self._output = tempfile.TemporaryFile()
        self._error = tempfile.TemporaryFile()
        self._process = None
        self._deadline = time.monotonic() + _PROBE_TIMEOUT
        location = str(path)
        protocols = STREAM_PROTOCOLS if location.startswith(("http://", "https://")) else "file"
        try:
            self._process = subprocess.Popen(
                [
                    FFPROBE_COMMAND, "-v", "error", "-show_streams", "-show_format",
                    "-of", "json", "-protocol_whitelist", protocols, location,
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
