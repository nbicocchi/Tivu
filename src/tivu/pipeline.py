"""Independent verification and encoding workers."""

import logging

from .domain import EncodingPhase, RecordingFolder
from .probe_driver import InvalidVideo

_LOG = logging.getLogger(__name__)
_QUEUE_POLL_SECONDS = 2
_ENCODE_POLL_SECONDS = 0.2


class Pipeline:
    def __init__(self, files, encoder, settings, lock, stop, verify_gate):
        self._files = files
        self._encoder = encoder
        self._settings = settings
        self._lock = lock
        self._stop = stop
        self._verify_gate = verify_gate
        self._checking = None
        self._encoding = None
        self._cancelled = None
        self._rejected = set()
        self._failed = set()

    def activity(self):
        rows = []
        if self._checking is not None:
            rows.append(self._checking)

        if self._encoding is not None:
            # The encoder's input/output probes belong to its own phase.
            rows.append({
                **self._encoding, "phase": EncodingPhase.ENCODING,
                "progress": self._encoder.progress()["progress"],
            })

        return rows

    def stop_job(self, source):
        if self._encoding is None or self._encoding["source"] != source:
            return False

        self._cancelled = source
        return True

    def verify_loop(self):
        self._work(RecordingFolder.TO_VERIFY, self._verify_one)

    def encode_loop(self):
        try:
            self._encoder.clean_orphans()
        except OSError:
            _LOG.exception("Could not clean stale encoding files")

        self._work(RecordingFolder.TO_ENCODE, self._encode)

    def _work(self, folder, process):
        while not self._stop.is_set():
            try:
                for name in self._files.names(folder):
                    if self._stop.is_set():
                        return

                    try:
                        process(name)
                    except (OSError, RuntimeError):
                        _LOG.exception("Could not process %s in %s", name, folder.value)
            except OSError:
                _LOG.exception("Could not scan %s", folder.value)

            self._stop.wait(_QUEUE_POLL_SECONDS)

    def _verify_one(self, name):
        with self._verify_gate:
            if not self._stop.is_set():
                self._verify(name)

    def _verify(self, name):
        with self._lock:
            self._checking = {
                **self._files.details(name), "source": name,
                "phase": EncodingPhase.VERIFYING, "progress": None,
            }

        try:
            if self._files.verify(name, self._stop):
                with self._lock:
                    self._files.move(name, RecordingFolder.TO_VERIFY, RecordingFolder.TO_ENCODE)
        except InvalidVideo as error:
            _LOG.warning("Rejected recording %s: %s", name, error)
            with self._lock:
                self._files.reject(name)
        finally:
            with self._lock:
                self._checking = None

    def _encode(self, name):
        with self._lock:
            if name in self._rejected:
                self._reject(name)
                return

            if self._files.published(name):
                # Settle a publication interrupted after linking the output.
                self._publish_encoded(name)
                return

            if not self._settings["enabled"]:
                self._publish_original(name)
                return

            if name in self._failed:
                return

            self._encoding = {
                **self._files.details(name), "source": name, "output": name, "can_stop": True,
            }

        try:
            try:
                encoded = self._transcode(name)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                _LOG.exception("Encoding failed for %s", name)
                self._encoder.stop()
                with self._lock:
                    # Preserve input and diagnostics; retry a failed recipe after restart.
                    self._failed.add(name)
                    self._encoder.discard(name)
                return

            with self._lock:
                if encoded and self._cancelled != name and not self._stop.is_set():
                    self._publish_encoded(name)
                    return

            self._encoder.stop()
            with self._lock:
                if self._cancelled == name:
                    self._reject(name)
                else:
                    # Shutdown leaves the input queued for restart.
                    self._encoder.discard(name)
        finally:
            with self._lock:
                self._encoding = None
                self._cancelled = None

    def _transcode(self, name):
        job = {**self._settings, "source": name}
        with self._lock:
            self._encoder.start(job)

        while not self._stop.is_set():
            with self._lock:
                if self._cancelled == name:
                    return False

                if self._encoder.poll(job):
                    return True

            self._stop.wait(_ENCODE_POLL_SECONDS)

        return False

    def _reject(self, name):
        self._rejected.add(name)
        self._encoder.reject(name)
        self._rejected.remove(name)
        self._files.forget(name)

    def _publish_encoded(self, name):
        self._encoder.publish(name)
        self._files.forget(name)
        _LOG.info("Encoding published: source=%s", name)

    def _publish_original(self, name):
        self._files.move(name, RecordingFolder.TO_ENCODE, RecordingFolder.LIBRARY)
        self._files.forget(name)
