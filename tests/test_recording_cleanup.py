import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from configuration import load_config
from domain import Status
from recorder import Recorder
from storage import Store

_ROOT = Path(__file__).resolve().parents[1]


class RecordingCleanupTests(unittest.TestCase):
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
        self._recorder._attempts[identifier] = 1
        self._recorder._retry_at[identifier] = self._now

        with patch.object(
            self._recorder._stop_event, "wait", side_effect=lambda _: self._recorder.stop(),
        ):
            self._recorder.scheduler_loop()

        self.assertEqual(self._store.recordings(), [])
        self.assertNotIn(identifier, self._recorder._attempts)
        self.assertNotIn(identifier, self._recorder._retry_at)
        self.assertEqual(self._file.read_bytes(), b"recorded video")
