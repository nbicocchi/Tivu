"""Stream scaled grayscale frames from FFmpeg for fingerprinting."""

import subprocess
import tempfile
from pathlib import Path

from .domain import FFMPEG_COMMAND
from .phash import FRAME_SIZE, HASH_BYTES

ANALYSIS_SECONDS = 25 * 60
FRAME_RATE = 1
_THREAD_LIMIT = 2
_ERROR_TAIL_BYTES = 4096
_STOP_TIMEOUT = 5


class ExtractionError(RuntimeError):
    """FFmpeg failed to produce frames for a recording."""


def _command(path, seconds):
    return [
        FFMPEG_COMMAND, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-threads", str(_THREAD_LIMIT),
        "-i", str(path), "-t", str(seconds),
        "-an", "-sn", "-dn",
        "-vf", f"fps={FRAME_RATE},scale={FRAME_SIZE}:{FRAME_SIZE}:flags=area,format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]


def iter_frames(path, seconds=ANALYSIS_SECONDS):
    if not Path(path).is_file():
        raise ExtractionError(f"Video file not found: {path}")

    with tempfile.TemporaryFile() as error_stream:
        process = subprocess.Popen(
            _command(path, seconds), stdout=subprocess.PIPE, stderr=error_stream,
        )
        index = 0
        try:
            while True:
                data = process.stdout.read(HASH_BYTES)
                if not data:
                    break
                if len(data) != HASH_BYTES:
                    raise ExtractionError("FFmpeg returned a truncated frame")
                yield index, data
                index += 1

            error_stream.seek(0, 2)
            size = error_stream.tell()
            error_stream.seek(max(0, size - _ERROR_TAIL_BYTES))
            error = error_stream.read(_ERROR_TAIL_BYTES)
            code = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=_STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdout.close()

    if code != 0:
        lines = error.decode("utf-8", errors="replace").strip().splitlines()
        message = lines[-1] if lines else f"FFmpeg exited with code {code}"
        raise ExtractionError(message)
