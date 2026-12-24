"""Periodic IPTV-org playlist, EPG mapping and XMLTV refresh."""

import hashlib
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from .domain import Source
from .safe_http import FetchError, fetch_json, fetch_url
from .sources import (
    apply_guide_mappings,
    grabber_xml,
    match_programmes,
    parse_epg,
    parse_guides,
    parse_playlist,
)

_LOG = logging.getLogger(__name__)
_COUNTRIES_PATH = "/countries/{code}.m3u"
_PLAYLIST_CODES = {"GB": "uk"}
_MAX_GUIDE_BYTES = 48 * 1024 * 1024
_TIMEOUT = 30
_RESOLUTION_NAME = re.compile(r"\(\d+p\)")


def _resolution_name(value):
    return 1 if _RESOLUTION_NAME.search(str(value or "")) else 0


class SourceError(RuntimeError):
    """A source refresh failed; previous usable data stays in place."""


class SourceService:
    """Fetches and validates IPTV-org data before atomic publication."""

    def __init__(self, config, store, stop_event=None):
        self._config = config["sources"]
        self._store = store
        self._stop = stop_event

    def _stopped(self):
        return self._stop is not None and self._stop.is_set()

    def _fetch_manifest(self, country):
        base = self._config["iptv_base"].rstrip("/")
        code = _PLAYLIST_CODES.get(country, country.lower())
        url = f"{base}{_COUNTRIES_PATH.format(code=code)}"
        try:
            response, data = fetch_url(
                url, timeout=_TIMEOUT, trusted_urls=(self._config["iptv_base"],),
            )
        except FetchError as error:
            raise SourceError(f"Playlist for {country} failed: {error}") from None
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            return data.decode(charset, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")

    def _fetch_guides_catalog(self):
        url = self._config["epg_guides_url"]
        try:
            entries = parse_guides(fetch_json(
                url, timeout=_TIMEOUT, trusted_urls=(url,),
            ))
        except (FetchError, ValueError) as error:
            raise SourceError(f"Guide catalog failed: {error}") from None
        if not entries:
            raise SourceError("Empty guide catalog")
        return entries

    def _selected_countries(self):
        settings = self._store.settings() or {}
        return settings.get("countries", [])

    def _build_channels(self):
        countries = self._selected_countries()
        if not countries:
            return [], []
        channels = {}
        for code in countries:
            if self._stopped():
                raise SourceError("Refresh cancelled")
            text = self._fetch_manifest(code)
            rows = parse_playlist(text, code, self._config.get("disable_channels", []))
            if not rows:
                raise SourceError(f"No channels found for {code}")
            for channel in rows:
                existing = channels.setdefault(channel["id"], channel)
                if existing is not channel:
                    if _resolution_name(channel["name"]) > _resolution_name(existing["name"]):
                        existing["name"] = channel["name"]
                    if not existing.get("logo_source") and channel.get("logo_source"):
                        existing["logo_source"] = channel["logo_source"]
                    merged = set(existing["streams"]) | set(channel["streams"])
                    existing["streams"] = sorted(
                        merged, key=lambda url: (not url.startswith("https://"), url),
                    )
        rows = sorted(channels.values(), key=lambda row: (row["name"].casefold(), row["id"]))
        if not rows:
            raise SourceError("No channels found for selected countries")
        states = {
            channel["id"]: channel.get("state", "enabled")
            for channel in self._store.channels()
        }
        for channel in rows:
            channel["state"] = states.get(channel["id"], channel.get("state", "enabled"))
        mappings = self._fetch_guides_catalog()
        selected = apply_guide_mappings(rows, mappings)
        return rows, selected

    def sync_grabber(self):
        selected = {}
        for channel in self._store.channels():
            if channel.get("state") != "enabled":
                continue
            guide_id = channel.get("guide_id") or ""
            site = channel.get("guide_site") or ""
            site_id = channel.get("guide_site_id") or ""
            if not guide_id or not site or not site_id:
                continue
            selected[guide_id] = {
                "xmltv_id": guide_id, "site": site, "site_id": site_id,
                "lang": channel.get("guide_lang") or "", "name": channel.get("name") or "",
            }
        try:
            self._write_grabber(list(selected.values()))
            return True
        except OSError as error:
            _LOG.warning("EPG channel list update failed: %s", error)
            return False

    def _write_grabber(self, selected):
        directory = self._config.get("epg_shared_directory") or ""
        if not directory:
            return
        target = Path(directory) / "channels.xml"
        target.parent.mkdir(parents=True, exist_ok=True)
        content = grabber_xml(selected)
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            return
        descriptor, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=".channels-", suffix=".xml",
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def refresh_channels(self, now=None):
        now = time.time() if now is None else now
        try:
            channels, selected = self._build_channels()
            if self._stopped():
                return False
            self._store.save_channels(channels, now)
            self._write_grabber(selected)
            self._store.mark_source(Source.CHANNELS.value, now, None)
            _LOG.info("Channels refreshed: %d", len(channels))
            return True
        except (SourceError, FetchError, ValueError, OSError) as error:
            _LOG.warning("Channel refresh failed: %s", error)
            self._store.mark_source(Source.CHANNELS.value, now, str(error))
            return False

    def _fetch_epg(self):
        url = self._config["epg_url"]
        if not url:
            raise SourceError("No guide URL configured")
        try:
            _response, data = fetch_url(
                url, timeout=_TIMEOUT, max_bytes=_MAX_GUIDE_BYTES,
                trusted_urls=(url,),
            )
        except FetchError as error:
            raise SourceError(str(error)) from None
        return data

    def refresh_epg(self, now=None):
        now = time.time() if now is None else now
        try:
            channels = self._store.channels()
            data = self._fetch_epg()
            fingerprint = hashlib.sha256(data).hexdigest()
            if self._store.meta_get("guide_fingerprint") == fingerprint:
                return False
            _definitions, entries = parse_epg(data, now)
            if not entries:
                raise SourceError("Guide contains no upcoming programmes")
            matched = match_programmes(entries, channels)
            if not matched:
                raise SourceError("Guide contains no programmes for selected channels")
            if self._stopped():
                return False
            self._store.replace_programmes(matched, now)
            self._store.meta_set("guide_fingerprint", fingerprint)
            self._store.mark_source(Source.EPG.value, now, None)
            _LOG.info("Guide refreshed: programmes=%d", len(matched))
            return True
        except (SourceError, FetchError, ValueError, OSError) as error:
            _LOG.warning("Guide refresh failed: %s", error)
            self._store.mark_source(Source.EPG.value, now, str(error))
            return False

    def refresh(self, now=None):
        now = time.time() if now is None else now
        channels_ok = self.refresh_channels(now)
        if self._stopped():
            return False
        epg_ok = self.refresh_epg(now)
        return channels_ok and epg_ok

    def purge_expired(self, now=None):
        now = time.time() if now is None else now
        return self._store.purge_expired_programmes(now)
