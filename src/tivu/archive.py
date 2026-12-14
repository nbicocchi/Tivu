"""Verify a snapshot of the finished archive."""

import logging

from .domain import EncodingPhase
from .probe_driver import InvalidVideo

_LOG = logging.getLogger(__name__)


class ArchiveService:
    def __init__(self, driver, lock, stop_event, verify_gate):
        self._driver = driver
        self._lock = lock
        self._stop = stop_event
        self._checking = None
        self._verify_gate = verify_gate

    def jobs(self):
        return [self._checking] if self._checking else []

    def _show_verification(self, video):
        with self._lock:
            self._checking = {
                "phase": EncodingPhase.VERIFYING, "progress": None, "source": video.name,
            }

    def _verify(self, videos):
        _LOG.info("Archive verification started: files=%d", len(videos))
        valid = 0
        removed = 0

        for video in videos:
            if self._stop.is_set():
                break

            self._show_verification(video)

            try:
                readable = self._driver.probe(video)
            except InvalidVideo as error:
                _LOG.warning("Could not verify %s: %s", video.name, error)
                if self._remove(video):
                    removed += 1

                continue
            except (OSError, RuntimeError) as error:
                # A failed probe launch or timeout does not establish that the video is bad.
                _LOG.warning("Could not verify %s: %s", video.name, error)
                continue

            if readable and self._driver.unchanged(video):
                valid += 1

        _LOG.info("Archive verification finished: valid=%d removed=%d", valid, removed)

    def _remove(self, video):
        with self._lock:
            if self._stop.is_set() or not self._driver.unchanged(video):
                return False

            try:
                self._driver.delete(video)
            except OSError:
                _LOG.exception("Could not clean archive file %s", video.name)

            return not self._driver.unchanged(video)

    def run(self):
        with self._verify_gate:
            try:
                self._verify(self._driver.videos())
            finally:
                with self._lock:
                    self._checking = None
