"""Serialized guide refreshes and AI operations."""

import logging
import time

from .domain import SECONDS_PER_MINUTE, RefreshMode, Source
from .genres import GenreNormalizer
from .recommendations import Recommender
from .sources import parse_channels, parse_epg

_LOG = logging.getLogger(__name__)
_SOURCE_POLL_SECONDS = 1


class GuideService:
    def __init__(self, config, store, reader, llm, lock, stop_event):
        self._config = config
        self._store = store
        self._reader = reader
        self._llm = llm
        self._genres = GenreNormalizer(llm)
        self._lock = lock
        self._stop_event = stop_event

    def _source_snapshot(self, source, data, now):
        if source == Source.EPG:
            channels = self._store.channels()
            return channels, parse_epg(data, channels, now)

        channels = parse_channels(
            data.decode("utf-8-sig"), self._config["sources"]["disable_channels"],
        )
        cached = self._reader.cached(Source.EPG)
        programmes = parse_epg(cached, channels, now) if cached is not None else []
        return channels, programmes

    def refresh_sources(self):
        # Publish channels before resolving guide entries against them.
        errors = []

        for source in Source:
            error = self.refresh(source)

            if error is not None:
                errors.append(f"{source.value}: {error}")

        if errors:
            raise RuntimeError("; ".join(errors))

    def refresh(self, name):
        source = Source(name)

        with self._lock:
            attempted = time.time()

            try:
                _LOG.info("Source refresh started: source=%s", source.value)
                data = self._reader.fetch(source)
                _LOG.debug("Downloaded %s", source.value)
                channels, programmes = self._source_snapshot(source, data, attempted)

                if source == Source.EPG:
                    self._genres.normalize(programmes)

                self._reader.cache(source, data)
                self._store.save_source(source, channels, programmes, attempted)
                _LOG.info(
                    "Refreshed %s: channels=%d programmes=%d",
                    source.value, len(channels), len(programmes),
                )
            except Exception as error:
                _LOG.exception("Could not refresh %s", source.value)
                self._store.fail_source(source, attempted, str(error))
                return str(error)

            if source == Source.EPG and self._llm.available():
                self._refresh_ai()

    def _refresh_ai(self):
        # An AI failure must not invalidate a successfully published guide.
        try:
            self._schedule_ai()
        except Exception as error:
            _LOG.error("Could not refresh AI recordings: %s", error)

    def _schedule_ai(self):
        _LOG.info("AI scheduling started")
        programmes = Recommender(self._config, store=self._store, llm=self._llm).select()
        recording = self._config["recording"]
        padding = {
            "start": recording["start_padding_seconds"],
            "end": recording["end_padding_seconds"],
        }
        self._store.schedule_ai(programmes, padding, time.time())
        _LOG.info("AI scheduling completed: selected=%d", len(programmes))

    def run_ai(self):
        # Manual scheduling shares the guide refresh and queue-clear lock.
        with self._lock:
            self._schedule_ai()

    def discover(self, query):
        return Recommender(self._config, store=self._store, llm=self._llm).select(query)

    def refresh_loop(self, mode=RefreshMode.DELAYED):
        # Reuse cached data unless startup explicitly requests a download.
        delay = SECONDS_PER_MINUTE * self._config["sources"]["refresh_minutes"]
        first = time.monotonic() + delay if mode == RefreshMode.DELAYED else 0
        due = {source: first for source in Source}

        while not self._stop_event.is_set():
            for source in due:
                if self._stop_event.is_set():
                    break

                if time.monotonic() < due[source]:
                    continue

                self.refresh(source)
                minutes = self._config["sources"]["refresh_minutes"]
                due[source] = time.monotonic() + SECONDS_PER_MINUTE * minutes

            self._stop_event.wait(_SOURCE_POLL_SECONDS)
