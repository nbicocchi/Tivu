"""Load and validate daemon configuration."""

import math
import tomllib
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .domain import (
    DEFAULT_MAX_GB,
    DEFAULT_SERVER_HOST,
    ENCODING_INPUT,
    ENCODING_OUTPUT,
    HTTP_SCHEMES,
    LOCALHOST,
    LlmDriverType,
)

CONFIG_TEXT_KEY = "_source_text"
CONFIG_PATH_KEY = "_source_path"
_DEFAULT_REFRESH_MINUTES = 720
_LOCAL_DIRECTORY = ".tivu"
_CONFIG_FILE = "config.toml"
_MAX_PORT = 65535
_DATA_KEY = "data_directory"
_STORAGE_PATHS = {
    "database": Path("db") / "recorder.sqlite",
    "recordings_directory": Path("recordings"),
}
_SECTION_KEYS = {
    "server": {"hosts", "port"},
    "storage": {_DATA_KEY, "max_recordings_gb"},
    "sources": {"channels_url", "epg_url", "refresh_minutes", "disable_channels"},
    "recording": {
        "max_parallel", "reconnect_attempts",
        "start_padding_seconds", "end_padding_seconds",
    },
    "encoding": {"enabled", "command"},
    "time": {"timezone"},
    "llm": {"max_results", "max_programmes", "timeout_seconds", "endpoints"},
}
_DEFAULT_LLM = {
    "max_results": 10,
    "max_programmes": 100,
    "timeout_seconds": 30,
}
_ENDPOINT_KEYS = {
    "driver", "base_url", "model", "api_key_env",
    "reasoning_effort", "timeout_seconds", "max_input_tokens",
}


