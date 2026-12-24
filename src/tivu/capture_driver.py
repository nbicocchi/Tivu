"""FFmpeg live capture into a temporary staging file."""

import logging
import subprocess
import time
from pathlib import Path

from .domain import FFMPEG_COMMAND
from .hls_driver import HLS_FALLBACK, HlsCollector
from .probe_driver import STREAM_PROTOCOLS, MediaProbe

_LOG = logging.getLogger(__name__)
_STREAM_TIMEOUT_US = 15_000_000
_STOP_TIMEOUT = 10
_MIN_DURATION = 1
_CLEAN_EXIT = 0
_ERROR_TAIL_BYTES = 4096


def _metadata_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _video_rank(stream):
    tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
    bitrate = _metadata_int(tags.get("variant_bitrate") or stream.get("bit_rate"))
    return stream["width"] * stream["height"], bitrate


def _audio_rank(stream):
    return (
        _metadata_int(stream.get("channels")),
        _metadata_int(stream.get("bit_rate")),
        _metadata_int(stream.get("sample_rate")),
    )


def _type_ordinal(streams, selected, codec_type):
    """Map global stream index to the codec-relative index FFmpeg maps by."""
    index = selected["index"]
    return sum(
        1 for stream in streams
        if stream.get("codec_type") == codec_type and stream.get("index", 0) < index
    )


class Capture:
    """One live capture process with polled completion and cancellation."""

    def __init__(self, output, url, recording):
        self._process = None
        self._output = Path(output)
        self._url = url
        self._recording = recording
        self._reason = None
        self._stop_time = None
        self._result = None
        self._probe = MediaProbe(url)
        self._hls = False
        self._collector = None
        self._video_ordinal = 0
        self._audio_ordinal = None

    @property
    def reason(self):
        return self._reason

    def stop(self, reason):
        if self._reason:
            return
        self._reason = reason
        self._stop_time = time.monotonic()
        if self._probe is not None:
            self._probe.stop()
            self._probe = None
            self._result = 1
            return
        if self._collector is not None:
            if reason in ("stopped", "shutdown"):
                self._collector.abort()
            else:
                self._collector.finish()
            return
        if self._process is None:
            return
        if reason in ("stopped", "shutdown"):
            self._process.kill()
            self._process.wait()
            return
        try:
            self._process.stdin.write(b"q\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            pass

    def poll(self):
        if self._result is not None:
            return self._result
        if self._probe is not None:
            return self._prepare()
        if self._collector is not None:
            code = self._collector.poll()
            if code is None:
                return None
            if code == HLS_FALLBACK:
                self._collector = None
                try:
                    self._start(self._video_ordinal, self._audio_ordinal)
                except OSError as error:
                    _LOG.error("Capture fallback failed: %s", error)
                    self._result = 1
                    return self._result
                if self._reason == "completed":
                    try:
                        self._process.stdin.write(b"q\n")
                        self._process.stdin.flush()
                    except (OSError, ValueError):
                        pass
                elif self._reason in ("stopped", "shutdown"):
                    self._process.kill()
                    self._process.wait()
                return None
            self._result = code
            return code
        if self._stop_time and time.monotonic() - self._stop_time > _STOP_TIMEOUT:
            self._process.kill()
        code = self._process.poll()
        if code is None:
            return None
        try:
            self._process.stdin.close()
        except OSError:
            pass
        if code != _CLEAN_EXIT and not self._reason:
            self._log_failure(code)
        self._result = code
        return code

    def _prepare(self):
        try:
            info = self._probe.poll()
            if info is None:
                return None
            videos = [
                stream for stream in info.get("streams", [])
                if stream.get("codec_type") == "video"
                and stream.get("width", 0) > 0 and stream.get("height", 0) > 0
                and not stream.get("disposition", {}).get("attached_pic")
            ]
            if not videos:
                raise ValueError("Stream contains no readable video")
            video = max(videos, key=_video_rank)
            audios = (s for s in info.get("streams", []) if s.get("codec_type") == "audio")
            audio = max(audios, key=_audio_rank, default=None)
            streams = info.get("streams", [])
            video_ordinal = _type_ordinal(streams, video, "video")
            audio_ordinal = (
                _type_ordinal(streams, audio, "audio") if audio is not None else None
            )
            self._hls = "hls" in str(info.get("format", {}).get("format_name", ""))
            self._video_ordinal = video_ordinal
            self._audio_ordinal = audio_ordinal
            if self._hls:
                self._collector = HlsCollector(self._output, self._url, self._recording)
                self._collector.start()
            else:
                self._start(video_ordinal, audio_ordinal)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            _LOG.error("Capture preparation failed: %s", error)
            self._result = 1
        finally:
            if (
                self._result is not None or self._process is not None
                or self._collector is not None
            ):
                self._probe.stop()
                self._probe = None
        return self._result

    def _start(self, video_ordinal, audio_ordinal):
        duration = max(_MIN_DURATION, self._recording["end"] - time.time())
        command = [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-n",
            "-rw_timeout", str(_STREAM_TIMEOUT_US), "-protocol_whitelist", STREAM_PROTOCOLS,
        ]
        if self._hls:
            # Reuse streams when Pluto ad breaks change PMT/PIDs mid-run.
            command.extend(["-seg_format_options", "merge_pmt_versions=1"])
        command.extend([
            "-i", self._url,
            "-t", str(duration), "-map", f"0:v:{video_ordinal}",
        ])
        if audio_ordinal is not None:
            command.extend(["-map", f"0:a:{audio_ordinal}"])
        command.extend(["-c", "copy", "-f", "matroska", str(self._output)])
        log_file = self._output.with_suffix(self._output.suffix + ".log")
        with log_file.open("ab") as log:
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
            )

    def complete(self):
        if self._output.stat().st_size == 0:
            raise ValueError("FFmpeg produced no recording data")

    def _log_failure(self, code):
        path = self._output.with_suffix(self._output.suffix + ".log")
        try:
            with path.open("rb") as log:
                log.seek(max(0, path.stat().st_size - _ERROR_TAIL_BYTES))
                lines = log.read(_ERROR_TAIL_BYTES).decode(errors="replace").strip().splitlines()
        except OSError:
            lines = []
        _LOG.error("FFmpeg capture failed (code %s): %s", code, lines[-1] if lines else "no diagnostic")


class CaptureDriver:
    """Owns staging filenames and capture process creation."""

    def __init__(self, staging_directory):
        self._directory = Path(staging_directory).resolve()
        self._directory.mkdir(parents=True, exist_ok=True)

    def path(self, filename):
        path = (self._directory / filename).resolve()
        if path.parent != self._directory or Path(filename).name != filename:
            raise PermissionError("Capture file is outside staging")
        return path

    def start(self, filename, url, recording):
        return Capture(self.path(filename), url, recording)

    def discard(self, filename):
        if not filename:
            return
        for suffix in ("", ".log", ".mkv.log"):
            try:
                self.path(filename + suffix).unlink(missing_ok=True)
            except OSError:
                pass
