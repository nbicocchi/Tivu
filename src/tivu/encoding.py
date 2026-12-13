"""Persistent, single-process encoding queue."""

import logging

from .domain import ENCODED_SUFFIX, PERCENT_MAX, EncodingPhase, EncodingState

_LOG = logging.getLogger(__name__)


class EncodingService:
    def __init__(self, settings, store, driver):
        self._settings = settings
        self._store = store
        self._driver = driver
        self._active = None

    def protected_files(self):
        return {
            name for job in self._store.encoding_jobs()
            for name in (job["source"], job["source"] + ENCODED_SUFFIX)
        }

    def jobs(self):
        rows = self._store.encoding_jobs()

        for row in rows:
            row["output"] = row["source"] + ENCODED_SUFFIX
            row["phase"] = EncodingPhase.PENDING if self._settings["enabled"] else EncodingPhase.PAUSED
            row["progress"] = None

            if row["state"] == EncodingState.READY:
                row.update(phase=EncodingPhase.READY, progress=PERCENT_MAX)
                continue

            if self._active is not None and row["source"] == self._active["source"]:
                row.update(self._driver.progress())

        return rows

    def tick(self):
        jobs = self._store.encoding_jobs()

        if not jobs:
            return

        job = jobs[0]
        source = job["source"]

        try:
            if job["state"] == EncodingState.READY:
                self._driver.publish(source)
                self._store.remove_encoding(source)
                return

            if not self._settings["enabled"]:
                return

            if self._active is None:
                self._driver.start(job)
                self._active = job
                self._store.set_encoding_state(source, EncodingState.ENCODING)
                return

            if self._driver.poll(self._active) is None:
                return

            # Persist verification before publishing, so cleanup survives a restart.
            self._store.set_encoding_state(source, EncodingState.READY)
            self._active = None
        except Exception:
            _LOG.exception("Encoding failed for %s; original retained", source)
            self._driver.stop()
            self._active = None

            # Keep READY jobs until publication/cleanup succeeds.
            if job["state"] == EncodingState.READY:
                return

            try:
                self._driver.discard(source)
            except OSError:
                _LOG.exception("Could not remove partial encoding %s; cleanup will retry", source)
                return

            self._store.remove_encoding(source)

    def stop(self):
        self._driver.stop()

        if self._active is not None:
            source = self._active["source"]
            self._driver.discard(source)
            self._store.set_encoding_state(source, EncodingState.PENDING)
            self._active = None
