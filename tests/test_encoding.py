import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from importlib.resources import files
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.configuration import load_config
from tivu.domain import EncodingState, Status
from tivu.encoding import EncodingService
from tivu.encoding_driver import EncodingDriver
from tivu.recorder import Recorder
from tivu.storage import Store

_ROOT = files("tivu")
_SETTINGS = {"enabled": True, "encoder": "libx264", "quality": 26}
_TIMEOUT = 20
_POLL_SECONDS = 0.02


class EncodingQueueTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._directory = Path(temporary.name)
        self._store = Store(self._directory / "queue.sqlite")
        self._driver = Mock()
        self._driver.poll.return_value = None
        self._service = EncodingService(_SETTINGS.copy(), self._store, self._driver)

    def _enqueue(self, source="video.ts", status=Status.COMPLETED):
        identifier = self._store.add_recording("Video", "https://example.com", 0, 60, 0)

        with self._store.claim(identifier, source):
            pass

        self._store.finish(identifier, status, encoding=_SETTINGS)
        return identifier

    def test_completion_is_atomic(self):
        self._enqueue()
        self._store.prune_recordings()
        jobs = self._store.encoding_jobs()
        self.assertEqual(self._store.recordings(), [])
        self.assertEqual(jobs, [{
            "source": "video.ts", "encoder": "libx264", "quality": 26, "state": "pending",
        }])

    def test_only_completed_enqueue(self):
        for status in (Status.FAILED, Status.INTERRUPTED, Status.CANCELLED, Status.SCHEDULED):
            self._enqueue(status=status)

        self.assertEqual(self._store.encoding_jobs(), [])

    def test_cancellation_wins(self):
        identifier = self._enqueue(status=Status.RECORDING)
        self._store.cancel(identifier)
        self._store.finish(identifier, Status.COMPLETED, encoding=_SETTINGS)
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_disabled_no_enqueue(self):
        identifier = self._enqueue(status=Status.RECORDING)
        self._store.finish(identifier, Status.COMPLETED, encoding={**_SETTINGS, "enabled": False})
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_single_process(self):
        self._enqueue("one.ts")
        self._enqueue("two.ts")
        self._service.tick()
        self._service.tick()
        self._driver.start.assert_called_once()
        self.assertEqual(self._driver.start.call_args.args[0]["source"], "one.ts")
        self.assertEqual(self._service.protected_files(), {
            "one.ts", "two.ts", "one.ts.encoded.mkv", "two.ts.encoded.mkv",
        })

    def test_success_prunes_job(self):
        self._enqueue()
        self._service.tick()
        self._driver.poll.return_value = True
        self._service.tick()
        self.assertEqual(self._store.encoding_jobs()[0]["state"], EncodingState.READY)
        self._driver.publish.assert_not_called()
        self._service.tick()
        self._driver.publish.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_failure_prunes_job(self):
        self._enqueue()
        self._service.tick()
        self._driver.poll.side_effect = RuntimeError("Encoder failed")

        with self.assertLogs("tivu.encoding", level="ERROR"):
            self._service.tick()

        self._driver.publish.assert_not_called()
        self._driver.discard.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_restart_retries_job(self):
        self._enqueue()
        self._service.tick()
        reopened = Store(self._directory / "queue.sqlite")
        service = EncodingService(_SETTINGS, reopened, self._driver)
        service.tick()
        self.assertEqual(self._driver.start.call_count, 2)

    def test_restart_ready_cleanup(self):
        self._enqueue()
        self._store.set_encoding_state("video.ts", EncodingState.READY)
        self._service.tick()
        self._driver.start.assert_not_called()
        self._driver.publish.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_publish_failure_retained(self):
        self._enqueue()
        self._store.set_encoding_state("video.ts", EncodingState.READY)
        self._driver.publish.side_effect = OSError("Disk unavailable")

        with self.assertLogs("tivu.encoding", level="ERROR"):
            self._service.tick()

        self.assertEqual(self._store.encoding_jobs()[0]["state"], EncodingState.READY)
        self._driver.discard.assert_not_called()

    def test_stop_keeps_pending(self):
        self._enqueue()
        self._service.tick()
        self._service.stop()
        self._driver.stop.assert_called_once()
        self._driver.discard.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs()[0]["state"], EncodingState.PENDING)

    def test_disabled_pauses_queue(self):
        self._enqueue()
        service = EncodingService({**_SETTINGS, "enabled": False}, self._store, self._driver)
        service.tick()
        self._driver.start.assert_not_called()
        self.assertEqual(len(self._store.encoding_jobs()), 1)

    def test_queue_progress_snapshot(self):
        self._enqueue()
        self._enqueue("next.ts")
        self._service.tick()
        self._driver.progress.return_value = {"phase": "encoding", "progress": 35.5}
        rows = self._service.jobs()
        self.assertEqual(rows[0]["phase"], "encoding")
        self.assertEqual(rows[0]["progress"], 35.5)
        self.assertEqual(rows[0]["output"], "video.ts.encoded.mkv")
        self.assertEqual(rows[1]["phase"], "pending")
        self.assertIsNone(rows[1]["progress"])
        self._driver.progress.return_value = {"phase": "verifying", "progress": 12}
        self.assertEqual(self._service.jobs()[0]["phase"], "verifying")

    def test_recovered_progress(self):
        self._enqueue()
        self._store.set_encoding_state("video.ts", EncodingState.ENCODING)
        self.assertEqual(self._service.jobs()[0]["phase"], "pending")
        self._store.set_encoding_state("video.ts", EncodingState.READY)
        self.assertEqual(self._service.jobs()[0]["phase"], "ready")
        self.assertEqual(self._service.jobs()[0]["progress"], 100)

    def test_paused_progress(self):
        self._enqueue()
        service = EncodingService({**_SETTINGS, "enabled": False}, self._store, self._driver)
        self.assertEqual(service.jobs()[0]["phase"], "paused")


class EncodingDriverTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._directory = Path(temporary.name)
        self._driver = EncodingDriver(self._directory)
        self._job = {"source": "video.ts", **_SETTINGS}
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
                patch.object(self._driver, "_probe", return_value=self._info),
                patch.object(self._driver, "_spawn") as spawn,
            ):
                self._driver.start({**self._job, "encoder": encoder})
                command = spawn.call_args.args[1]
                self.assertEqual(command[command.index(option) + 1], "26")
                self.assertEqual(command[command.index("-c:a") + 1], "copy")
                self.assertEqual(command[command.index("-fps_mode") + 1], "passthrough")
                self.assertNotIn("-vf", command)
                self.assertNotIn("-r", command)

    def test_reject_interlaced(self):
        self._info["streams"][0]["field_order"] = "tt"

        with (
            patch.object(self._driver, "_probe", return_value=self._info),
            patch.object(self._driver, "_spawn") as spawn,
            self.assertRaisesRegex(ValueError, "Interlaced"),
        ):
            self._driver.start(self._job)

        spawn.assert_not_called()

    def test_verify_properties(self):
        self._driver._source_info = self._info

        for key, value in (("width", 128), ("height", 128), ("avg_frame_rate", "30/1")):
            changed = copy.deepcopy(self._info)
            changed["streams"][0][key] = value

            with (
                self.subTest(key=key),
                patch.object(self._driver, "_probe", return_value=changed),
                self.assertRaises(ValueError),
            ):
                self._driver._check_metadata("video.ts")

    def test_verify_audio_duration(self):
        self._driver._source_info = self._info
        changes = []
        missing_audio = copy.deepcopy(self._info)
        missing_audio["streams"].pop()
        changes.append(missing_audio)
        shorter = copy.deepcopy(self._info)
        shorter["format"]["duration"] = "30"
        changes.append(shorter)

        for info in changes:
            with (
                patch.object(self._driver, "_probe", return_value=info),
                self.assertRaises(ValueError),
            ):
                self._driver._check_metadata("video.ts")

    def test_publish_resumes(self):
        source = self._directory / "video.ts"
        source.write_bytes(b"original")
        temporary = self._directory / "video.ts.encoding"
        temporary.write_bytes(b"encoded")
        output = self._directory / "video.ts.encoded.mkv"
        output.hardlink_to(temporary)
        self._driver.publish("video.ts")
        self._driver.publish("video.ts")
        self.assertFalse(source.exists())
        self.assertFalse(temporary.exists())
        self.assertEqual(output.read_bytes(), b"encoded")

    def test_reject_external_paths(self):
        for source in ("../video.ts", "/video.ts"):
            with self.subTest(source=source), self.assertRaises(PermissionError):
                self._driver.start({**self._job, "source": source})

    def test_ffmpeg_error_details(self):
        self._driver._process = Mock()
        self._driver._process.poll.return_value = 1
        (self._directory / "video.ts.encoding.log").write_text("No capable devices found")

        with self.assertRaisesRegex(RuntimeError, "No capable devices"):
            self._driver.poll(self._job)

    def test_progress_chunks(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        self._driver._pipe = os.fdopen(reader, "rb")
        self.addCleanup(self._driver._pipe.close)
        os.set_blocking(reader, False)
        self._driver._source_info = self._info
        os.write(writer, b"frame=12\nout_time_us=150")
        self._driver._read_progress()
        self.assertEqual(self._driver.progress(), {"phase": "encoding", "progress": 0})
        os.write(writer, b"00000\nprogress=continue\n")
        self._driver._read_progress()
        self.assertEqual(self._driver.progress(), {"phase": "encoding", "progress": 25})
        self._driver._verifying = True
        os.write(writer, b"out_time_us=30000000\n")
        self._driver._read_progress()
        self.assertEqual(self._driver.progress(), {"phase": "verifying", "progress": 50})

    def test_progress_invalid_values(self):
        self._driver._source_info = self._info
        self._driver._elapsed = 90
        self.assertEqual(self._driver.progress()["progress"], 100)
        self._driver._elapsed = -1
        self.assertEqual(self._driver.progress()["progress"], 0)
        self._info["format"]["duration"] = "N/A"
        self.assertIsNone(self._driver.progress()["progress"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class EncodingIntegrationTests(unittest.TestCase):
    def test_encode_and_delete(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = directory / "video.ts"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=25",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                "-t", "1", "-c:v", "mpeg2video", "-c:a", "mp2", str(source),
            ], check=True, timeout=_TIMEOUT)
            store = Store(directory / "queue.sqlite")
            identifier = store.add_recording("Video", "https://example.com", 0, 1, 0)

            with store.claim(identifier, source.name):
                pass

            store.finish(identifier, Status.COMPLETED, encoding=_SETTINGS)
            store.prune_recordings()
            driver = EncodingDriver(directory)
            service = EncodingService(_SETTINGS, store, driver)
            phases = set()

            try:
                deadline = time.monotonic() + _TIMEOUT

                while store.encoding_jobs() and time.monotonic() < deadline:
                    phases.update(job["phase"] for job in service.jobs())
                    service.tick()
                    time.sleep(_POLL_SECONDS)
            finally:
                service.stop()

            self.assertEqual(store.encoding_jobs(), [])
            self.assertFalse(source.exists())
            self.assertEqual(phases, {"pending", "encoding", "verifying", "ready"})
            output = directory / "video.ts.encoded.mkv"
            result = subprocess.run([
                "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output),
            ], check=True, capture_output=True, timeout=_TIMEOUT)
            streams = json.loads(result.stdout)["streams"]
            self.assertEqual(streams[0]["codec_name"], "h264")
            self.assertEqual((streams[0]["width"], streams[0]["height"]), (64, 64))
            self.assertEqual(streams[0]["avg_frame_rate"], "25/1")
            self.assertEqual(streams[1]["codec_name"], "mp2")
            self.assertFalse((directory / "video.ts.encoding").exists())


class CaptureCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._directory = Path(temporary.name)
        self._config = load_config(_ROOT / "config.toml")

        for key in ("database", "recordings_directory", "cache_directory"):
            self._config["storage"][key] = str(self._directory / key)

        self._config["encoding"] = _SETTINGS.copy()
        self._store = Store(self._config["storage"]["database"])
        self._recorder = Recorder(self._config, store=self._store)
        self._scheduler = self._recorder._scheduler

    def _capture(self, source="video.ts"):
        now = time.time()
        identifier = self._store.add_recording("Video", "https://example.com", now - 1, now + 60, now)
        path = Path(self._config["storage"]["recordings_directory"]) / source
        path.write_bytes(b"partial")
        path.with_suffix(".ts.log").touch()

        with self._store.claim(identifier, source):
            pass

        return identifier, path

    def test_terminal_cleanup(self):
        for status in (Status.FAILED, Status.INTERRUPTED, Status.CANCELLED):
            identifier, path = self._capture()
            self._store.finish(identifier, status)
            self._scheduler._prune_recordings()
            self.assertFalse(path.exists())
            self.assertFalse(path.with_suffix(".ts.log").exists())
            self.assertIsNone(self._store.recording(identifier))

    def test_completed_enqueues(self):
        identifier, path = self._capture()
        capture = Mock(reason=Status.COMPLETED)
        capture.poll.return_value = 0
        self._scheduler._active[identifier] = (time.time(), capture)
        self._scheduler._poll_active(time.time())
        self._scheduler._prune_recordings()
        self.assertTrue(path.exists())
        self.assertEqual(self._store.encoding_jobs()[0]["source"], path.name)

        with self.assertRaises(ValueError):
            self._recorder.delete_file({"name": path.name})

    def test_restart_cleans_partial(self):
        _, path = self._capture()
        Recorder(self._config, store=self._store)
        self.assertFalse(path.exists())

    def test_encoding_protected(self):
        identifier, path = self._capture()
        self._store.finish(identifier, Status.COMPLETED, encoding=_SETTINGS)
        self._store.prune_recordings()

        with patch.object(self._recorder._storage, "clean") as clean:
            self._scheduler._clean_storage()

        self.assertIn(path.name, clean.call_args.args[0])

    def test_cleanup_error_retries(self):
        identifier, path = self._capture()
        self._store.finish(identifier, Status.FAILED)

        with (
            patch.object(self._recorder._captures, "discard", side_effect=OSError("Busy")),
            self.assertLogs("tivu.scheduler", level="ERROR"),
        ):
            self._scheduler._prune_recordings()

        self.assertIsNotNone(self._store.recording(identifier))
        self.assertTrue(path.exists())
        self._scheduler._prune_recordings()
        self.assertIsNone(self._store.recording(identifier))
        self.assertFalse(path.exists())
