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
        self._driver = CaptureDriver(temporary)
        self._process = Mock()
        self._process.poll.return_value = 0
        self._part = self._directory / "downloading" / self._driver.filename({"name": "Video"})
        self._probe = self.enterContext(
            patch("tivu.capture_driver.MediaProbe"),
        ).return_value
        self._probe.poll.return_value = {"streams": [
            {"index": 0, "codec_type": "video", "width": 1024, "height": 576},
        ]}

    def _capture(self):
        with patch("tivu.capture_driver.subprocess.Popen", return_value=self._process) as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            self.assertIsNone(capture.poll())

        self.assertIn("-t", launch.call_args.args[0])
        self.assertEqual(launch.call_args.args[0][-1], str(self._part))
        self._command = launch.call_args.args[0]
        return capture

    def test_highest_resolution(self):
        self._probe.poll.return_value = {"streams": [
            {"index": 0, "codec_type": "video", "width": 1024, "height": 576},
            {"index": 1, "codec_type": "video", "width": 512, "height": 288},
            {"index": 2, "codec_type": "video", "width": 768, "height": 432},
            {"index": 3, "codec_type": "video", "width": 1280, "height": 720},
            {"index": 4, "codec_type": "video", "width": 1920, "height": 1080},
            {"index": 5, "codec_type": "audio"},
            {"index": 6, "codec_type": "video", "width": 3840, "height": 2160},
        ]}
        self._capture()
        maps = [self._command[i + 1] for i, arg in enumerate(self._command) if arg == "-map"]
        self.assertEqual(maps, ["0:6", "0:5"])
        self.assertEqual(self._command[self._command.index("-c") + 1], "copy")

    def test_best_audio_only(self):
        audio = {"codec_type": "audio"}
        self._probe.poll.return_value["streams"].extend([
            {**audio, "index": 1, "channels": 1, "bit_rate": "320000"},
            {**audio, "index": 2, "channels": 2, "bit_rate": "N/A", "sample_rate": "96000"},
            {**audio, "index": 3, "channels": 2, "bit_rate": "128000", "sample_rate": "96000"},
            {**audio, "index": 4, "channels": 2, "bit_rate": "192000", "sample_rate": "44100"},
            {**audio, "index": 5, "channels": 2, "bit_rate": "192000", "sample_rate": "48000"},
        ])
        self._capture()
        maps = [self._command[i + 1] for i, arg in enumerate(self._command) if arg == "-map"]
        self.assertEqual(maps, ["0:0", "0:5"])

    def test_capture_without_audio(self):
        self._capture()
        maps = [self._command[i + 1] for i, arg in enumerate(self._command) if arg == "-map"]
        self.assertEqual(maps, ["0:0"])

    def test_bitrate_breaks_tie(self):
        video = {"codec_type": "video", "width": 1280, "height": 720}
        self._probe.poll.return_value = {"streams": [
            {**video, "index": 0, "bit_rate": "2000000"},
            {**video, "index": 2, "tags": {"variant_bitrate": "4000000"}},
            {**video, "index": 3},
        ]}
        self._capture()
        self.assertEqual(self._command[self._command.index("-map") + 1], "0:2")

    def test_probe_does_not_block(self):
        self._probe.poll.return_value = None
        with patch("tivu.capture_driver.subprocess.Popen") as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            self.assertIsNone(capture.poll())
            launch.assert_not_called()
            capture.stop(Status.CANCELLED)
            self.assertEqual(capture.poll(), 0)
            self._probe.stop.assert_called()
            launch.assert_not_called()

    def test_probe_failure(self):
        self._probe.poll.side_effect = RuntimeError("FFprobe timed out")
        with patch("tivu.capture_driver.subprocess.Popen") as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            with self.assertLogs("tivu.capture_driver", level="ERROR"):
                self.assertEqual(capture.poll(), 1)
            self.assertEqual(capture.poll(), 1)
            self._probe.stop.assert_called_once()
            launch.assert_not_called()

    def test_probe_deadline(self):
        self._probe.poll.return_value = None
        with patch("tivu.capture_driver.subprocess.Popen") as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            capture.stop(Status.COMPLETED)
            self.assertEqual(capture.poll(), 1)
            self._probe.stop.assert_called_once()
            launch.assert_not_called()

    def test_capture_launch_failure(self):
        with patch("tivu.capture_driver.subprocess.Popen", side_effect=OSError("Cannot start")):
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            with self.assertLogs("tivu.capture_driver", level="ERROR"):
                self.assertEqual(capture.poll(), 1)
            self._probe.stop.assert_called_once()

    def test_ignore_unreadable_video(self):
        self._probe.poll.return_value["streams"].extend([
            {"index": 1, "codec_type": "video"},
            {"index": 2, "codec_type": "video", "width": 0, "height": 720},
            {"index": 3, "codec_type": "video", "width": 3840, "height": 2160,
             "disposition": {"attached_pic": 1}},
        ])
        self._capture()
        self.assertEqual(self._command[self._command.index("-map") + 1], "0:0")

    def test_missing_video_fails(self):
        self._probe.poll.return_value = {"streams": [{"codec_type": "audio", "index": 0}]}
        with patch("tivu.capture_driver.subprocess.Popen") as launch:
            capture = self._driver.start(
                {"url": "https://example.com", "end": time.time() + 60}, self._part.name,
            )
            with self.assertLogs("tivu.capture_driver", level="ERROR"):
                self.assertEqual(capture.poll(), 1)
            launch.assert_not_called()

    def test_complete_handoff(self):
        capture = self._capture()
        self._part.write_bytes(b"video")
        log = self._part.with_suffix(".mkv.log")
        log.write_text("diagnostic")
        self.assertEqual(capture.poll(), 0)
        self.assertEqual(list((self._directory / "to_verify").iterdir()), [])
        capture.complete()
        self.assertFalse(self._part.exists())
        self.assertFalse(log.exists())
        complete = self._directory / "to_verify" / self._part.name
        self.assertEqual(complete.read_bytes(), b"video")
        self.assertEqual(complete.with_suffix(".mkv.log").read_text(), "diagnostic")

    def test_discard_stale_parts(self):
        orphan_log = self._part.with_name("orphan.mkv.log")
        keep = self._directory / "notes.txt"
        nested = self._part.parent / "stale"
        nested.mkdir()

        for path in (self._part, orphan_log, keep, nested / "leftover"):
            path.touch()

        (self._part.parent / "link").symlink_to(keep)
        self._driver.discard_parts()

        self.assertEqual(list(self._part.parent.iterdir()), [])
        self.assertTrue(keep.exists())

    def test_empty_capture_fails(self):
        capture = self._capture()
        self._part.touch()
        with self.assertRaisesRegex(ValueError, "no recording data"):
            capture.complete()

    def test_capture_logs_cause(self):
        capture = self._capture()
        self._process.poll.return_value = 1
        self._part.with_suffix(".mkv.log").write_text("Connection timed out\n")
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
