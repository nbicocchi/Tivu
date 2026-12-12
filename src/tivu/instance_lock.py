"""Single-daemon lock for a recording database."""

import fcntl
from pathlib import Path


class InstanceLock:
    def __init__(self, database):
        self._path = Path(database + ".lock")
        self._stream = None

    def __enter__(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self._path.open("a")

        try:
            fcntl.flock(self._stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._stream.close()
            raise RuntimeError("Another daemon is already using this database")

        return self

    def __exit__(self, *args):
        self._stream.close()
