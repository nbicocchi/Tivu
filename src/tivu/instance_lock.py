"""Single-daemon lock for a shared resource."""

import fcntl
from pathlib import Path


class InstanceLock:
    def __init__(self, path, resource="database"):
        self._path = Path(f"{path}.lock")
        self._resource = resource
        self._stream = None

    def __enter__(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self._path.open("a")

        try:
            fcntl.flock(self._stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._stream.close()
            raise RuntimeError(f"Another daemon is already using this {self._resource}")

        return self

    def __exit__(self, *args):
        self._stream.close()
