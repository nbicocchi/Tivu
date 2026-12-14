"""Discover and verify finished videos."""

from dataclasses import dataclass
from os import stat_result
from pathlib import Path
from stat import S_ISREG

from .probe_driver import verify_video


@dataclass(frozen=True)
class _ArchiveVideo:
    _path: Path
    _stat: stat_result

    @property
    def name(self):
        return self._path.name

class ArchiveDriver:
    def __init__(self, library, stop_event):
        self._library = library
        self._stop = stop_event

    def videos(self):
        # Freeze the file identity so an old probe cannot delete a replacement.
        rows = []

        for path in self._library.video_paths():
            try:
                stat = path.lstat()
            except OSError:
                continue

            if not S_ISREG(stat.st_mode):
                continue

            rows.append((stat.st_mtime_ns, _ArchiveVideo(path, stat)))

        return [video for _, video in sorted(rows, key=lambda row: (row[0], row[1].name))]

    def probe(self, video):
        return verify_video(video._path, self._stop)

    def unchanged(self, video):
        try:
            stat = video._path.lstat()
        except OSError:
            return False

        original = video._stat
        return (
            S_ISREG(stat.st_mode)
            and (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            == (original.st_dev, original.st_ino, original.st_size,
                original.st_mtime_ns, original.st_ctime_ns)
        )

    def delete(self, video):
        self._library.delete(video.name)