def _finite(value):
    # Booleans are integers in Python, but never valid numeric settings.
    return (
        not isinstance(value, bool) and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _check_url(value, key):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        raise ValueError(f"{key} must be an HTTP or HTTPS URL")

    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError(f"Invalid {key}") from None

    if parts.scheme not in HTTP_SCHEMES or not parts.hostname or port == 0:
        raise ValueError(f"Invalid {key}")

    return parts


def _load_encoding(config):
    settings = config.setdefault("encoding", {})

    if type(settings.setdefault("enabled", False)) is not bool:
        raise ValueError("encoding.enabled must be a boolean")

    # Publish the original unless an encoder was explicitly configured.
    if "command" not in settings:
        settings["enabled"] = False
        return

    command = settings["command"]
    if not isinstance(command, list) or not command or any(
        not isinstance(part, str) or not part.strip() or "\0" in part for part in command
    ):
        raise ValueError("encoding.command must be a non-empty array of strings")

    # Standalone placeholders keep paths intact, even when filenames contain braces.
    for placeholder in (ENCODING_INPUT, ENCODING_OUTPUT):
        if placeholder not in command[1:] or placeholder in command[0]:
            raise ValueError(f"encoding.command requires {placeholder} as a separate argument")


def _load_llm(config):
    llm = config.setdefault("llm", {})

    for key, default in _DEFAULT_LLM.items():
        llm.setdefault(key, default)

    for key in ("max_results", "max_programmes"):
        if type(llm[key]) is not int or llm[key] <= 0:
            raise ValueError(f"llm.{key} must be a positive integer")

    timeout = llm["timeout_seconds"]

    if not _finite(timeout) or timeout <= 0:
        raise ValueError("llm.timeout_seconds must be a positive finite number")

    endpoints = llm.setdefault("endpoints", [])

    if not isinstance(endpoints, list):
        raise ValueError("llm.endpoints must be an array of tables")

    for endpoint in endpoints:
        _check_endpoint(endpoint)


def _check_endpoint(endpoint):
    if not isinstance(endpoint, dict):
        raise ValueError("Each llm.endpoints entry must be a table")

    unknown = endpoint.keys() - _ENDPOINT_KEYS

    if unknown:
        raise ValueError(f"Unknown LLM endpoint settings: {', '.join(sorted(unknown))}")

    for key in ("driver", "model"):
        if not isinstance(endpoint.get(key), str) or not endpoint[key].strip():
            raise ValueError(f"LLM endpoint.{key} must be a non-empty string")

    if endpoint["driver"] not in {LlmDriverType.OPENAI, LlmDriverType.COMPATIBLE}:
        raise ValueError("LLM endpoint.driver must be openai or openai-compatible")

    for key in ("reasoning_effort", "api_key_env"):
        if key in endpoint and (
            not isinstance(endpoint[key], str) or not endpoint[key].strip()
        ):
            raise ValueError(f"LLM endpoint.{key} must be a non-empty string")

    if "timeout_seconds" in endpoint:
        timeout = endpoint["timeout_seconds"]

        if not _finite(timeout) or timeout <= 0:
            raise ValueError("LLM endpoint.timeout_seconds must be a positive finite number")

    if "max_input_tokens" in endpoint:
        budget = endpoint["max_input_tokens"]

        if type(budget) is not int or budget <= 0:
            raise ValueError("LLM endpoint.max_input_tokens must be a positive integer")

    if endpoint["driver"] == LlmDriverType.OPENAI:
        if "base_url" in endpoint or "api_key_env" in endpoint:
            raise ValueError("ChatGPT uses its fixed endpoint and session authentication")

        return

    url = endpoint.get("base_url")

    if not isinstance(url, str):
        raise ValueError("LLM endpoint.base_url is required")

    parts = _check_url(url, "LLM endpoint.base_url")

    if (
        parts.username is not None or parts.password is not None
        or parts.query or parts.fragment
    ):
        raise ValueError("Invalid LLM endpoint.base_url")


def _ensure_config(path):
    if path.exists():
        return path

    # Bootstrap missing configs without overwriting existing user settings.
    template = Path(__file__).with_name(_CONFIG_FILE).read_text()
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with path.open("x") as stream:
            stream.write(template)
    except FileExistsError:
        pass

    return path


def _load_hosts(server):
    hosts = server.get("hosts", [DEFAULT_SERVER_HOST])
    if not isinstance(hosts, list) or not hosts:
        raise ValueError("server.hosts must be a non-empty array")

    # Normalize addresses before checking for duplicate sockets.
    normalized = []
    addresses = set()
    for host in hosts:
        try:
            address = ip_address(DEFAULT_SERVER_HOST if host == LOCALHOST else host)
        except ValueError:
            address = None

        if (
            not isinstance(host, str) or address is None or "%" in host
            or address.is_multicast
            or (address.version == 6 and (address.ipv4_mapped or address.is_link_local))
            or (address.version == 4 and address.is_reserved)
        ):
            raise ValueError("server.hosts must contain IP bind addresses or localhost")

        if address in addresses:
            raise ValueError("server.hosts contains duplicate addresses")

        addresses.add(address)
        normalized.append(LOCALHOST if host == LOCALHOST else str(address))

    # A wildcard already covers every listener in its address family.
    for address in addresses:
        if address.is_unspecified and any(
            other.version == address.version and other != address for other in addresses
        ):
            raise ValueError("server.hosts cannot mix a wildcard with addresses of the same family")

    server["hosts"] = normalized


def _load_storage(storage, config_path):
    value = storage.get(_DATA_KEY)

    if not isinstance(value, str) or not value.strip():
        raise ValueError("storage.data_directory must be a non-empty path")

    root = (config_path.parent / Path(value).expanduser()).resolve()

    if config_path.is_relative_to(root):
        raise ValueError("storage.data_directory must not contain the configuration file")

    storage[_DATA_KEY] = str(root)
    for key, relative in _STORAGE_PATHS.items():
        storage[key] = str(root / relative)


def load_config(path=None):
    if path is None:
        path = _ensure_config(Path.cwd() / _LOCAL_DIRECTORY / _CONFIG_FILE)

    path = Path(path).resolve()

    # Retain the loaded file verbatim for the read-only dashboard.
    text = path.read_bytes().decode("utf-8")
    config = tomllib.loads(text)
    unknown = config.keys() - _SECTION_KEYS.keys()

    if unknown:
        raise ValueError(f"Unknown configuration sections: {', '.join(sorted(unknown))}")

    # Reject misspellings and removed settings rather than silently ignoring them.
    for section, settings in config.items():
        if not isinstance(settings, dict):
            raise ValueError(f"{section} must be a table")

        unknown = settings.keys() - _SECTION_KEYS[section]

        if unknown:
            raise ValueError(f"Unknown {section} settings: {', '.join(sorted(unknown))}")

    config[CONFIG_TEXT_KEY] = text
    config[CONFIG_PATH_KEY] = str(path)

    _load_storage(config.setdefault("storage", {}), path)
    ZoneInfo(config["time"]["timezone"])
    maximum = config["storage"].setdefault("max_recordings_gb", DEFAULT_MAX_GB)

    if not _finite(maximum) or maximum <= 0:
        raise ValueError("storage.max_recordings_gb must be a positive finite number")

    recording = config["recording"]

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

    for key in ("channels_url", "epg_url"):
        _check_url(sources[key], f"sources.{key}")

    patterns = sources["disable_channels"]

    if not isinstance(patterns, list) or any(not isinstance(value, str) for value in patterns):
        raise ValueError("sources.disable_channels must be an array of strings")

    if not _finite(minutes) or minutes <= 0:
        raise ValueError("sources.refresh_minutes must be a positive finite number")

    _load_hosts(config["server"])
    port = config["server"]["port"]

    if type(port) is not int or not 1 <= port <= _MAX_PORT:
        raise ValueError(f"server.port must be an integer from 1 to {_MAX_PORT}")

    _load_llm(config)
    _load_encoding(config)

    return config
