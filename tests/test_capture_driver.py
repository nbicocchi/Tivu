import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.capture_driver import CaptureDriver
from tivu.domain import Status


class CaptureDriverTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._directory = Path(temporary.name)
        self._driver = CaptureDriver({"container": "ts"}, temporary.name, "UTC")
        self._output = self._directory / "video.ts"
        self._output.write_bytes(b"video")
        self._process = Mock()
        self._process.poll.return_value = 0
        self._info = {
            "streams": [{"codec_type": "video", "width": 64, "height": 64, "duration": "60"}],
            "format": {"duration": "60"},
        }

    def _capture(self):
        with patch("tivu.capture_driver.subprocess.Popen", return_value=self._process) as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._output.name,
            )

        self.assertIn("-t", launch.call_args.args[0])
        return capture

    def _probe(self, info):
        return patch("tivu.capture_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=info)))

    def test_empty_capture_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            driver = CaptureDriver({"container": "ts"}, temporary, "UTC")
            output = Path(temporary) / "empty.ts"
            output.touch()
            process = Mock()
            process.poll.return_value = 0

            with patch("tivu.capture_driver.subprocess.Popen", return_value=process):
                capture = driver.start({"url": "https://example.com", "end": time.time() + 60}, output.name)

            with self.assertLogs("tivu.capture_driver", level="ERROR"):
                self.assertNotEqual(capture.poll(), 0)

    def test_nonempty_capture(self):
        capture = self._capture()

        with self._probe(self._info):
            self.assertEqual(capture.poll(), 0)

    def test_bad_metadata_fails(self):
        changes = (
            {"format": {"duration": "10"}},
            {"format": {"duration": "57.9"}},
            {"format": {"duration": "62.1"}},
            {"format": {"duration": "nan"}},
            {"format": {"duration": "inf"}},
            {"format": {"duration": "0"}},
            {"streams": []},
            {"streams": [{"codec_type": "audio"}]},
            {"streams": [{"codec_type": "video", "width": 0, "height": 0}]},
            {"streams": [{**self._info["streams"][0], "duration": "1"}]},
        )

        for change in changes:
            with self.subTest(change=change):
                capture = self._capture()
                info = {**self._info, **change}

                with (
                    self._probe(info),
                    self.assertLogs("tivu.capture_driver", level="ERROR"),
                ):
                    self.assertNotEqual(capture.poll(), 0)

    def test_duration_tolerance(self):
        for duration in ("58.1", "60.04", "61.9"):
            with self.subTest(duration=duration):
                capture = self._capture()
                info = {**self._info, "format": {"duration": duration}}

                with self._probe(info):
                    self.assertEqual(capture.poll(), 0)

    def test_missing_stream_duration(self):
        for duration in (None, "N/A"):
            with self.subTest(duration=duration):
                capture = self._capture()
                video = {**self._info["streams"][0], "duration": duration}
                info = {**self._info, "streams": [video]}

                with self._probe(info):
                    self.assertEqual(capture.poll(), 0)

    def test_short_at_deadline_fails(self):
        capture = self._capture()
        capture.stop(Status.COMPLETED)
        info = {**self._info, "format": {"duration": "1"}}

        with (
            self._probe(info),
            self.assertLogs("tivu.capture_driver", level="ERROR"),
        ):
            self.assertNotEqual(capture.poll(), 0)

    def test_unreadable_capture(self):
        failures = (
            RuntimeError("FFprobe failed: Invalid data"),
            RuntimeError("FFprobe timed out"),
            FileNotFoundError("ffprobe"),
        )

        for failure in failures:
            with self.subTest(failure=failure):
                capture = self._capture()

                with (
                    patch("tivu.capture_driver.MediaProbe", side_effect=failure),
                    self.assertLogs("tivu.capture_driver", level="ERROR"),
                ):
                    self.assertNotEqual(capture.poll(), 0)

    def test_cancel_skips_probe(self):
        capture = self._capture()
        capture.stop(Status.CANCELLED)

        with patch("tivu.capture_driver.MediaProbe") as probe:
            self.assertEqual(capture.poll(), 0)

        probe.assert_not_called()

    def test_probe_does_not_block(self):
        capture = self._capture()

        with patch("tivu.capture_driver.subprocess.Popen") as launch:
            launch.return_value.poll.return_value = None
            self.assertIsNone(capture.poll())
            self.assertIsNone(capture.poll())
            capture.stop(Status.CANCELLED)

    def test_cancel_pending_probe(self):
        capture = self._capture()
        capture.stop(Status.COMPLETED)
        probe = Mock()
        probe.poll.return_value = None

        with patch("tivu.capture_driver.MediaProbe", return_value=probe):
            self.assertIsNone(capture.poll())
            capture.stop(Status.CANCELLED)

        probe.stop.assert_called_once()
        self.assertEqual(capture.reason, Status.CANCELLED)

