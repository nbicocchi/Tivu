import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from threading import Event, Lock

from tivu.archive import ArchiveService
from tivu.archive_driver import ArchiveDriver
from tivu.library_driver import LibraryDriver

_TIMEOUT = 15


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class ArchiveTests(unittest.TestCase):
    def test_verify_archive(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        playable = root / "Recorded.mkv"
        invalid = root / "Broken.mp4"
        invalid.write_bytes(b"not a video")
        notes = root / "notes.txt"
        notes.touch()
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=5:d=1",
            "-c:v", "mpeg2video", str(playable),
        ], check=True, timeout=_TIMEOUT)
        original = playable.read_bytes()
        stop = Event()
        archive = ArchiveService(ArchiveDriver(LibraryDriver(None, root), stop), Lock(), stop, Lock())

        with self.assertLogs("tivu.archive", level="WARNING"):
            archive.run()

        self.assertEqual(set(root.iterdir()), {notes, playable})
        self.assertEqual(playable.read_bytes(), original)
