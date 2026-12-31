"""Shared enums, constants and pure helpers."""

from enum import Enum

BYTES_PER_GB = 1_000_000_000
DEFAULT_MAX_GB = 100
DEFAULT_MAX_PARALLEL = 4
DEFAULT_PADDING_SECONDS = 120
DEFAULT_SERVER_HOST = "127.0.0.1"
LOCALHOST = "localhost"
HTTP_SCHEMES = ("http", "https")
FFMPEG_COMMAND = "ffmpeg"
FFPROBE_COMMAND = "ffprobe"
ENCODING_INPUT = "{input}"
ENCODING_OUTPUT = "{output}"
STORAGE_HIGH_WATER = 0.9
STORAGE_LOW_WATER = 0.8
ACTIVITY_RETENTION_SECONDS = 2 * 24 * 60 * 60
DEDUPE_RUN_HOUR = 6
MAX_QUERY_LENGTH = 600


class Conflict(RuntimeError):
    """Operation conflicts with active use or another state change."""


class JobKind(str, Enum):
    """Kind of row stored in the shared jobs table."""

    RECORDING = "recording"
    DEDUPE = "dedupe"


class DedupeStage(str, Enum):
    """Non-terminal stages of a duplicate cleanup run."""

    FINGERPRINTING = "fingerprinting"
    COMPARING = "comparing"


class AiUnavailable(RuntimeError):
    """Optional AI provider is unavailable or its settings are incomplete."""


class Toggle(str, Enum):
    """Named on/off state for function parameters."""

    OFF = "off"
    ON = "on"


class Status(str, Enum):
    """Scheduling state of a recording job."""

    SCHEDULED = "scheduled"
    RECORDING = "recording"
    VERIFYING = "verifying"
    ENCODING = "encoding"
    ENRICHING = "enriching"
    READY = "ready"
    FAILED = "failed"


ACTIVE_STAGES = (
    Status.RECORDING, Status.VERIFYING, Status.ENCODING, Status.ENRICHING,
)
STOPPABLE_STAGES = (Status.RECORDING, Status.ENCODING)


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
    INTEREST = "interest"


class EncoderVariant(str, Enum):
    CPU = "cpu"
    VAAPI = "vaapi"
    NVIDIA = "nvidia"


class StoppedReason(str, Enum):
    RECORDING = "Recording stopped by user."
    ENCODING = "Encoding stopped by user."


STAGE_LABELS = {
    Status.SCHEDULED: "Scheduled",
    Status.RECORDING: "Recording",
    Status.VERIFYING: "Verifying",
    Status.ENCODING: "Encoding",
    Status.ENRICHING: "Finalizing",
    Status.READY: "Finished",
    Status.FAILED: "Failed",
}


def server_url(host, port):
    address = f"[{host}]" if ":" in host else host
    return f"http://{address}:{port}"
