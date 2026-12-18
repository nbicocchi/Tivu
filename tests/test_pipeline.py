import tempfile
import time
import unittest
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.domain import DEFAULT_ENCODING, RecordingFolder
from tivu.encoding_driver import EncodingDriver
from tivu.recorder import Recorder

_TIMEOUT = 5
_POLL_SECONDS = 0.02
_NAME = "video.mkv"


class PipelineTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self._config = load_config(files("tivu") / "config.toml")
        for key in ("database", "cache_directory", "recordings_directory"):
            self._config["storage"][key] = str(root / key)

        self._config["encoding"].update(enabled=True, command=DEFAULT_ENCODING["command"].copy())
        self._recorder = Recorder(self._config)
        self._directory = Path(self._config["storage"]["recordings_directory"])
        self._queued = self._directory / RecordingFolder.TO_ENCODE.value / _NAME
        self._published = self._directory / _NAME

    @contextmanager
    def _encoder(self):
        worker = Thread(target=self._recorder.encode_loop)
        worker.start()
        try:
            yield
        finally:
            self._recorder.stop()
            worker.join(_TIMEOUT)
            self.assertFalse(worker.is_alive())

    def _wait_removed(self):
        deadline = time.monotonic() + _TIMEOUT
        while self._queued.exists() and time.monotonic() < deadline:
            time.sleep(_POLL_SECONDS)

        self.assertFalse(self._queued.exists())

    def test_restart_keeps_queues(self):
        verifying = self._directory / RecordingFolder.TO_VERIFY.value / _NAME
        downloading = self._directory / RecordingFolder.DOWNLOADING.value / _NAME
        for path in (verifying, self._queued, downloading, self._published):
            path.write_bytes(b"video")

        Recorder(self._config)

        self.assertFalse(downloading.exists())
        for path in (verifying, self._queued, self._published):
            self.assertEqual(path.read_bytes(), b"video")

    def test_resume_publication(self):
        self._queued.write_bytes(b"original")
        temporary = self._queued.with_suffix(".mkv.encoding")
        temporary.write_bytes(b"encoded")
        self._published.hardlink_to(temporary)

        with self._encoder():
            self._wait_removed()

        self.assertEqual(self._published.read_bytes(), b"encoded")
        self.assertEqual(list(self._queued.parent.iterdir()), [])

    def test_failure_keeps_input(self):
        self._queued.write_bytes(b"original")
        temporary = self._queued.with_suffix(".mkv.encoding")
        temporary.write_bytes(b"partial")
        log = self._queued.with_suffix(".mkv.encoding.log")
        log.write_text("diagnostic")
        with (
            patch.object(EncodingDriver, "start") as start,
            patch.object(EncodingDriver, "poll", side_effect=RuntimeError("Encoder failed")),
            self.assertLogs("tivu.pipeline", level="ERROR"),
        ):
            self._recorder._pipeline._encode(_NAME)

        self.assertEqual(self._queued.read_bytes(), b"original")
        self.assertEqual(log.read_text(), "diagnostic")
        self.assertFalse(temporary.exists())
        self.assertFalse(self._published.exists())
        start.assert_called_once()

        # A failed recipe is retried only after restart.
        with patch.object(EncodingDriver, "start") as start:
            self._recorder._pipeline._encode(_NAME)
        start.assert_not_called()

    def test_stop_discards_encode(self):
        self._queued.write_bytes(b"original")
        self._queued.with_suffix(".mkv.encoding").write_bytes(b"partial")
        started = Event()

        with (
            patch.object(EncodingDriver, "start", side_effect=lambda _: started.set()),
            patch.object(EncodingDriver, "poll", return_value=None),
            self._encoder(),
        ):
            self.assertTrue(started.wait(_TIMEOUT))
            self._recorder.stop_recording({"source": _NAME, "action": "discard"})
            self._wait_removed()

        self.assertEqual(list(self._queued.parent.iterdir()), [])
        self.assertFalse(self._published.exists())

    def test_stop_keeps_original(self):
        self._queued.write_bytes(b"original")
        for suffix in (".mkv.encoding", ".mkv.encoding.log"):
            self._queued.with_suffix(suffix).write_bytes(b"encoding attempt")
        started = Event()

        with (
            patch.object(EncodingDriver, "start", side_effect=lambda _: started.set()),
            patch.object(EncodingDriver, "poll", return_value=None),
            patch.object(EncodingDriver, "stop") as stop,
            self._encoder(),
        ):
            self.assertTrue(started.wait(_TIMEOUT))
            self._recorder.stop_recording({"source": _NAME, "action": "keep"})
            self._wait_removed()
            stop.assert_called_once()

        self.assertEqual(self._published.read_bytes(), b"original")
        self.assertEqual(list(self._queued.parent.iterdir()), [])

    def test_shutdown_keeps_queue(self):
        self._queued.write_bytes(b"original")
        started = Event()
        with (
            patch.object(EncodingDriver, "start", side_effect=lambda _: started.set()),
            patch.object(EncodingDriver, "poll", return_value=None),
            self._encoder(),
        ):
            self.assertTrue(started.wait(_TIMEOUT))

        self.assertEqual(self._queued.read_bytes(), b"original")
        self.assertFalse(self._published.exists())

    def test_disabled_publishes(self):
        self._config["encoding"]["enabled"] = False
        self._recorder = Recorder(self._config)
        self._queued.write_bytes(b"original")

        with patch.object(EncodingDriver, "start") as start, self._encoder():
            self._wait_removed()

        start.assert_not_called()
        self.assertEqual(self._published.read_bytes(), b"original")
