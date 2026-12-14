"""Recording queues and same-name handoffs."""

import json
import shutil
from pathlib import Path

from .domain import CAPTURE_EXTENSION, RecordingFolder
from .probe_driver import verify_video

_METADATA_SUFFIX = ".json"
_LOG_SUFFIX = ".log"


class PipelineDriver:
    def __init__(self, directory):
        self._root = Path(directory).resolve()
        for folder in RecordingFolder:
            self.directory(folder).mkdir(parents=True, exist_ok=True)

    def directory(self, folder):
        directory = self._root / folder.value
        if directory.is_symlink():
            raise PermissionError("Recording queue cannot be a symbolic link")

        return directory

    def path(self, folder, name):
        path = self.directory(folder) / name
        if not name or Path(name).name != name or path.is_symlink():
            raise PermissionError("File is outside the recording queue")

        return path

    def reset_downloads(self):
        directory = self.directory(RecordingFolder.DOWNLOADING)
        shutil.rmtree(directory)
        directory.mkdir()

        # A capture interrupted at handoff can leave metadata without a video.
        verifying = self.directory(RecordingFolder.TO_VERIFY)
        for suffix in (_METADATA_SUFFIX, _LOG_SUFFIX):
            for path in verifying.glob(f"*{CAPTURE_EXTENSION}{suffix}"):
                name = path.name.removesuffix(suffix)
                if not any(self.path(folder, name).exists() for folder in (
                    RecordingFolder.TO_VERIFY, RecordingFolder.TO_ENCODE,
                )):
                    path.unlink(missing_ok=True)

    def names(self, folder):
        # Only complete handoffs are visible; logs and temporary outputs are not jobs.
        rows = []
        for path in self.directory(folder).glob(f"*{CAPTURE_EXTENSION}"):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                rows.append((path.stat().st_mtime_ns, path.name))
            except FileNotFoundError:
                continue

        return [name for _, name in sorted(rows)]

    def accept(self, name, recording):
        # Store programme details before publishing the video to the verifier.
        metadata = self.path(RecordingFolder.TO_VERIFY, name + _METADATA_SUFFIX)
        with metadata.open("x") as stream:
            json.dump({key: recording.get(key) for key in ("name", "url", "start", "end")}, stream)

        self.move(name, RecordingFolder.DOWNLOADING, RecordingFolder.TO_VERIFY)

    def details(self, name):
        metadata = self.path(RecordingFolder.TO_VERIFY, name + _METADATA_SUFFIX)
        try:
            details = json.loads(metadata.read_text())
        except (FileNotFoundError, ValueError):
            return {}

        if not isinstance(details, dict):
            return {}

        return details

    def move(self, name, source, destination):
        target = self.path(destination, name)
        if target.exists():
            raise FileExistsError(target)

        self.path(source, name).rename(target)

    def verify(self, name, stop):
        return verify_video(self.path(RecordingFolder.TO_VERIFY, name), stop)

    def published(self, name):
        return self.path(RecordingFolder.LIBRARY, name).exists()

    def reject(self, name):
        self.path(RecordingFolder.TO_VERIFY, name).unlink(missing_ok=True)
        self.forget(name)

    def discard_download(self, name):
        for suffix in ("", _LOG_SUFFIX):
            path = self.path(RecordingFolder.DOWNLOADING, name + suffix)
            path.unlink(missing_ok=True)

    def forget(self, name):
        for suffix in (_METADATA_SUFFIX, _LOG_SUFFIX):
            path = self.path(RecordingFolder.TO_VERIFY, name + suffix)
            path.unlink(missing_ok=True)
