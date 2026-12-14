"""Local integration test: two actual FFmpeg recordings, without external streams."""

import functools
import json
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
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.domain import Status
from tivu.recorder import Recorder

_ROOT = files("tivu")
_RECORDING_COUNT = 2
_RECORDING_SECONDS = 4
_FIXTURE_SECONDS = 10
_TEST_TIMEOUT_SECONDS = 20
_PROBE_TIMEOUT_SECONDS = 10
_JOIN_TIMEOUT_SECONDS = 15
_POLL_SECONDS = 0.05


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class FFmpegTests(unittest.TestCase):
    def _serve(self, directory):
        handler = functools.partial(_QuietHandler, directory=directory)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join, _JOIN_TIMEOUT_SECONDS)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/fixture.ts"

    def test_buffered_completion(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run([
            shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=s=64x64:r=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", str(_FIXTURE_SECONDS), "-c:v", "mpeg2video", "-c:a", "mp2", str(root / "fixture.ts"),
        ], check=True, timeout=_TEST_TIMEOUT_SECONDS)
        url = self._serve(root)
        config = load_config(_ROOT / "config.toml")
        for key in ("database", "recordings_directory", "cache_directory"):
            config["storage"][key] = str(root / key)

        config["encoding"].update(enabled=True, command=[
            "ffmpeg", "-nostdin", "-n", "-i", "{input}",
            "-vf", "scale=32:32,fps=15", "-c:v", "libx264", "-c:a", "aac",
            "-f", "matroska", "{output}",
        ])
        recorder = Recorder(config)
        now = time.time()
        recorder.schedule({"name": "Buffered", "url": url, "start": now, "end": now + _FIXTURE_SECONDS})
        workers = [threading.Thread(target=target) for target in (
            recorder.scheduler_loop, recorder.verify_loop, recorder.encode_loop,
        )]
        for worker in workers:
            worker.start()
            self.addCleanup(worker.join, _JOIN_TIMEOUT_SECONDS)

        self.addCleanup(recorder.stop)
        deadline = time.monotonic() + _TEST_TIMEOUT_SECONDS
        directory = Path(config["storage"]["recordings_directory"])
        while time.monotonic() < deadline:
            files = recorder.state()["files"]
            if files:
                break

            time.sleep(_POLL_SECONDS)

        row, = files
        self.assertRegex(row["name"], r"^Buffered_\d+\.mkv$")
        result = subprocess.run([
            shutil.which("ffprobe"), "-v", "error", "-show_streams",
            "-of", "json", str(directory / row["name"]),
        ], check=True, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS)
        video, audio = json.loads(result.stdout)["streams"]
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual((video["width"], video["height"]), (32, 32))
        self.assertEqual(video["avg_frame_rate"], "15/1")
        self.assertEqual(audio["codec_name"], "aac")

        for stage in ("downloading", "to_verify", "to_encode"):
            self.assertEqual(list((directory / stage).iterdir()), [])

    def test_parallel_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture.ts"
            subprocess.run([
                shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10",
                "-t", str(_FIXTURE_SECONDS), "-c:v", "mpeg2video", "-f", "mpegts", str(fixture),
            ], check=True, timeout=_TEST_TIMEOUT_SECONDS)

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
            workers = [threading.Thread(target=target) for target in (
                recorder.scheduler_loop, recorder.verify_loop, recorder.encode_loop,
            )]
            for worker in workers:
                worker.start()
            saw_parallel = False
            try:
                deadline = time.monotonic() + _TEST_TIMEOUT_SECONDS

                while time.monotonic() < deadline:
                    state = recorder.state()
                    rows = state["recordings"]
                    saw_parallel |= sum(row["status"] == Status.RECORDING for row in rows) == _RECORDING_COUNT

                    if len(state["files"]) == _RECORDING_COUNT:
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
                for worker in workers:
                    worker.join(timeout=_JOIN_TIMEOUT_SECONDS)
                server.shutdown()
                server.server_close()
                http_thread.join()
            self.assertFalse(any(worker.is_alive() for worker in workers))
