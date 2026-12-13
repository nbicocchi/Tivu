"""Shared recording states and limits."""

from enum import Enum
from pathlib import Path


class Status(str, Enum):
    SCHEDULED = "scheduled"
    RECORDING = "recording"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"
    CANCELLED = "cancelled"
    MISSED = "missed"


class EncodingState(str, Enum):
    PENDING = "pending"
    ENCODING = "encoding"
    READY = "ready"
    CANCELLED = "cancelled"


class EncodingPhase(str, Enum):
    PENDING = "pending"
    ENCODING = "encoding"
    VERIFYING = "verifying"
    READY = "ready"
    PAUSED = "paused"
    CANCELLING = "cancelling"


PERCENT_MAX = 100


VIDEO_QUALITY_LIMITS = {
    "libx264": 51, "libx265": 51, "libsvtav1": 63,
    "h264_nvenc": 51, "hevc_nvenc": 51, "av1_nvenc": 51,
}
DEFAULT_ENCODING = {"enabled": False, "encoder": "libx264", "quality": 26}
FFMPEG_COMMAND = "ffmpeg"
FFPROBE_COMMAND = "ffprobe"
ENCODED_SUFFIX = ".encoded.mkv"
PART_MARK = "_part"
COMPLETE_MARK = "_complete"
ENCODED_MARK = "_complete_encoded"
CAPTURE_SUFFIXES = (".ts", ".mkv")


def capture_stamp(stem, mark):
    if not stem.endswith(mark):
        return None

    _, separator, stamp = stem.removesuffix(mark).rpartition("_")
    return int(stamp) if separator and stamp.isascii() and stamp.isdecimal() else None


def encoded_name(source):
    stem = Path(source).stem
    if stem.endswith(COMPLETE_MARK):
        return stem.removesuffix(COMPLETE_MARK) + ENCODED_MARK + ".mkv"

    return source + ENCODED_SUFFIX


class Source(str, Enum):
    CHANNELS = "channels"
    EPG = "epg"


class ChannelState(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


class RecordingMode(str, Enum):
    ONCE = "once"
    SERIES = "series"


class RecordingOrigin(str, Enum):
    MANUAL = "manual"
    AI = "ai"


class RecordingGroup(str, Enum):
    RECURRING = "series"
    MANUAL = "scheduled"
    AI = "ai-scheduled"


class LlmDriverType(str, Enum):
    OPENAI = "openai"
    COMPATIBLE = "openai-compatible"


MAX_NAME_LENGTH = 250
SECONDS_PER_MINUTE = 60
HTTP_SCHEMES = ("http", "https")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
BYTES_PER_GB = 1_000_000_000
DEFAULT_MAX_GB = 100
STORAGE_HIGH_WATER = 0.9
STORAGE_LOW_WATER = 0.8
