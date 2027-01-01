"""Environment configuration and validation."""

import math
import os
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from .domain import DEFAULT_SERVER_HOST, HTTP_SCHEMES, LOCALHOST, EncoderVariant

_MAX_PORT = 65535
_DEFAULT_REFRESH_MINUTES = 360
_DEFAULT_LLM = {"max_programmes": 3000, "timeout_seconds": 120}


def _finite(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _check_url(value, key):
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        raise ValueError(f"{key} must be an HTTP or HTTPS URL")
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        raise ValueError(f"Invalid {key}") from None
    if (
        parts.scheme not in HTTP_SCHEMES or not parts.hostname
        or parts.port == 0 or parts.username or parts.password
    ):
        raise ValueError(f"Invalid {key}")
    return parts


def _env_int(name, default, minimum):
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _env_float(name, default, minimum):
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not _finite(value) or value < minimum:
        detail = "a non-negative finite number" if minimum == 0 else "positive and finite"
        raise ValueError(f"{name} must be {detail}")
    return value


def _server():
    raw = os.environ.get("TIVU_HOST", DEFAULT_SERVER_HOST).strip()
    try:
        address = ip_address(DEFAULT_SERVER_HOST if raw == LOCALHOST else raw)
    except ValueError:
        raise ValueError("TIVU_HOST must be an IP address or localhost") from None
    if (
        not raw
        or "%" in raw
        or address.is_multicast
        or address.is_link_local
        or (address.version == 6 and address.ipv4_mapped)
        or (address.version == 4 and address.is_reserved)
    ):
        raise ValueError("TIVU_HOST must be an IP address or localhost")
    host = LOCALHOST if raw == LOCALHOST else str(address)
    port = _env_int("TIVU_PORT", 17863, 1)
    if port > _MAX_PORT:
        raise ValueError(f"TIVU_PORT must be from 1 to {_MAX_PORT}")
    return {"hosts": [host], "port": port}


def _default_data_directory():
    directory = os.environ.get("TIVU_DATA_DIR", "").strip()
    if directory:
        return Path(directory).expanduser().resolve()

    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    if not base.is_absolute():
        base = Path.home() / ".local" / "share"
    return (base / "tivu-data").resolve()


def _storage():
    root = _default_data_directory()
    return {
        "data_directory": str(root),
        "database": str(root / "db" / "recorder.sqlite"),
        "recordings_directory": str(root / "recordings"),
        "staging_directory": str(root / "staging"),
        "artwork_directory": str(root / "artwork"),
        "reserve_free_gb": _env_float("TIVU_RESERVE_FREE_GB", 1, 0),
    }


def _internal_epg_url(value):
    """Accept the official internal EPG container or loopback/private test endpoints."""
    try:
        parts = _check_url(value, "TIVU_EPG_URL")
    except ValueError:
        return False
    host = parts.hostname or ""
    if host in ("epg", LOCALHOST):
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def _sources():
    sources = {
        "epg_url": os.environ.get("TIVU_EPG_URL", "").strip() or "http://epg:3000/guide.xml",
        "epg_shared_directory": os.environ.get("TIVU_EPG_DIR", ""),
        "refresh_minutes": _env_float("TIVU_REFRESH_MINUTES", _DEFAULT_REFRESH_MINUTES, 1),
        "disable_channels": [
            value.strip()
            for value in os.environ.get("TIVU_DISABLE_CHANNELS", "").split(",")
            if value.strip()
        ],
        "iptv_base": os.environ.get("TIVU_IPTV_BASE", "https://iptv-org.github.io/iptv"),
        "epg_guides_url": os.environ.get("TIVU_EPG_GUIDES_URL", "https://iptv-org.github.io/api/guides.json"),
    }
    if not _internal_epg_url(sources["epg_url"]):
        raise ValueError("TIVU_EPG_URL must point to the internal EPG service")
    for key in ("iptv_base", "epg_guides_url", "epg_url"):
        _check_url(sources[key], f"TIVU_{key.upper()}")
    return sources


def _recording():
    return {
        "reconnect_attempts": _env_int("TIVU_RECONNECT_ATTEMPTS", 3, 0),
    }


def _encoding():
    variant = os.environ.get("TIVU_ENCODER") or EncoderVariant.CPU.value
    try:
        return {"variant": EncoderVariant(str(variant).lower()).value}
    except ValueError:
        raise ValueError("TIVU_ENCODER must be cpu, vaapi or nvidia") from None


def load_config():
    return {
        "server": _server(),
        "storage": _storage(),
        "sources": _sources(),
        "recording": _recording(),
        "encoding": _encoding(),
        "llm": dict(_DEFAULT_LLM),
    }
