"""Download guide sources."""

import urllib.request

from .release import release_version

_DOWNLOAD_TIMEOUT = 60
_USER_AGENT = f"Tivu/{release_version()}"


class SourceReader:
    def __init__(self, settings):
        self._settings = settings

    def fetch(self, source):
        request = urllib.request.Request(
            self._settings[source.value + "_url"],
            headers={"User-Agent": _USER_AGENT},
        )

        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
            return response.read()
