"""Serialized guide refreshes and AI operations."""

import logging
import time

from .domain import Source
from .genres import GenreNormalizer
from .planning import schedule_ai
from .recommendations import Recommender
from .sources import parse_channels, parse_epg

_LOG = logging.getLogger(__name__)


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

    def refresh_sources(self, *, stale_after=None):
        # Check freshness under the same lock as refresh and reset.
        with self._lock:
            if stale_after is not None and self._is_fresh(stale_after):
                return

            errors = []

            # Publish channels before resolving guide entries against them.
            for source in Source:
                if self._stop_event.is_set():
                    break

                error = self._refresh(source)

                if error is not None:
                    errors.append(f"{source.value}: {error}")

            if errors:
                raise RuntimeError("; ".join(errors))

    def _padding(self):
        recording = self._config["recording"]
        return {
            "start": recording["start_padding_seconds"],
            "end": recording["end_padding_seconds"],
        }

    def _is_fresh(self, max_age):
        cutoff = time.time() - max_age
        fresh = {
            row["name"] for row in self._store.source_status()
            if row["last_success"] is not None and row["last_success"] >= cutoff
        }
        return fresh.issuperset(Source)

    def refresh(self, name):
        with self._lock:
            return self._refresh(Source(name))

    def _refresh(self, source):
        attempted = time.time()

        try:
            _LOG.info("Source refresh started: source=%s", source.value)
            data = self._reader.fetch(source)
            if self._stop_event.is_set():
                return None

            _LOG.debug("Downloaded %s", source.value)
            channels, programmes = self._source_snapshot(source, data, attempted)

            if source == Source.EPG:
                self._genres.normalize(programmes)

            self._reader.cache(source, data)
            self._store.save_source(
                source, channels, programmes, attempted, self._padding(),
            )
            _LOG.info(
                "Refreshed %s: channels=%d programmes=%d",
                source.value, len(channels), len(programmes),
            )
        except Exception as error:
            _LOG.exception("Could not refresh %s", source.value)
            self._store.fail_source(source, attempted, str(error))
            return str(error)

        if source == Source.EPG and not self._stop_event.is_set() and self._llm.available():
            self._refresh_ai()

        return None

    def _refresh_ai(self):
        if not self._store.ai_query().strip():
            return

        # An AI failure must not invalidate a successfully published guide.
        try:
            self._schedule_ai()
        except Exception as error:
            _LOG.error("Could not refresh AI recordings: %s", error)

    def _schedule_ai(self):
        _LOG.info("AI scheduling started")
        programmes = Recommender(self._config, store=self._store, llm=self._llm).select()
        schedule_ai(self._store, programmes, self._padding(), time.time())
        _LOG.info("AI scheduling completed: selected=%d", len(programmes))

    def run_ai(self):
        # Manual scheduling shares the guide refresh and queue-clear lock.
        with self._lock:
            self._schedule_ai()

    def discover(self, query):
        _LOG.info("AI discovery started")
        selected = Recommender(self._config, store=self._store, llm=self._llm).select(query)
        _LOG.info("AI discovery completed: results=%d", len(selected))
        return selected
