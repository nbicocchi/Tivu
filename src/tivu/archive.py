"""Verify and encode a snapshot of the finished archive."""

import logging

from .archive_driver import InvalidVideo
from .domain import EncodingPhase

_LOG = logging.getLogger(__name__)
_ENCODING_POLL_SECONDS = 0.2


class ArchiveService:
    def __init__(self, driver, encoder, lock, stop_event):
        self._driver = driver
        self._encoder = encoder
        self._lock = lock
        self._stop = stop_event
        self._checking = None

    def jobs(self):
        rows = self._encoder.jobs()
        if self._checking:
            rows.insert(0, self._checking)

        return rows

    def _show_verification(self, video):
        with self._lock:
            self._checking = {
                "phase": EncodingPhase.VERIFYING, "progress": None, "source": video.name,
            }

    def _verify(self, videos):
        _LOG.info("Archive verification started: files=%d", len(videos))
        valid = []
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
                valid.append(video)

        _LOG.info("Archive verification finished: valid=%d removed=%d", len(valid), removed)
        return valid

    def _remove(self, video):
        with self._lock:
            if self._stop.is_set() or not self._driver.unchanged(video):
                return False

            try:
                self._driver.delete(video)
                self._encoder.forget(video.name)
            except OSError:
                _LOG.exception("Could not clean archive file %s", video.name)

            return not self._driver.unchanged(video)

    def _encode(self, valid):
        with self._lock:
            remaining = {
                video.name: video for video in valid if self._driver.unchanged(video)
            }
            self._encoder.queue(video.name for video in remaining.values() if video.is_capture)
            pending = [name for name in self._encoder.pending() if name in remaining]

        if not pending:
            return

        _LOG.info("Encoding batch started: files=%d", len(pending))

        for source in pending:
            if self._stop.is_set():
                return

            while not self._stop.is_set():
                with self._lock:
                    if not self._encoder.tick(source):
                        break

                self._stop.wait(_ENCODING_POLL_SECONDS)

        if not self._stop.is_set():
            _LOG.info("Encoding batch finished")

    def run(self):
        try:
            with self._lock:
                protected = self._encoder.recover()

            videos = [video for video in self._driver.videos() if video.name not in protected]
            valid = self._verify(videos)

            if not self._stop.is_set():
                with self._lock:
                    self._checking = None

                self._encode(valid)
        finally:
            with self._lock:
                self._checking = None
                self._encoder.stop()
