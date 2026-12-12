import tempfile
import time
import unittest
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.domain import Status
from tivu.recorder import Recorder
from tivu.storage import Store

_ROOT = files("tivu")


class RecordingCleanupTests(unittest.TestCase):
    def test_ids_survive_cleanup(self):
        previous = self._add(Status.COMPLETED)
        self._store.prune_recordings()
        current = self._add(Status.SCHEDULED)

        self.assertGreater(current, previous)

        with self.assertRaises(ValueError):
            self._recorder.cancel(previous)

        self.assertEqual(self._store.recording(current)["status"], Status.SCHEDULED)

    def test_ids_survive_reopen(self):
        previous = self._add(Status.COMPLETED)
        self._store.prune_recordings()
        reopened = Store(self._config["storage"]["database"])
        current = reopened.add_recording(
            "New", "https://example.com/live", self._now, self._now + 60, self._now,
        )

        self.assertGreater(current, previous)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._config = load_config(_ROOT / "config.toml")

        for key in ("database", "recordings_directory", "cache_directory"):
            self._config["storage"][key] = str(Path(temp.name) / key)

        self._store = Store(self._config["storage"]["database"])
        self._recorder = Recorder(self._config, store=self._store)
        self._now = time.time()
        self._file = Path(self._config["storage"]["recordings_directory"]) / "retained.ts"
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_bytes(b"recorded video")

    def _add(self, status):
        identifier = self._store.add_recording(
            status.value, "https://example.com/live",
            self._now + 3600, self._now + 7200, self._now,
        )
        self._store.finish(identifier, status)
        return identifier

    def test_prune_terminal_only(self):
        identifiers = {status: self._add(status) for status in Status}
        removed = self._store.prune_recordings()
        pending = {Status.SCHEDULED, Status.RECORDING}
        self.assertEqual(set(removed), {
            identifier for status, identifier in identifiers.items() if status not in pending
        })
        self.assertEqual(
            {row["status"] for row in self._store.recordings()}, pending,
        )
        self.assertEqual(self._file.read_bytes(), b"recorded video")

    def test_keep_cancelled_capture(self):
        identifier = self._add(Status.CANCELLED)
        self.assertEqual(self._store.prune_recordings([identifier]), [])
        self.assertIsNotNone(self._store.recording(identifier))
        self.assertEqual(self._store.prune_recordings(), [identifier])

    def test_startup_removes_history(self):
        for status in (Status.COMPLETED, Status.FAILED, Status.MISSED, Status.CANCELLED):
            self._add(status)

        pending = self._add(Status.SCHEDULED)
        restarted = Recorder(self._config, store=self._store)
        self.assertEqual([row["id"] for row in restarted.state()["recordings"]], [pending])
        self.assertEqual(self._file.read_bytes(), b"recorded video")

    def test_scheduler_prunes_history(self):
        identifier = self._add(Status.COMPLETED)
        scheduler = self._recorder._scheduler
        scheduler._attempts[identifier] = 1
        scheduler._retry_at[identifier] = self._now

        with patch.object(
            self._recorder._stop_event, "wait", side_effect=lambda _: self._recorder.stop(),
        ):
            self._recorder.scheduler_loop()

        self.assertEqual(self._store.recordings(), [])
        self.assertNotIn(identifier, scheduler._attempts)
        self.assertNotIn(identifier, scheduler._retry_at)
        self.assertEqual(self._file.read_bytes(), b"recorded video")
