import shutil
import subprocess
import tempfile
import unittest
from importlib.resources import files
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.recorder import Recorder

_TIMEOUT = 15
_STAMP = 1_800_000_000_000_000_000


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class ArchiveTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self._config = load_config(files("tivu") / "config.toml")
        for key in ("database", "cache_directory", "recordings_directory"):
            self._config["storage"][key] = str(root / key)

        self._config["encoding"].update(enabled=True, encoder="libx264")
        self._recorder = Recorder(self._config)
        self._directory = Path(self._config["storage"]["recordings_directory"])

    def test_periodic_archive(self):
        directory = self._directory
        older = directory / f"Old_{_STAMP}_complete.ts"
        imported = directory / "Imported.ts"
        invalid = [
            directory / f"Invalid_{_STAMP + 1}_complete.ts",
            directory / f"Invalid_{_STAMP + 2}_complete_encoded.mkv",
            directory / "Invalid import.mp4",
        ]
        partial = directory / "Still_recording_part.ts"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=5:d=1",
            "-c:v", "mpeg2video", str(older),
        ], check=True, timeout=_TIMEOUT)
        copyfile(older, imported)

        for path in invalid:
            path.write_bytes(b"not a video")

        partial.touch()

        # A failed guide refresh must not stop archive work.
        with (
            patch.object(self._recorder._guide, "refresh_sources", side_effect=RuntimeError("Offline")),
            self.assertLogs("tivu", level="INFO") as logs,
        ):
            self._recorder._periodic_cycle()

        output = directory / f"Old_{_STAMP}_complete_encoded.mkv"
        self.assertEqual(
            {path for path in directory.iterdir() if path.suffix in {".ts", ".mkv", ".mp4"}},
            {output, imported, partial},
        )
        messages = "\n".join(logs.output)
        verification = "Archive verification finished: valid=2 removed=3"
        self.assertLess(messages.index(verification), messages.index("Encoding started"))

    def test_missing_source_unqueues(self):
        source = f"Missing_{_STAMP}_complete.ts"
        partial = self._directory / f"{source}.encoding"
        partial.touch()
        self._recorder._encoding.queue([source])

        self._recorder._archive.run()

        self.assertEqual(self._recorder.state()["encoding"], [])
        self.assertFalse(partial.exists())
