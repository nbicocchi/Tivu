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
_DEFAULT_REFRESH_MINUTES = 720
_DEFAULT_LLM = {
    "enabled": False,
    "model": "gpt-6.2-sol",
    "reasoning_effort": "low",
    "max_results": 10,
    "max_programmes": 100,
    "timeout_seconds": 30,
}


def _load_llm(config):
    # Older configurations remain valid; authentication lives outside this file.
    llm = config.setdefault("llm", {})

    if not isinstance(llm, dict):
        raise ValueError("llm must be a table")

    for key, default in _DEFAULT_LLM.items():
        llm.setdefault(key, default)

    if not isinstance(llm["enabled"], bool):
        raise ValueError("llm.enabled must be a boolean")

    for key in ("max_results", "max_programmes"):
        if type(llm[key]) is not int or llm[key] <= 0:
            raise ValueError(f"llm.{key} must be a positive integer")

    for key in ("model", "reasoning_effort"):
        if not isinstance(llm[key], str) or not llm[key].strip():
            raise ValueError(f"llm.{key} must be a non-empty string")

    timeout = llm["timeout_seconds"]

    if (
        isinstance(timeout, bool) or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout) or timeout <= 0
    ):
        raise ValueError("llm.timeout_seconds must be a positive finite number")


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

    # Counts must be integers; booleans and non-finite padding are not limits.
    for key, minimum in (("max_parallel", 1), ("reconnect_attempts", 0)):
        if type(recording[key]) is not int or recording[key] < minimum:
            raise ValueError(f"recording.{key} must be an integer >= {minimum}")

    for key in ("start_padding_seconds", "end_padding_seconds"):
        value = recording[key]

        if (
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
        ):
            raise ValueError(f"recording.{key} must be a non-negative finite number")

    minutes = config["sources"].setdefault("refresh_minutes", _DEFAULT_REFRESH_MINUTES)

    if (
        isinstance(minutes, bool) or not isinstance(minutes, (int, float))
        or not math.isfinite(minutes) or minutes <= 0
    ):
        raise ValueError("sources.refresh_minutes must be a positive finite number")

    if config["server"]["host"] not in LOOPBACK_HOSTS:
        raise ValueError("This unauthenticated dashboard must listen on localhost")

    _load_llm(config)

    return config
