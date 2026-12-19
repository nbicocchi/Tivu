"""Owner-only, atomically replaced ChatGPT credentials."""

import fcntl
import json
import os
import stat
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

_PRIVATE_MODE = 0o600
_DIRECTORY_MODE = 0o700
_CREDENTIALS_FILE = "chatgpt.json"


def credentials_path(config_path):
    return Path(config_path).with_name(_CREDENTIALS_FILE) if config_path else None


class CredentialStore:
    def __init__(self, path=None):
        home = Path.home() / ".config"
        directory = Path(os.environ.get("XDG_CONFIG_HOME") or home).expanduser()

        if not directory.is_absolute():
            directory = home

        self._path = Path(path) if path is not None else directory / "tivu" / _CREDENTIALS_FILE

    def snapshot(self):
        # Atomic replacement keeps status reads independent of browser login.
        return self._load()

    @contextmanager
    def locked(self):
        self._path.parent.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        descriptor = os.open(str(self._path) + ".lock", flags, _PRIVATE_MODE)

        with os.fdopen(descriptor, "a+") as lock:
            info = os.fstat(lock.fileno())

            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise RuntimeError("ChatGPT lock must be an owner-controlled regular file")

            os.fchmod(lock.fileno(), _PRIVATE_MODE)
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield self._load()

    def _load(self):
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {"host_id": "urn:uuid:" + str(uuid.uuid4()), "accounts": {}, "active": None}

        with os.fdopen(descriptor) as stream:
            info = os.fstat(stream.fileno())

            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise RuntimeError("ChatGPT credentials must be an owner-controlled regular file")

            if stat.S_IMODE(info.st_mode) != _PRIVATE_MODE:
                raise RuntimeError("Protect ChatGPT credentials with chmod 600 before continuing")

            try:
                data = json.load(stream)
            except ValueError:
                raise RuntimeError("ChatGPT credential file is invalid") from None

        if (
            not isinstance(data, dict) or not isinstance(data.get("accounts"), dict)
            or not isinstance(data.get("host_id"), str)
        ):
            raise RuntimeError("ChatGPT credential file is invalid")

        return data

    def save(self, data):
        # Keep the complete rotating token set in one atomic replacement.
        descriptor, temporary = tempfile.mkstemp(dir=self._path.parent, prefix=".chatgpt-")

        try:
            with os.fdopen(descriptor, "w") as stream:
                os.fchmod(stream.fileno(), _PRIVATE_MODE)
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())

            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
