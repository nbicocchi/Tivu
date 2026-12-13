"""Persistent, single-process encoding queue."""

import logging

from .domain import PERCENT_MAX, EncodingPhase, EncodingState, encoded_name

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
            for name in (job["source"], encoded_name(job["source"]))
        }

    def jobs(self):
        rows = self._store.encoding_jobs()

        for row in rows:
            row["output"] = encoded_name(row["source"])
            row["phase"] = EncodingPhase.PENDING if self._settings["enabled"] else EncodingPhase.PAUSED
            row["progress"] = None

            if row["state"] == EncodingState.CANCELLED:
                row["phase"] = EncodingPhase.CANCELLING
                continue

            if row["state"] == EncodingState.READY:
                row.update(phase=EncodingPhase.READY, progress=PERCENT_MAX)
                continue

            if self._active is not None and row["source"] == self._active["source"]:
                row.update(self._driver.progress())

        return rows

    def _cancel(self, source):
        if self._active is not None and self._active["source"] == source:
            self._driver.stop()
            self._active = None

        self._driver.delete(source)
        self._store.remove_encoding(source)
        _LOG.info("Encoding cancelled: source=%s", source)

    def queue(self, sources):
        if self._settings["enabled"]:
            self._store.queue_encoding(sources, self._settings)

    def forget(self, source):
        self._driver.discard(source)
        self._store.remove_encoding(source)

    def stop_job(self, source):
        if self._active is None or self._active["source"] != source:
            raise ValueError("Encoding is no longer active")

        # Stop writing before removing the temporary output; keep the source.
        self._driver.stop()
        self._active = None
        self._store.remove_encoding(source)
        self._driver.discard(source)
        _LOG.info("Encoding stopped; original kept: source=%s", source)

    def recover(self):
        # Settle interrupted publications before comparing the archive.
        for job in self._store.encoding_jobs():
            source = job["source"]

            if job["state"] in (EncodingState.CANCELLED, EncodingState.READY):
                self.tick(source)
                continue

            # Retire jobs whose source was removed outside Tivu.
            try:
                if not self._driver.source_exists(source):
                    self.forget(source)
            except OSError:
                _LOG.exception("Could not reconcile encoding source %s", source)

        return {
            name for job in self._store.encoding_jobs()
            if job["state"] in (EncodingState.CANCELLED, EncodingState.READY)
            for name in (job["source"], encoded_name(job["source"]))
        }

    def pending(self):
        if not self._settings["enabled"]:
            return []

        return [job["source"] for job in self._store.encoding_jobs()
                if job["state"] in (EncodingState.PENDING, EncodingState.ENCODING)]

    def tick(self, source=None):
        jobs = self._store.encoding_jobs()

        # Persisted cancellations take priority, including while encoding is paused.
        for job in jobs:
            if job["state"] != EncodingState.CANCELLED:
                continue

            try:
                self._cancel(job["source"])
            except OSError:
                _LOG.exception("Could not cancel encoding %s; cleanup will retry", job["source"])

                if self._active is not None and self._active["source"] == job["source"]:
                    return False

        jobs = [job for job in jobs if job["state"] != EncodingState.CANCELLED]
        if source is not None:
            jobs = [job for job in jobs if job["source"] == source]

        if not jobs:
            return False

        job = jobs[0]
        source = job["source"]

        try:
            if job["state"] == EncodingState.READY:
                self._driver.publish(source)
                self._store.remove_encoding(source)
                _LOG.info("Encoding published: source=%s", source)
                return False

            if not self._settings["enabled"]:
                return False

            if self._active is None:
                self._driver.start(job)
                self._active = job
                self._store.set_encoding_state(source, EncodingState.ENCODING)
                _LOG.info("Encoding started: source=%s", source)
                return True

            if self._driver.poll(self._active) is None:
                return True

            # Persist verification before publishing, so cleanup survives a restart.
            self._store.set_encoding_state(source, EncodingState.READY)
            self._active = None
            _LOG.info("Encoding completed: source=%s", source)
            return True
        except Exception:
            _LOG.exception("Encoding failed for %s; original retained", source)
            self._driver.stop()
            self._active = None

            # Keep READY jobs until publication/cleanup succeeds.
            if job["state"] == EncodingState.READY:
                return False

            try:
                self._driver.discard(source)
            except OSError:
                _LOG.exception("Could not remove partial encoding %s; cleanup will retry", source)
                return False

            self._store.remove_encoding(source)
            return False

    def stop(self):
        self._driver.stop()

        if self._active is not None:
            source = self._active["source"]

            if any(
                job["source"] == source and job["state"] == EncodingState.CANCELLED
                for job in self._store.encoding_jobs()
            ):
                self._active = None
                return

            self._driver.discard(source)
            self._store.set_encoding_state(source, EncodingState.PENDING)
            self._active = None
            _LOG.info("Encoding paused for shutdown: source=%s", source)
