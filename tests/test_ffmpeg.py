"""Local integration test: two actual FFmpeg recordings, without external streams."""

import functools
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.capture_driver import CaptureDriver
from tivu.configuration import load_config
from tivu.domain import Status
from tivu.recorder import Recorder
from tivu.scheduler import Scheduler
from tivu.storage import Store

_ROOT = files("tivu")
_RECORDING_COUNT = 2
_RECORDING_SECONDS = 4
_FIXTURE_SECONDS = 10
_TEST_TIMEOUT_SECONDS = 20
_PROBE_TIMEOUT_SECONDS = 10
_JOIN_TIMEOUT_SECONDS = 15
_POLL_SECONDS = 0.05

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class FFmpegTests(unittest.TestCase):
    def test_buffered_completion(self):
        for container in ("ts", "mkv"):
            with self.subTest(container=container):
                self._check_buffered(container)

    def _check_buffered(self, container):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture.ts"
            subprocess.run([
                shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi",
                "-i", "testsrc2=s=64x64:r=25", "-t", str(_FIXTURE_SECONDS),
                "-c:v", "mpeg2video", "-f", "mpegts", str(fixture),
            ], check=True, timeout=_TEST_TIMEOUT_SECONDS)
            settings = {"container": container, "max_parallel": 1, "reconnect_attempts": 3}
            store = Store(root / "queue.sqlite")
            directory = root / "recordings"
            captures = CaptureDriver(settings, directory, "UTC")
            scheduler = Scheduler(
                settings, store, captures, Mock(), threading.Lock(), threading.Event(),
                {"enabled": False}, Mock(),
            )
            now = time.time()
            identifier = store.add_recording(
                "Buffered", str(fixture), now, now + _FIXTURE_SECONDS, now,
            )
            # A local fixture delivers buffered video before its wall-clock deadline.
            scheduler._launch_due(now)
            capture = scheduler._active[identifier][1]
            self.addCleanup(capture.stop, Status.INTERRUPTED)
            deadline = time.monotonic() + _TEST_TIMEOUT_SECONDS

            while scheduler._active and time.monotonic() < deadline:
                scheduler._poll_active(time.time())
                time.sleep(_POLL_SECONDS)

            self.assertFalse(scheduler._active)
            self.assertEqual(store.recording(identifier)["status"], Status.COMPLETED)
            self.assertEqual(len(list(directory.glob(f"*.{container}"))), 1)
            self.assertEqual(scheduler._attempts, {})

    def test_parallel_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture.ts"
            subprocess.run([
                shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10",
                "-t", str(_FIXTURE_SECONDS), "-c:v", "mpeg2video", "-f", "mpegts", str(fixture),
            ], check=True, timeout=_TEST_TIMEOUT_SECONDS)

            class _QuietHandler(SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), functools.partial(_QuietHandler, directory=temporary),
            )
            http_thread = threading.Thread(target=server.serve_forever)
            http_thread.start()
            config = load_config(_ROOT / "config.toml")
            config["encoding"]["enabled"] = False

            for key in ("database", "recordings_directory", "cache_directory"):
                config["storage"][key] = str(root / key)

            # Pace the finite fixture; production sources already arrive live.
            wrapper = root / "ffmpeg-live-fixture"
            wrapper.write_text(f"#!/bin/sh\nexec {shlex.quote(shutil.which('ffmpeg'))} -re \"$@\"\n")
            wrapper.chmod(0o700)
            executable = patch("tivu.capture_driver.FFMPEG_COMMAND", str(wrapper))
            executable.start()
            self.addCleanup(executable.stop)
            recorder = Recorder(config)
            end = time.time() + _RECORDING_SECONDS

            for index in range(_RECORDING_COUNT):
                recorder.schedule({
                    "name": f"Parallel {index}", "url": f"http://127.0.0.1:{server.server_port}/fixture.ts",
                    "start": time.time() - 1, "end": end,
                })
            scheduler = threading.Thread(target=recorder.scheduler_loop)
            scheduler.start()
            saw_parallel = False
            try:
                deadline = time.monotonic() + _TEST_TIMEOUT_SECONDS

                while time.monotonic() < deadline:
                    rows = recorder.state()["recordings"]
                    saw_parallel |= sum(row["status"] == Status.RECORDING for row in rows) == _RECORDING_COUNT

                    if all(row["status"] not in (Status.SCHEDULED, Status.RECORDING) for row in rows):
                        break

                    time.sleep(_POLL_SECONDS)

                self.assertTrue(saw_parallel)
                self.assertEqual(rows, [])
                files = recorder.state()["files"]
                self.assertEqual(len(files), _RECORDING_COUNT)

                for row in files:
                    output = Path(recorder.state()["recordings_directory"]) / row["name"]
                    self.assertGreater(output.stat().st_size, 0)
                    result = subprocess.run([
                        shutil.which("ffprobe"), "-v", "error", "-show_entries",
                        "stream=codec_name", "-of", "csv=p=0", str(output),
                    ], check=True, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS)
                    self.assertIn(b"mpeg2video", result.stdout)
            finally:
                recorder.stop()
                scheduler.join(timeout=_JOIN_TIMEOUT_SECONDS)
                server.shutdown()
                server.server_close()
                http_thread.join()
            self.assertFalse(scheduler.is_alive())
