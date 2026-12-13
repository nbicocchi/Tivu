import copy
import json
import os
import shutil
import signal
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

    def test_log_lifecycle(self):
        self._enqueue()

        with self.assertLogs("tivu.encoding", level="INFO") as logs:
            self._service.tick()
            self._driver.poll.return_value = True
            self._service.tick()
            self._service.tick()

        self.assertEqual([record.getMessage() for record in logs.records], [
            "Encoding started: source=video.ts",
            "Encoding completed: source=video.ts",
            "Encoding published: source=video.ts",
        ])

    def test_failure_prunes_job(self):
        self._enqueue()
        self._service.tick()
        self._driver.poll.side_effect = RuntimeError("Encoder failed")

        with self.assertLogs("tivu.encoding", level="ERROR"):
            self._service.tick()

        self._driver.publish.assert_not_called()
        self._driver.discard.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_cancel_active_job(self):
        self._enqueue()
        self._service.tick()
        self._driver.reset_mock()
        self._service.cancel("video.ts")
        self.assertEqual([call[0] for call in self._driver.mock_calls], ["stop", "delete"])
        self._driver.delete.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_cancel_queued_job(self):
        self._enqueue("one.ts")
        self._enqueue("two.ts")
        self._service.tick()
        self._service.cancel("two.ts")
        self._driver.stop.assert_not_called()
        self._driver.delete.assert_called_once_with("two.ts")
        self.assertEqual(self._store.encoding_jobs()[0]["source"], "one.ts")
        self._service.tick()
        self._driver.poll.assert_called_once()

    def test_cancel_error_keeps_other(self):
        self._enqueue("one.ts")
        self._enqueue("two.ts")
        self._service.tick()
        self._driver.delete.side_effect = OSError("Busy")

        with self.assertRaises(OSError):
            self._service.cancel("two.ts")

        with self.assertLogs("tivu.encoding", level="ERROR"):
            self._service.tick()

        self._driver.stop.assert_not_called()
        self._driver.poll.assert_called_once()
        self.assertIn("two.ts", self._service.protected_files())

    def test_cancel_ready_job(self):
        self._enqueue()
        self._store.set_encoding_state("video.ts", EncodingState.READY)
        self._service.cancel("video.ts")
        self._driver.publish.assert_not_called()
        self._driver.delete.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_cancel_survives_restart(self):
        self._enqueue()
        self._service.tick()
        self._driver.delete.side_effect = OSError("Busy")

        with self.assertRaises(OSError):
            self._service.cancel("video.ts")

        self._service.stop()
        self.assertEqual(self._store.encoding_jobs()[0]["state"], EncodingState.CANCELLED)
        driver = Mock()
        service = EncodingService(
            {**_SETTINGS, "enabled": False}, Store(self._directory / "queue.sqlite"), driver,
        )
        service.tick()
        driver.delete.assert_called_once_with("video.ts")
        driver.start.assert_not_called()
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_cancel_waits_for_stop(self):
        self._enqueue()
        self._service.tick()
        self._driver.stop.side_effect = OSError("Cannot stop")

        with self.assertRaises(OSError):
            self._service.cancel("video.ts")

        self._driver.delete.assert_not_called()
        self.assertEqual(self._service.jobs()[0]["phase"], "cancelling")
        self._driver.stop.side_effect = None
        self._service.tick()
        self._driver.delete.assert_called_once_with("video.ts")
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_shutdown_keeps_cancelled(self):
        self._enqueue()
        self._service.tick()
        self._driver.stop.side_effect = OSError("Cannot stop")

        with self.assertRaises(OSError):
            self._service.cancel("video.ts")

        self._driver.stop.side_effect = None
        self._service.stop()
        self._driver.discard.assert_not_called()
        self.assertEqual(self._store.encoding_jobs()[0]["state"], EncodingState.CANCELLED)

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
        self.addCleanup(self._driver.stop)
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
                patch("tivu.encoding_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=self._info))),
                patch.object(self._driver, "_spawn") as spawn,
            ):
                job = {**self._job, "encoder": encoder}
                self._driver.start(job)
                self._driver.poll(job)
                command = spawn.call_args.args[1]
                self.assertEqual(command[command.index(option) + 1], "26")
                self.assertEqual(command[command.index("-c:a") + 1], "copy")
                self.assertEqual(command[command.index("-fps_mode") + 1], "passthrough")
                self.assertNotIn("-vf", command)
                self.assertNotIn("-r", command)

    def test_probe_does_not_block(self):
        with patch("tivu.encoding_driver.subprocess.Popen") as launch:
            launch.return_value.poll.return_value = None
            self._driver.start(self._job)
            self.assertIsNone(self._driver.poll(self._job))

    def test_reject_interlaced(self):
        self._info["streams"][0]["field_order"] = "tt"

        with (
            patch("tivu.encoding_driver.MediaProbe", return_value=Mock(poll=Mock(return_value=self._info))),
            patch.object(self._driver, "_spawn") as spawn,
            self.assertRaisesRegex(ValueError, "Interlaced"),
        ):
            self._driver.start(self._job)
            self._driver.poll(self._job)

        spawn.assert_not_called()

    def test_verify_properties(self):
        self._driver._source_info = self._info

        for key, value in (("width", 128), ("height", 128), ("avg_frame_rate", "30/1")):
            changed = copy.deepcopy(self._info)
            changed["streams"][0][key] = value

            with (
                self.subTest(key=key),
                self.assertRaises(ValueError),
            ):
                self._driver._check_metadata(changed)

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
                self.assertRaises(ValueError),
            ):
                self._driver._check_metadata(info)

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

    def test_delete_all_outputs(self):
        names = (
            "video.ts", "video.ts.log", "video.ts.encoding",
            "video.ts.encoding.log", "video.ts.encoded.mkv",
        )

        for name in names:
            (self._directory / name).write_bytes(b"video")

        unrelated = self._directory / "other.ts"
        unrelated.write_bytes(b"other")
        self._driver.delete("video.ts")
        self._driver.delete("video.ts")
        self.assertTrue(all(not (self._directory / name).exists() for name in names))
        self.assertEqual(unrelated.read_bytes(), b"other")

    def test_delete_rejects_symlink(self):
        source = self._directory / "video.ts"
        source.write_bytes(b"source")
        other = self._directory / "other.ts"
        other.write_bytes(b"other")
        (self._directory / "video.ts.encoded.mkv").symlink_to(other)

        with self.assertRaises(PermissionError):
            self._driver.delete("video.ts")

        self.assertTrue(source.exists())
        self.assertEqual(other.read_bytes(), b"other")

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

    def test_crash_names_signal(self):
        self._driver._process = Mock()
        self._driver._process.poll.return_value = -signal.SIGSEGV
        (self._directory / "video.ts.encoding.log").touch()

        with self.assertRaisesRegex(RuntimeError, "SIGSEGV"):
            self._driver.poll(self._job)

    def test_discard_keeps_log(self):
        log = self._directory / "video.ts.encoding.log"
        log.write_text("Encoder failure")
        temporary = self._directory / "video.ts.encoding"
        temporary.touch()
        self._driver.discard("video.ts")
        self.assertFalse(temporary.exists())
        self.assertEqual(log.read_text(), "Encoder failure")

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
    def test_cancel_running_phases(self):
        for phase in ("encoding", "verifying"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                source = directory / "video.ts"
                subprocess.run([
                    "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=25",
                    "-t", "1", "-c:v", "mpeg2video", str(source),
                ], check=True, timeout=_TIMEOUT)
                store = Store(directory / "queue.sqlite")
                identifier = store.add_recording("Video", "https://example.com", 0, 1, 0)

                with store.claim(identifier, source.name):
                    pass

                store.finish(identifier, Status.COMPLETED, encoding=_SETTINGS)
                driver = EncodingDriver(directory)
                service = EncodingService(_SETTINGS, store, driver)

                try:
                    service.tick()
                    deadline = time.monotonic() + _TIMEOUT

                    while (
                        (service.jobs()[0]["phase"] != phase or driver._process is None)
                        and time.monotonic() < deadline
                    ):
                        service.tick()
                        time.sleep(_POLL_SECONDS)

                    self.assertEqual(service.jobs()[0]["phase"], phase)
                    process = driver._process
                    service.cancel(source.name)
                    self.assertIsNotNone(process.poll())
                    self.assertEqual(store.encoding_jobs(), [])
                    self.assertFalse(source.exists())
                    self.assertFalse((directory / "video.ts.encoding").exists())
                    self.assertFalse((directory / "video.ts.encoding.log").exists())
                finally:
                    service.stop()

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

    def test_early_complete_enqueues(self):
        identifier, path = self._capture()
        capture = Mock(reason=None)
        capture.poll.return_value = 0
        self._scheduler._active[identifier] = (time.time() + 60, capture)
        self._scheduler._poll_active(time.time())
        self.assertTrue(path.exists())
        self.assertEqual(self._store.encoding_jobs()[0]["source"], path.name)

    def test_empty_not_enqueued(self):
        identifier, path = self._capture()
        path.write_bytes(b"")
        process = Mock()
        process.poll.return_value = 0

        with patch("tivu.capture_driver.subprocess.Popen", return_value=process):
            capture = self._recorder._captures.start(self._store.recording(identifier), path.name)

        self._scheduler._active[identifier] = (time.time(), capture)

        with self.assertLogs("tivu.capture_driver", level="ERROR"):
            self._scheduler._poll_active(time.time())

        self.assertEqual(self._store.recording(identifier)["status"], Status.FAILED)
        self.assertEqual(self._store.encoding_jobs(), [])
        self.assertFalse(path.exists())

    def test_stop_capture(self):
        identifier, path = self._capture()
        capture = Mock(reason=Status.CANCELLED)
        capture.poll.return_value = None
        self._scheduler._active[identifier] = (time.time() + 60, capture)
        self._recorder.stop_recording({"id": identifier, "source": path.name})
        capture.stop.assert_called_once_with(Status.CANCELLED)
        self.assertTrue(path.exists())
        self._scheduler._poll_active(time.time())
        self.assertTrue(path.exists())
        capture.poll.return_value = 0
        self._scheduler._poll_active(time.time())
        self.assertFalse(path.exists())
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_stop_capture_by_source(self):
        identifier, path = self._capture()
        capture = Mock(reason=Status.CANCELLED)
        capture.poll.return_value = None
        self._scheduler._active[identifier] = (time.time() + 60, capture)
        self._recorder.stop_recording({"source": path.name})
        capture.stop.assert_called_once_with(Status.CANCELLED)
        self.assertTrue(path.exists())
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_repeat_stop_waits(self):
        identifier, path = self._capture()
        capture = Mock(reason=Status.CANCELLED)
        capture.poll.return_value = None
        self._scheduler._active[identifier] = (time.time() + 60, capture)
        payload = {"id": identifier, "source": path.name}
        self._recorder.stop_recording(payload)
        self._recorder.stop_recording(payload)
        self.assertTrue(path.exists())
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_stop_after_capture(self):
        identifier, path = self._capture()
        self._store.finish(identifier, Status.COMPLETED, encoding=_SETTINGS)
        self._store.prune_recordings()
        output = path.with_name(path.name + ".encoded.mkv")
        output.write_bytes(b"encoded")
        self._recorder.stop_recording({"id": identifier, "source": path.name})
        self.assertFalse(path.exists())
        self.assertFalse(output.exists())
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_stop_after_publication(self):
        output = Path(self._config["storage"]["recordings_directory"]) / "video.ts.encoded.mkv"
        output.write_bytes(b"encoded")
        self._recorder.stop_recording({"source": "video.ts"})
        self.assertFalse(output.exists())
        self.assertEqual(self._store.encoding_jobs(), [])

    def test_stop_rejects_bad_payload(self):
        for payload in ({}, {"id": True}, {"id": "1"}, {"source": "../video.ts"}, {"source": []}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self._recorder.stop_recording(payload)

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
