"""IPTV-org playlist, guide mapping and XMLTV parsing."""

import fnmatch
import gzip
import hashlib
import json
import re
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from html import escape as xml_escape
from urllib.parse import urlsplit

from .domain import HTTP_SCHEMES
from .genres import normalize_word

_GZIP_MAGIC = b"\x1f\x8b"
_M3U_HEADER = "#EXTM3U"
_M3U_PREFIX = "#EXTINF:"
_STREAM_PREFIXES = ("http://", "https://")
_QUALITY_RE = re.compile(r"\((\d{3,4})p\)", re.I)
_LOGO_ATTR = re.compile(r'([\w-]+)="([^"]*)"')
_ENTRY_RE = re.compile(r'^((?:[^",]|"[^"]*")*),(.*)$')
_XMLTV_FORMAT = "%Y%m%d%H%M%S"
_XMLTV_OFFSET = _XMLTV_FORMAT + " %z"
_MAX_XML_BYTES = 64 * 1024 * 1024
_YEAR_RE = re.compile(r"(\d{4})")


def clean_text(value):
    return " ".join(str(value or "").split())


def _safe_id(value):
    value = str(value or "").strip()
    if not value or len(value) > 200 or any(ord(c) < 32 for c in value):
        return ""
    return value


def _valid_url(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        parts = urlsplit(value)
        return (
            parts.scheme in HTTP_SCHEMES and bool(parts.hostname)
            and parts.username is None and parts.password is None
        )
    except ValueError:
        return False


def _icon(value):
    value = (value or "").strip()
    return value if _valid_url(value) else ""


def _quality(name):
    match = _QUALITY_RE.search(name or "")
    return int(match.group(1)) if match else 0


def _matches(entry, patterns):
    values = (entry["name"], entry.get("upstream_id", ""), entry.get("alias", ""))
    return any(
        fnmatch.fnmatchcase(str(value).casefold(), str(pattern).casefold())
        for pattern in patterns
        for value in values
        if value
    )


def parse_playlist(text, country, disabled=()):
    """Parse one country playlist into stable channel/feed entries."""
    channels = {}
    pending = None
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith(_M3U_PREFIX):
            entry = _ENTRY_RE.match(line)
            if entry is None:
                pending = None
                continue
            attrs = dict(_LOGO_ATTR.findall(entry[1]))
            pending = {
                "name": clean_text(entry[2]),
                "upstream_id": _safe_id(attrs.get("tvg-id", "")),
                "alias": clean_text(attrs.get("tvg-name", "")),
                "logo": _icon(attrs.get("tvg-logo", "")),
                "group": clean_text(attrs.get("group-title", "")),
                "url": "",
            }
            continue
        if not pending or not line or line.startswith("#"):
            continue
        if line.startswith(_STREAM_PREFIXES) and _valid_url(line):
            pending["url"] = line
            _merge_channel(channels, pending, country)
        pending = None

    result = []
    for key, channel in channels.items():
        streams = sorted(channel["streams"], key=lambda url: (not url.startswith("https://"), url))
        channel["streams"] = list(dict.fromkeys(streams))
        channel["id"] = channel.get("upstream_id") or key
        channel["country"] = country.upper()
        channel["state"] = "disabled" if _matches(channel, disabled) else "enabled"
        result.append(channel)
    return sorted(result, key=lambda row: (row["name"].casefold(), row["id"]))


def _merge_channel(channels, pending, country):
    upstream = pending["upstream_id"]
    if upstream:
        key = upstream
    else:
        digest = hashlib.sha1(pending["url"].encode()).hexdigest()[:12]
        key = f"stream-{digest}"
    existing = channels.get(key)
    if existing is None:
        channels[key] = {
            "id": key,
            "upstream_id": upstream,
            "name": pending["name"] or upstream or key,
            "alias": pending["alias"],
            "country": country.upper(),
            "streams": [pending["url"]],
            "logo_source": pending["logo"],
            "logo_path": "",
            "keyword": pending["group"],
        }
        return
    existing["streams"].append(pending["url"])
    if _quality(pending["name"]) > _quality(existing["name"]):
        existing["name"] = pending["name"]
    if not existing.get("logo_source") and pending["logo"]:
        existing["logo_source"] = pending["logo"]


def parse_guides(data):
    """Return mapping entries from the IPTV-org guides catalog JSON."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    payload = json.loads(data) if isinstance(data, str) else data
    if not isinstance(payload, list):
        raise ValueError("Guide catalog must be a JSON array")
    entries = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        channel = _safe_id(item.get("channel", ""))
        site = _safe_id(item.get("site", ""))
        site_id = _safe_id(item.get("site_id", ""))
        if not channel or not site or not site_id:
            continue
        feed = clean_text(item.get("feed", ""))
        xmltv_id = channel + (f"@{feed}" if feed else "")
        if not _safe_id(xmltv_id):
            continue
        entries.append({
            "xmltv_id": xmltv_id,
            "channel": channel,
            "feed": feed,
            "site": site,
            "site_id": site_id,
            "lang": clean_text(item.get("lang", ""))[:20],
            "site_name": clean_text(item.get("site_name", ""))[:200],
        })
    return entries


def mapping_index(entries):
    index = {}
    for entry in sorted(
        entries,
        key=lambda e: (e["site"], e["site_id"], e["lang"], e["xmltv_id"]),
    ):
        index.setdefault(entry["xmltv_id"], []).append(entry)
    return index


def choose_mapping(xmltv_id, index):
    candidates = index.get(xmltv_id)
    if not candidates and xmltv_id and "@" not in xmltv_id:
        prefix = xmltv_id + "@"
        candidates = [
            entry
            for key, values in index.items()
            if key.startswith(prefix)
            for entry in values
        ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda e: (not e["xmltv_id"].startswith(xmltv_id), e["site"], e["site_id"], e["lang"]),
    )


def apply_guide_mappings(channels, entries):
    """Attach the deterministic mapping chosen for each channel guide id."""
    index = mapping_index(entries)
    selected = {}
    for channel in channels:
        raw_id = channel.get("upstream_id", "")
        mapping = choose_mapping(raw_id, index) if raw_id else None
        if mapping:
            channel["guide_id"] = mapping["xmltv_id"]
            channel["guide_site"] = mapping["site"]
            channel["guide_site_id"] = mapping["site_id"]
            channel["guide_lang"] = mapping["lang"]
            if channel.get("state", "enabled") == "enabled":
                selected[mapping["xmltv_id"]] = {
                    **mapping,
                    "name": mapping["site_name"] or channel.get("name", ""),
                }
        else:
            channel["guide_id"] = raw_id
            channel["guide_site"] = ""
            channel["guide_site_id"] = ""
            channel["guide_lang"] = ""
    return list(selected.values())


def grabber_xml(selected):
    """Render the shared EPG grabber channels.xml document."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<channels>"]
    for entry in sorted(selected, key=lambda e: (e["xmltv_id"], e["site"], e["site_id"])):
        lines.append(
            '  <channel site="{site}" site_id="{site_id}" lang="{lang}" '
            'xmltv_id="{xmltv_id}">{name}</channel>'.format(
                site=xml_escape(entry["site"], quote=True),
                site_id=xml_escape(entry["site_id"], quote=True),
                lang=xml_escape(entry.get("lang", ""), quote=True),
                xmltv_id=xml_escape(entry["xmltv_id"], quote=True),
                name=xml_escape(entry.get("name") or entry["xmltv_id"]),
            )
        )
    lines.append("</channels>\n")
    return "\n".join(lines)


