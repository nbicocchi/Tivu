import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tivu.domain import BYTES_PER_GB
from tivu.library_driver import StorageDriver


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._directory = Path(self._temp.name)
        self._driver = StorageDriver(self._directory, 100 / BYTES_PER_GB)

    def _file(self, name, size, modified):
        path = self._directory / name
        path.write_bytes(b"x" * size)
        os.utime(path, (modified, modified))
        return path

    def test_below_trigger(self):
        video = self._file("old.ts", 89, 1)
        self._driver.clean(set())
        self.assertTrue(video.exists())
        self.assertEqual(self._driver.usage(), {"used": 89, "maximum": 100})

    def test_cleanup_oldest_first(self):
        oldest = self._file("z.ts", 10, 1)
        next_oldest = self._file("a.ts", 1, 2)
        newest = self._file("b.ts", 79, 3)
        self._driver.clean(set())
        self.assertFalse(oldest.exists())
        self.assertFalse(next_oldest.exists())
        self.assertTrue(newest.exists())
        self.assertEqual(self._driver.usage()["used"], 79)

    def test_logs_count_and_cleanup(self):
        video = self._file("old.ts", 5, 1)
        log = self._file("old.ts.log", 10, 2)
        self._file("new.ts", 75, 3)
        self._driver.clean(set())
        self.assertFalse(video.exists())
        self.assertFalse(log.exists())
        self.assertEqual(self._driver.usage()["used"], 75)

    def test_preserve_nonrecordings(self):
        other = self._file("keep.txt", 90, 1)
        external = self._directory.parent / (self._directory.name + "-outside.ts")
        external.write_bytes(b"outside")
        self.addCleanup(external.unlink)
        (self._directory / "link.ts").symlink_to(external)
        folder = self._directory / "subfolder"
        folder.mkdir()
        (folder / "keep.ts").write_bytes(b"x")

        with self.assertLogs("tivu", level="WARNING"):
            self._driver.clean(set())

        self.assertTrue(other.exists())
        self.assertTrue(external.exists())
        self.assertTrue((folder / "keep.ts").exists())
        self.assertEqual(self._driver.usage()["used"], 91)

    def test_delete_error_continues(self):
        self._file("old.ts", 10, 1)
        self._file("next.ts", 20, 2)
        self._file("new.ts", 60, 3)
        unlink = Path.unlink

        def fail_old(path, *args, **kwargs):
            if path.name == "old.ts":
                raise PermissionError("locked")

            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_old), self.assertLogs("tivu", level="ERROR"):
            self._driver.clean(set())

        self.assertEqual(self._driver.usage()["used"], 70)
