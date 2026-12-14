import copy
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.encoding_driver import EncodingDriver

_SOURCE = "video.mkv"
_JOB = {"source": _SOURCE, "encoder": "libx264", "quality": 26}


class EncodingDriverTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self._queue = root / "to_encode"
        self._queue.mkdir()
        self._driver = EncodingDriver(self._queue, library=root)
        self.addCleanup(self._driver.stop)
        self._source = self._queue / _SOURCE
        self._output = root / _SOURCE
        self._temp = self._source.with_suffix(".mkv.encoding")
        self._log = self._source.with_suffix(".mkv.encoding.log")
        self._info = {
            "streams": [
                {"codec_type": "video", "width": 64, "height": 64,
                 "avg_frame_rate": "25/1", "field_order": "progressive"},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
            ],
            "format": {"duration": "60"},
        }

    def test_quality_commands(self):
        for encoder, option in (("libx264", "-crf"), ("hevc_nvenc", "-cq")):
            with (
                self.subTest(encoder=encoder),
                patch("tivu.encoding_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=self._info))),
                patch.object(self._driver, "_spawn") as spawn,
            ):
                job = {**_JOB, "encoder": encoder}
                self._driver.start(job)
                self._driver.poll(job)
                command = spawn.call_args.args[1]

            self.assertEqual(command[command.index(option) + 1], str(job["quality"]))
            self.assertEqual(command[command.index("-c:a") + 1], "copy")
            self.assertEqual(command[command.index("-fps_mode") + 1], "passthrough")

    def test_reject_interlaced(self):
        self._info["streams"][0]["field_order"] = "tt"
        with (
            patch("tivu.encoding_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=self._info))),
            patch.object(self._driver, "_spawn") as spawn,
            self.assertRaisesRegex(ValueError, "Interlaced"),
        ):
            self._driver.start(_JOB)
            self._driver.poll(_JOB)

        spawn.assert_not_called()

    def test_verify_properties(self):
        self._driver._source_info = self._info
        for key, value in (("width", 128), ("height", 128), ("avg_frame_rate", "30/1")):
            changed = copy.deepcopy(self._info)
            changed["streams"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self._driver._check_metadata(changed)

        with self.assertRaisesRegex(ValueError, "stream count"):
            self._driver._check_metadata({"streams": self._info["streams"][:1]})

    def test_verify_uses_metadata(self):
        self._driver._source_info = self._info
        shorter = {**self._info, "format": {"duration": "30"}}
        self._driver._probe = Mock(poll=Mock(return_value=shorter))
        with patch.object(self._driver, "_spawn") as spawn:
            self.assertTrue(self._driver.poll(_JOB))

        spawn.assert_not_called()

    def test_publish_resumes(self):
        self._source.write_bytes(b"original")
        self._temp.write_bytes(b"encoded")
        self._output.hardlink_to(self._temp)

        self._driver.publish(_SOURCE)
        self._driver.publish(_SOURCE)

        self.assertEqual(list(self._queue.iterdir()), [])
        self.assertEqual(self._output.read_bytes(), b"encoded")

    def test_reject_keeps_publication(self):
        for path in (self._source, self._temp, self._log, self._output):
            path.write_bytes(b"video")

        self._driver.reject(_SOURCE)
        self._driver.reject(_SOURCE)

        self.assertEqual(list(self._queue.iterdir()), [])
        self.assertEqual(self._output.read_bytes(), b"video")

    def test_reject_external_paths(self):
        for source in ("../video.mkv", "/video.mkv"):
            with self.subTest(source=source), self.assertRaises(PermissionError):
                self._driver.start({**_JOB, "source": source})

    def test_process_error_detail(self):
        self._log.write_text("No capable devices found")
        for code, detail in ((1, "No capable devices"), (-signal.SIGSEGV, "SIGSEGV")):
            self._driver._process = Mock(poll=Mock(return_value=code))
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, detail):
                self._driver.poll(_JOB)

    def test_discard_keeps_log(self):
        self._log.write_text("Encoder failure")
        self._temp.touch()

        self._driver.discard(_SOURCE)

        self.assertFalse(self._temp.exists())
        self.assertEqual(self._log.read_text(), "Encoder failure")

    def test_progress_chunks(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        pipe = self.enterContext(os.fdopen(reader, "rb"))
        process = Mock(stdout=pipe, poll=Mock(return_value=None))
        with (
            patch("tivu.encoding_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=self._info))),
            patch("tivu.encoding_driver.subprocess.Popen", return_value=process),
        ):
            self._driver.start(_JOB)
            self._driver.poll(_JOB)

        os.write(writer, b"frame=12\nout_time_us=150")
        self._driver.poll(_JOB)
        self.assertEqual(self._driver.progress()["progress"], 0)

        os.write(writer, b"00000\nprogress=continue\n")
        self._driver.poll(_JOB)
        self.assertEqual(self._driver.progress()["progress"], 25)