def _xmltv_timestamp(value):
    value = value.strip()
    if not value:
        raise ValueError("Missing XMLTV timestamp")
    parts = value.split()
    if len(parts) == 1:
        return datetime.strptime(parts[0], _XMLTV_FORMAT).replace(
            tzinfo=timezone.utc
        ).timestamp()
    return datetime.strptime(" ".join(parts), _XMLTV_OFFSET).timestamp()


def _element_text(element):
    return clean_text(" ".join(element.itertext()))


def _episode_fields(element):
    season = episode = None
    raw = fallback = ""
    for node in element.findall("episode-num"):
        text = clean_text(node.text)
        if not text:
            continue
        if node.get("system") != "xmltv_ns":
            raw = raw or text
            continue
        fallback = fallback or text
        parts = text.split("/")[0].split(".")
        try:
            if len(parts) > 0 and parts[0].strip():
                season = int(parts[0]) + 1
            if len(parts) > 1 and parts[1].strip():
                episode = int(parts[1]) + 1
        except ValueError:
            continue
    return season, episode, (raw or fallback)[:80]


def _decompress(data):
    if not data.startswith(_GZIP_MAGIC):
        return data
    try:
        with gzip.GzipFile(fileobj=_BytesReader(data)) as stream:
            output = stream.read(_MAX_XML_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise ValueError("Invalid compressed XMLTV") from None
    if len(output) > _MAX_XML_BYTES:
        raise ValueError("XMLTV document is too large")
    return output


class _BytesReader:
    def __init__(self, data):
        self._data = data
        self._position = 0

    def read(self, size=-1):
        if size < 0:
            chunk = self._data[self._position:]
            self._position = len(self._data)
            return chunk
        chunk = self._data[self._position:self._position + size]
        self._position += len(chunk)
        return chunk


def parse_epg(data, now):
    """Parse XMLTV safely; return (definitions, upcoming programme rows)."""
    data = _decompress(bytes(data))
    upper = data.upper()
    if b"\x00" in data or b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError("XMLTV document type declarations are not allowed")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"Malformed XMLTV: {error}") from None
    if root.tag != "tv":
        raise ValueError("The EPG must be an XMLTV document")
    definitions = {
        (node.get("id") or "").strip(): [
            clean_text(child.text) for child in node.findall("display-name")
        ]
        for node in root.findall("channel")
    }
    definitions.pop("", None)
    programmes = []
    for node in root.findall("programme"):
        epg_id = (node.get("channel") or "").strip()
        if epg_id not in definitions:
            continue
        try:
            start = _xmltv_timestamp(node.get("start", ""))
            end = _xmltv_timestamp(node.get("stop", "")) if node.get("stop") else None
        except ValueError:
            continue
        if end is None or end <= start:
            continue
        if end <= now:
            continue
        categories = list(dict.fromkeys(
            clean_text(cat.text)
            for cat in node.findall("category")
            if clean_text(cat.text)
        ))
        season, episode, episode_num = _episode_fields(node)
        year_match = _YEAR_RE.search(node.findtext("date") or "")
        language = clean_text(node.findtext("language"))[:40]
        programmes.append({
            "epg_id": epg_id,
            "title": _element_text(node.find("title")) if node.find("title") is not None else "",
            "subtitle": clean_text(node.findtext("sub-title")),
            "description": clean_text(node.findtext("desc")),
            "year": year_match.group(1) if year_match else "",
            "categories": categories,
            "language": language,
            "season": season,
            "episode": episode,
            "episode_num": episode_num,
            "start": start,
            "end": end,
        })
    return definitions, programmes


