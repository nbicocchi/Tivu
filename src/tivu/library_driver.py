"""Video library, playback, and disk usage."""

import logging
import os
import subprocess
import threading
from pathlib import Path

from .domain import (
    BYTES_PER_GB,
    PART_MARK,
    STORAGE_HIGH_WATER,
    STORAGE_LOW_WATER,
)

_LOG = logging.getLogger(__name__)
_VIDEO_SUFFIXES = {".ts", ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".mpeg", ".mpg"}


class PlaybackDriver:
    def __init__(self, command):
        self._command = command

    def play(self, target):
        # Launch files or trusted channel URLs without a shell; reap on exit.
        process = subprocess.Popen(
            [*self._command, target], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=process.wait, daemon=True).start()


class LibraryDriver:
    def __init__(self, player, directory):
        self._player = player
        self._directory = Path(directory).resolve()

    def _resolve(self, filename):
        path = (self._directory / filename).resolve()

        if path.parent != self._directory or Path(filename).name != filename:
            raise PermissionError("Video is outside the configured folder")

        if path.suffix.lower() not in _VIDEO_SUFFIXES or not path.is_file():
            raise FileNotFoundError("Video file not found")

        return path

    def files(self):
        # Scan disk, not SQLite: deleted files and logs must not appear.
        rows = []

        for entry in self._directory.iterdir():
            if entry.stem.endswith(PART_MARK):
                continue

            try:
                path = self._resolve(entry.name)
                stat = path.stat()
            except (OSError, ValueError):
                continue

            rows.append({"name": entry.name, "size": stat.st_size, "modified": stat.st_mtime})

        return sorted(rows, key=lambda row: row["name"].casefold())

    def video_paths(self):
        # Only regular archive files may participate in automatic deletion.
        return [
            path for path in self._directory.iterdir()
            if not path.stem.endswith(PART_MARK) and path.suffix.lower() in _VIDEO_SUFFIXES
            and not path.is_symlink() and path.is_file()
        ]

    def play(self, filename):
        path = self._resolve(filename)

        self._player.play(str(path))

    def delete(self, filename):
        # Reuse playback validation to restrict deletion to videos in this folder.
        if (self._directory / filename).is_symlink():
            raise PermissionError("Cannot delete symbolic links")

        path = self._resolve(filename)
        path.unlink()

        log = path.with_suffix(path.suffix + ".log")

        if log.is_file() and not log.is_symlink():
            log.unlink()


class StorageDriver:
    def __init__(self, directory, maximum_gb):
        self._directory = Path(directory).resolve()
        self._maximum = maximum_gb * BYTES_PER_GB

    def _snapshot(self):
        # Count all regular files, but never follow links outside the target.
        rows = []

        for root, _, filenames in os.walk(self._directory, followlinks=False):
            for filename in filenames:
                path = Path(root) / filename

                try:
                    if path.is_symlink() or not path.is_file():
                        continue

                    stat = path.stat()
                except OSError:
                    continue

                rows.append((path, stat.st_size, stat.st_mtime))

        return rows

    def usage(self):
        return {
            "used": sum(size for _, size, _ in self._snapshot()),
            "maximum": self._maximum,
        }

    def clean(self, protected):
        rows = self._snapshot()
        used = sum(size for _, size, _ in rows)

        if used < self._maximum * STORAGE_HIGH_WATER:
            return

        sizes = {path: size for path, size, _ in rows}

        # Only prune root-level videos and their logs; preserve unrelated files.
        for path, size, _ in sorted(rows, key=lambda row: (row[2], str(row[0]))):
            if used < self._maximum * STORAGE_LOW_WATER:
                break

            if (
                path.parent != self._directory or path.name in protected
                or path.suffix.lower() not in _VIDEO_SUFFIXES
            ):
                continue

            try:
                path.unlink()
                used -= size
                log = path.with_suffix(path.suffix + ".log")

                if log in sizes:
                    log.unlink()
                    used -= sizes[log]

                _LOG.info("Removed old recording %s", path.name)
            except OSError:
                _LOG.exception("Could not remove recording %s", path.name)

        if used >= self._maximum * STORAGE_LOW_WATER:
            _LOG.warning("Storage remains above cleanup target; no removable videos left")
