"""Source downloads and atomic cache replacement."""

import urllib.request
from importlib.metadata import version
from pathlib import Path

_DOWNLOAD_TIMEOUT = 60
_USER_AGENT = f"Tivu/{version('tivu')}"


class SourceReader:
    def __init__(self, settings, directory):
        self._settings = settings
        self._directory = Path(directory)
        self._directory.mkdir(parents=True, exist_ok=True)

    def fetch(self, source):
        request = urllib.request.Request(
            self._settings[source.value + "_url"],
            headers={"User-Agent": _USER_AGENT},
        )

        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
            return response.read()

    def cached(self, source):
        path = self._directory / source.value
        return path.read_bytes() if path.exists() else None

    def cache(self, source, data):
        temporary = self._directory / (source.value + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(self._directory / source.value)
