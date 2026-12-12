"""Load and validate daemon configuration."""

import math
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import DEFAULT_MAX_GB, LOOPBACK_HOSTS

CONTAINERS = ("ts", "mkv")
CONFIG_TEXT_KEY = "_source_text"
_DEFAULT_PLAYER = ["mpv"]
_DEFAULT_REFRESH_MINUTES = 720
_LOCAL_DIRECTORY = ".tivu"
_CONFIG_FILE = "config.toml"
_OPENAI_SECTION = "llm-openai"
_CONFIG_SECTIONS = {
    "server", "storage", "sources", "recording", "playback", "time", _OPENAI_SECTION,
}
_DEFAULT_LLM = {
    "model": "gpt-6.2-sol",
    "reasoning_effort": "low",
    "max_results": 10,
    "max_programmes": 100,
    "timeout_seconds": 30,
}


def _finite(value):
    # Booleans are integers in Python, but never valid numeric settings.
    return (
        not isinstance(value, bool) and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _load_llm(config):
    # Keep provider naming at the configuration boundary.
    section = _OPENAI_SECTION
    llm = config.pop(section, {})
    config["llm"] = llm

    if not isinstance(llm, dict):
        raise ValueError(f"{section} must be a table")

    unknown = llm.keys() - _DEFAULT_LLM.keys()

    if unknown:
        raise ValueError(f"Unknown {section} settings: {', '.join(sorted(unknown))}")

    for key, default in _DEFAULT_LLM.items():
        llm.setdefault(key, default)

    for key in ("max_results", "max_programmes"):
        if type(llm[key]) is not int or llm[key] <= 0:
            raise ValueError(f"{section}.{key} must be a positive integer")

    for key in ("model", "reasoning_effort"):
        if not isinstance(llm[key], str) or not llm[key].strip():
            raise ValueError(f"{section}.{key} must be a non-empty string")

    timeout = llm["timeout_seconds"]

    if not _finite(timeout) or timeout <= 0:
        raise ValueError(f"{section}.timeout_seconds must be a positive finite number")


def _local_config():
    path = Path.cwd() / _LOCAL_DIRECTORY / _CONFIG_FILE

    if path.exists():
        return path

    # Keep development settings and storage in one ignored directory.
    template = Path(__file__).with_name(_CONFIG_FILE).read_text()
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with path.open("x") as stream:
            stream.write(template)
    except FileExistsError:
        pass

    return path


def load_config(path=None):
    path = _local_config() if path is None else path
    path = Path(path).resolve()

    # Retain the loaded file verbatim for the read-only dashboard.
    text = path.read_bytes().decode("utf-8")
    config = tomllib.loads(text)
    unknown = config.keys() - _CONFIG_SECTIONS

    if unknown:
        raise ValueError(f"Unknown configuration sections: {', '.join(sorted(unknown))}")

    config[CONFIG_TEXT_KEY] = text

    # Resolve relative paths against the config, not the working directory.
    for key in ("database", "recordings_directory", "cache_directory"):
        value = Path(config["storage"][key]).expanduser()
        config["storage"][key] = str(
            value if value.is_absolute() else path.parent / value
        )

    ZoneInfo(config["time"]["timezone"])
    maximum = config["storage"].setdefault("max_recordings_gb", DEFAULT_MAX_GB)

    if not _finite(maximum) or maximum <= 0:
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

        if not _finite(value) or value < 0:
            raise ValueError(f"recording.{key} must be a non-negative finite number")

    sources = config["sources"]
    sources.setdefault("disable_channels", [])
    minutes = sources.setdefault("refresh_minutes", _DEFAULT_REFRESH_MINUTES)

    if not _finite(minutes) or minutes <= 0:
        raise ValueError("sources.refresh_minutes must be a positive finite number")

    if config["server"]["host"] not in LOOPBACK_HOSTS:
        raise ValueError("This unauthenticated dashboard must listen on localhost")

    _load_llm(config)

    return config
