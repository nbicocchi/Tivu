"""Shared recording states and limits."""

from enum import Enum


class Status(str, Enum):
    SCHEDULED = "scheduled"
    RECORDING = "recording"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"
    CANCELLED = "cancelled"
    MISSED = "missed"


class EncodingPhase(str, Enum):
    ENCODING = "encoding"
    VERIFYING = "verifying"


PERCENT_MAX = 100


FFMPEG_COMMAND = "ffmpeg"
FFPROBE_COMMAND = "ffprobe"
CAPTURE_EXTENSION = ".mkv"
MATROSKA = "matroska"
ENCODING_INPUT = "{input}"
ENCODING_OUTPUT = "{output}"
DEFAULT_ENCODING = {
    "enabled": False,
    "command": [
        FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-nostdin", "-n",
        "-i", ENCODING_INPUT, "-map", "0:v", "-map", "0:a?",
        "-c:v", "libx264", "-crf", "26", "-c:a", "copy", "-fps_mode", "passthrough",
        "-f", MATROSKA, ENCODING_OUTPUT,
    ],
}


class RecordingFolder(str, Enum):
    DOWNLOADING = "downloading"
    TO_VERIFY = "to_verify"
    TO_ENCODE = "to_encode"
    LIBRARY = ""


class Source(str, Enum):
    CHANNELS = "channels"
    EPG = "epg"


class ChannelState(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


class RecordingMode(str, Enum):
    ONCE = "once"
    SERIES = "series"


class StopAction(str, Enum):
    DISCARD = "discard"
    KEEP = "keep"


class RecordingOrigin(str, Enum):
    MANUAL = "manual"
    AI = "ai"


class RecordingGroup(str, Enum):
    RECURRING = "series"
    MANUAL = "scheduled"
    AI = "ai-scheduled"


class PlaylistKind(str, Enum):
    LIVE = "live"
    FILE = "file"


class LlmDriverType(str, Enum):
    OPENAI = "openai"
    COMPATIBLE = "openai-compatible"


MAX_NAME_LENGTH = 250
SECONDS_PER_MINUTE = 60
HTTP_SCHEMES = ("http", "https")
DEFAULT_SERVER_HOST = "127.0.0.1"
LOCALHOST = "localhost"
FILES_ENDPOINT = "/api/files"
LOOPBACK_HOSTS = (DEFAULT_SERVER_HOST, LOCALHOST, "::1")
BYTES_PER_GB = 1_000_000_000
DEFAULT_MAX_GB = 100
STORAGE_HIGH_WATER = 0.9
STORAGE_LOW_WATER = 0.8


def server_url(host, port):
    address = f"[{host}]" if ":" in host else host
    return f"http://{address}:{port}"
