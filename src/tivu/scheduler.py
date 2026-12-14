"""Capture lifecycle, retries, and retention coordination."""

import logging
import time

from .domain import Status, StopAction

_LOG = logging.getLogger(__name__)
_SCHEDULER_POLL_SECONDS = 0.5
_SHUTDOWN_POLL_SECONDS = 0.1
_RETRY_DELAY_SECONDS = 5
_CLEAN_EXIT = 0
_STOPPED_ERROR = "Daemon stopped; partial file removed"
_CAPACITY_ERROR = "Recording start missed: parallel recording limit reached"
_STORAGE_POLL_SECONDS = 10


class Scheduler:
    def __init__(self, settings, store, captures, storage, lock, stop_event, pipeline):
        self._settings = settings
        self._store = store
        self._captures = captures
        self._storage = storage
        self._lock = lock
        self._stop_event = stop_event
        self._pipeline = pipeline
        self._storage_due = 0
        self._active = {}
        self._keep = set()
        self._attempts = {}
        self._retry_at = {}
        now = time.time()
        self._captures.discard_parts()

        # A previous daemon may have died before disposing its last capture attempt.
        for row in self._store.recordings():
            if not row["file"] or row["status"] not in (Status.RECORDING, Status.SCHEDULED):
                continue

            if not self._discard(row["file"]):
                raise OSError("Could not clean interrupted recording")

        self._store.recover(now)
        self._store.expire(now)
        self._prune_recordings()

    def reset(self):
        # Serialize reset with capture startup; never orphan a running process.
        with self._lock:
            if self._active:
                raise ValueError("Stop all recordings before resetting the guide")

            self._store.reset()
            self._attempts.clear()
            self._retry_at.clear()

    def stop_recording(self, recording_id, source, action):
        # Serialize Stop with capture handoff and encoded publication.
        with self._lock:
            if recording_id is None and source is not None and self._pipeline.stop_job(source, action):
                return

            row = self._store.recording(recording_id) if recording_id is not None else None

            if row is None and source is not None:
                row = next((row for row in self._store.recordings() if row["file"] == source), None)

            if row is not None:
                recording_id = row["id"]

            active = self._active.get(recording_id)

            if action == StopAction.KEEP:
                if active is None or row["status"] != Status.RECORDING:
                    raise ValueError("No active capture to keep")

                active[1].stop(Status.COMPLETED)
                self._keep.add(recording_id)
                return

            if row and active is not None:
                if row["status"] != Status.CANCELLED:
                    self._store.cancel(recording_id)

                active[1].stop(Status.CANCELLED)
                return

            if row and row["status"] in (Status.SCHEDULED, Status.RECORDING):
                self._store.cancel(recording_id)
                return

            raise ValueError("Recording not found or no longer active")

    def _launch(self, row):
        filename = self._captures.filename(row)

        with self._lock, self._store.claim(row["id"], filename) as claimed:
            if not claimed:
                return

            try:
                capture = self._captures.start(claimed, filename)
            except OSError:
                self._discard(filename)
                raise

            self._active[row["id"]] = (claimed["end"], capture)
            _LOG.info("Recording started: id=%s end=%s", row["id"], claimed["end"])

    def _stop_reason(self, recording_id, end, now):
        row = self._store.recording(recording_id)

        if row["status"] == Status.CANCELLED:
            return Status.CANCELLED

        if recording_id in self._keep:
            return None

        if self._stop_event.is_set():
            return Status.INTERRUPTED

        if now >= end:
            return Status.COMPLETED

        return None

    def _exit_status(self, recording_id, end, capture, code, now):
        # Let verification decide whether a retained partial file is playable.
        if recording_id in self._keep and capture.reason != Status.CANCELLED:
            return Status.COMPLETED

        if capture.reason:
            if code != _CLEAN_EXIT and capture.reason == Status.COMPLETED:
                return Status.FAILED

            return capture.reason

        # Finished captures are checked by the verification worker.
        if code == _CLEAN_EXIT:
            return Status.COMPLETED

        self._attempts[recording_id] = self._attempts.get(recording_id, 0) + 1
        self._retry_at[recording_id] = now + _RETRY_DELAY_SECONDS

        if self._attempts[recording_id] <= self._settings["reconnect_attempts"] and now < end:
            return Status.SCHEDULED

        return Status.FAILED

    def _exit_error(self, status, code):
        if status in (Status.COMPLETED, Status.CANCELLED):
            return None

        if status == Status.INTERRUPTED:
            return _STOPPED_ERROR

        return f"Capture failed (code {code})"

    def _poll_active(self, now):
        for recording_id, (end, capture) in list(self._active.items()):
            reason = self._stop_reason(recording_id, end, now)

            if reason:
                capture.stop(reason)

            code = capture.poll()

            if code is None:
                continue

            del self._active[recording_id]
            status = self._exit_status(recording_id, end, capture, code, now)
            self._keep.discard(recording_id)
            error = self._exit_error(status, code)
            if status == Status.COMPLETED:
                try:
                    capture.complete()
                except (OSError, ValueError) as failure:
                    _LOG.error("Could not complete capture %s: %s", recording_id, failure)
                    status, error = Status.FAILED, str(failure)

            self._store.finish(recording_id, status, error)
            self._finish_capture(recording_id, status)

    def _discard(self, filename):
        try:
            self._captures.discard(filename)
            return True
        except OSError:
            _LOG.exception("Could not remove partial recording %s", filename)
            return False

    def _finish_capture(self, recording_id, status):
        # Cancellation may win while FFmpeg is exiting; retain only finished files.
        row = self._store.recording(recording_id)

        if row["status"] == Status.CANCELLED:
            status = Status.CANCELLED

        if status != Status.COMPLETED and row["file"]:
            self._discard(row["file"])

        # Report transitions once, not on every scheduler poll.
        level = logging.INFO

        if status == Status.SCHEDULED:
            level = logging.WARNING
        elif status == Status.FAILED:
            level = logging.ERROR

        _LOG.log(level, "Recording finished: id=%s status=%s", recording_id, status.value)

        if status == Status.SCHEDULED:
            _LOG.warning(
                "Recording retry scheduled: id=%s attempt=%s retry_at=%s",
                recording_id, self._attempts[recording_id], self._retry_at[recording_id],
            )

    def _launch_due(self, now):
        self._store.expire(now)

        for row in self._store.due(now):
            if len(self._active) >= self._settings["max_parallel"]:
                # Reject missed starts; reconnects already captured the beginning.
                if row["id"] not in self._attempts:
                    self._store.finish(row["id"], Status.MISSED, _CAPACITY_ERROR)
                    _LOG.warning("Recording missed: id=%s reason=%s", row["id"], _CAPACITY_ERROR)

                continue

            if now < self._retry_at.get(row["id"], 0):
                continue

            try:
                self._launch(row)
            except OSError as error:
                _LOG.exception("Could not start recording: id=%s", row["id"])
                self._store.finish(row["id"], Status.FAILED, str(error))

    def scheduler_loop(self):
        # Drain active captures before the process exits.
        while not self._stop_event.is_set() or self._active:
            now = time.time()
            with self._lock:
                self._poll_active(now)
                self._prune_recordings()

            if self._stop_event.is_set():
                time.sleep(_SHUTDOWN_POLL_SECONDS)
                continue

            self._clean_storage()
            self._launch_due(now)
            self._stop_event.wait(_SCHEDULER_POLL_SECONDS)

    def _prune_recordings(self):
        # Keep cancelled captures until their process exits.
        protected = set(self._active)

        for row in self._store.recordings():
            if row["id"] in self._active or not row["file"]:
                continue

            if (
                row["status"] not in (Status.SCHEDULED, Status.RECORDING, Status.COMPLETED)
                and not self._discard(row["file"])
            ):
                protected.add(row["id"])

        for recording_id in self._store.prune_recordings(tuple(protected)):
            self._attempts.pop(recording_id, None)
            self._retry_at.pop(recording_id, None)

    def protected_files(self):
        # Cancellation updates SQLite before FFmpeg stops writing.
        return {
            row["file"] for row in self._store.recordings()
            if row["file"] and (row["status"] == Status.RECORDING or row["id"] in self._active)
        }

    def _clean_storage(self):
        if time.monotonic() < self._storage_due:
            return

        # Cleanup shares the capture thread, so startup cannot race deletion.
        with self._lock:
            self._storage.clean(self.protected_files())
        self._storage_due = time.monotonic() + _STORAGE_POLL_SECONDS
