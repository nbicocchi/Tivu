"""Load and validate daemon configuration."""

import math
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from domain import DEFAULT_MAX_GB, LOOPBACK_HOSTS

CONTAINERS = ("ts", "mkv")
_DEFAULT_PLAYER = ["mpv"]


def load_config(path):
    path = Path(path).resolve()

    with path.open("rb") as stream:
        config = tomllib.load(stream)

    # Resolve relative paths against the config, not the working directory.
    for key in ("database", "recordings_directory", "cache_directory"):
        value = Path(config["storage"][key]).expanduser()
        config["storage"][key] = str(
            value if value.is_absolute() else path.parent / value
        )

    ZoneInfo(config["time"]["timezone"])
    maximum = config["storage"].setdefault("max_recordings_gb", DEFAULT_MAX_GB)

    if (
        isinstance(maximum, bool) or not isinstance(maximum, (int, float))
        or not math.isfinite(maximum) or maximum <= 0
    ):
        raise ValueError("storage.max_recordings_gb must be a positive finite number")

    playback = config.setdefault("playback", {})
    command = playback.setdefault("command", _DEFAULT_PLAYER.copy())

    if not isinstance(command, list) or not command or any(
        not isinstance(part, str) or not part.strip() for part in command
    ):
        raise ValueError("playback.command must be a non-empty array of strings")

    recording = config["recording"]

    if recording["container"] not in CONTAINERS:
        raise ValueError("recording.container must be ts or mkv")

    if recording["max_parallel"] < 1 or recording["reconnect_attempts"] < 0:
        raise ValueError("Invalid recording limits")

    for key in ("start_padding_seconds", "end_padding_seconds"):
        if recording[key] < 0:
            raise ValueError(f"{key} must not be negative")

    for key in ("channels_refresh_minutes", "epg_refresh_minutes"):
        if config["sources"][key] <= 0:
            raise ValueError(f"{key} must be positive")

    if config["server"]["host"] not in LOOPBACK_HOSTS:
        raise ValueError("This unauthenticated dashboard must listen on localhost")

    return config
