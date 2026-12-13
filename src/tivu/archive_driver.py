"""Discover and verify finished videos."""

from dataclasses import dataclass
from os import stat_result
from pathlib import Path
from stat import S_ISREG

from .domain import (
    CAPTURE_SUFFIXES,
    COMPLETE_MARK,
    ENCODED_MARK,
    capture_stamp,
)
from .probe_driver import MediaProbe, ProbeFailed, check_video

_POLL_SECONDS = 0.2


class InvalidVideo(ValueError):
    """The probe completed and rejected the video."""


@dataclass(frozen=True)
class _ArchiveVideo:
    _path: Path
    _stat: stat_result

    @property
    def name(self):
        return self._path.name

    @property
    def is_capture(self):
        return self._path.suffix in CAPTURE_SUFFIXES and self._path.stem.endswith(COMPLETE_MARK)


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

            stamp = (
                capture_stamp(path.stem, COMPLETE_MARK)
                or capture_stamp(path.stem, ENCODED_MARK)
                or stat.st_mtime_ns
            )
            rows.append((stamp, _ArchiveVideo(path, stat)))

        return [video for _, video in sorted(rows, key=lambda row: (row[0], row[1].name))]

    def probe(self, video):
        probe = MediaProbe(video._path)

        try:
            while not self._stop.is_set():
                info = probe.poll()
                if info is not None:
                    check_video(info)
                    return True

                self._stop.wait(_POLL_SECONDS)
        except (ProbeFailed, ValueError, KeyError, TypeError) as error:
            raise InvalidVideo(str(error)) from error
        finally:
            probe.stop()

        return False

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
