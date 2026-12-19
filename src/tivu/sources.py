"""Playlist and XMLTV parsing, with exact, unambiguous channel matching."""

import fnmatch
import gzip
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlparse

from .channel_match import channel_key
from .domain import HTTP_SCHEMES, ChannelState

_GZIP_MAGIC = b"\x1f\x8b"
_M3U_HEADER = "#EXTM3U"
_M3U_ENTRY_PREFIX = "#EXTINF:"
_M3U_DURATION = "-1"
_XMLTV_FORMAT = "%Y%m%d%H%M%S"
_XMLTV_OFFSET_FORMAT = _XMLTV_FORMAT + " %z"
_YEAR_DIGITS = 4
_STREAM_PREFIXES = ("http://", "https://")
_QUALITY_LABELS = (("UHD", 2160), ("4K", 2160), ("FHD", 1080), ("HD", 720))


def _icon_url(value):
    value = value.strip()

    try:
        parsed = urlparse(value)
    except ValueError:
        return ""

    return value if parsed.scheme in HTTP_SCHEMES and parsed.netloc else ""


def _matches(channel, patterns):
    return any(
        fnmatch.fnmatchcase(value.casefold(), pattern.casefold())
        for pattern in patterns
        for value in (channel["name"], channel["epg_id"], channel["alias"])
    )


def _quality(channel):
    resolutions = re.findall(r"(\d{3,4})p", channel["name"], re.I)

    if resolutions:
        return max(map(int, resolutions))

    name = channel["name"].upper()
    return next((value for label, value in _QUALITY_LABELS if label in name), 0)


def _deduplicate(channels):
    # Prefer declared quality; do not probe stream availability.
    selected = {}

    for channel in channels:
        key = channel_key(channel["name"])
        score = (_quality(channel), channel["url"].startswith("https://"))

        if key not in selected or score > selected[key][0]:
            selected[key] = (score, channel)

    return [entry[1] for entry in selected.values()]


def format_playlist(name, url):
    # Emit one extended M3U entry for client-side playback.
    return (
        f"{_M3U_HEADER}\n"
        f"{_M3U_ENTRY_PREFIX}{_M3U_DURATION},{name}\n"
        f"{url}\n"
    )


def parse_channels(text, disabled=()):
    channels = []
    pending = None

    for line in text.splitlines():
        line = line.strip()

        if line.startswith(_M3U_ENTRY_PREFIX):
            # Only unquoted commas separate metadata from the display name.
            entry = re.match(r'^((?:[^",]|"[^"]*")*),(.*)$', line)
            if entry is None:
                pending = None
                continue

            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', entry[1]))
            name = entry[2].strip()
            pending = {
                "name": name, "epg_id": attrs.get("tvg-id", ""),
                "alias": attrs.get("tvg-name", ""), "url": "",
                "icon": _icon_url(attrs.get("tvg-logo", "")),
            }
            continue

        if not line or line.startswith("#") or not pending:
            continue

        if line.startswith(_STREAM_PREFIXES):
            pending["url"] = line
            # Keep matching channels available for the GUI's disabled list.
            if _matches(pending, disabled):
                pending["state"] = ChannelState.DISABLED

            channels.append(pending)

        pending = None

    if not channels:
        raise ValueError("The playlist contains no supported channels")

    return _deduplicate(channels)


def _xmltv_time(value):
    parts = value.strip().split()

    if len(parts) == 1:
        return datetime.strptime(parts[0], _XMLTV_FORMAT).replace(
            tzinfo=timezone.utc
        ).timestamp()

    return datetime.strptime(" ".join(parts), _XMLTV_OFFSET_FORMAT).timestamp()


def parse_epg(data, now):
    if data.startswith(_GZIP_MAGIC):
        data = gzip.decompress(data)

    root = ET.fromstring(data)

    if root.tag != "tv":
        raise ValueError("The EPG must be an XMLTV document")

    definitions = {
        element.get("id", ""): [node.text or "" for node in element.findall("display-name")]
        for element in root.findall("channel")
    }
    programmes = []

    # Keep guide entries even when the playlist has no matching channel yet.
    for element in root.findall("programme"):
        epg_id = element.get("channel")

        if epg_id not in definitions:
            continue

        try:
            start = _xmltv_time(element.get("start", ""))
            end = _xmltv_time(element.get("stop", "")) if element.get("stop") else None
        except ValueError:
            continue

        # Ignore invalid windows instead of offering unrecordable programmes.
        if end is not None and end <= start:
            continue

        if (end if end is not None else start) <= now:
            continue

        # Preserve every supplied genre; one programme may be Film and Comedy.
        categories = list(dict.fromkeys(
            node.text.strip() for node in element.findall("category")
            if node.text and node.text.strip()
        ))

        programmes.append({
            "epg_id": epg_id,
            "title": element.findtext("title") or "Untitled programme",
            "description": element.findtext("desc") or "",
            "subtitle": element.findtext("sub-title") or "",
            "year": (element.findtext("date") or "").strip()[:_YEAR_DIGITS],
            "categories": categories,
            "start": start, "end": end,
        })

    return definitions, programmes
