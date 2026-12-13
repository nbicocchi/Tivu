import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.capture_driver import CaptureDriver
from tivu.domain import Status
from tivu.probe_driver import check_video


class CaptureDriverTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self._directory = Path(temporary)
        self._driver = CaptureDriver({"container": "ts"}, temporary)
        self._process = Mock()
        self._process.poll.return_value = 0
        self._part = self._directory / self._driver.filename({"name": "Video"})

    def _capture(self):
        with patch("tivu.capture_driver.subprocess.Popen", return_value=self._process) as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )

        self.assertIn("-t", launch.call_args.args[0])
        return capture

    def test_complete_handoff(self):
        capture = self._capture()
        self._part.write_bytes(b"video")
        self.assertEqual(capture.poll(), 0)
        self.assertTrue(self._part.exists())
        capture.complete()
        self.assertFalse(self._part.exists())
        complete, = self._directory.glob("*_complete.ts")
        self.assertEqual(complete.read_bytes(), b"video")

    def test_empty_capture_fails(self):
        capture = self._capture()
        self._part.touch()
        with self.assertRaisesRegex(ValueError, "no recording data"):
            capture.complete()

    def test_capture_logs_cause(self):
        capture = self._capture()
        self._process.poll.return_value = 1
        self._part.with_suffix(".ts.log").write_text("Connection timed out\n")
        with self.assertLogs("tivu.capture_driver", level="ERROR") as logs:
            self.assertEqual(capture.poll(), 1)
        self.assertIn("Connection timed out", logs.output[-1])

    def test_cancel_beats_deadline(self):
        capture = self._capture()
        capture.stop(Status.COMPLETED)
        capture.stop(Status.CANCELLED)
        self.assertEqual(capture.reason, Status.CANCELLED)

    def test_verify_video(self):
        video = {"codec_type": "video", "width": 64, "height": 64}
        check_video({"streams": [video]})

        for streams in ([], [{**video, "width": 0}]):
            with self.subTest(streams=streams), self.assertRaises(ValueError):
                check_video({"streams": streams})