def programme_id(channel_id, start, title, end):
    raw = f"{channel_id}|{int(start)}|{normalize_word(title)}|{int(end)}"
    return "p-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def match_programmes(entries, channels):
    """Match XMLTV programmes by exact epg id; never by display name."""
    by_guide = {}
    for channel in channels:
        guide_id = channel.get("guide_id") or ""
        if guide_id and channel.get("state", "enabled") == "enabled":
            by_guide.setdefault(guide_id, []).append(channel)
    rows = {}
    for entry in entries:
        matched = by_guide.get(entry["epg_id"])
        if not matched:
            continue
        for channel in matched:
            title = entry["title"] or "Untitled programme"
            identifier = programme_id(channel["id"], entry["start"], title, entry["end"])
            rows[identifier] = {
                "id": identifier,
                "channel_id": channel["id"],
                "channel_name": channel["name"],
                "country": channel.get("country", ""),
                "logo_path": channel.get("logo_path", ""),
                "start": entry["start"],
                "end": entry["end"],
                "title": title,
                "original_title": "",
                "description": entry.get("description", ""),
                "year": entry.get("year", ""),
                "categories": entry.get("categories", []),
                "language": entry.get("language", "") or channel.get("guide_lang", ""),
                "subtitle": entry.get("subtitle", ""),
                "season": entry.get("season"),
                "episode": entry.get("episode"),
                "episode_num": entry.get("episode_num", ""),
            }
    return sorted(rows.values(), key=lambda row: (row["start"], row["channel_id"], row["id"]))
