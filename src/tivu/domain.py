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


class Source(str, Enum):
    CHANNELS = "channels"
    EPG = "epg"


class RefreshMode(Enum):
    DELAYED = "delayed"
    IMMEDIATE = "immediate"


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
