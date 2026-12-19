import io
import unittest
from unittest.mock import patch

from tivu.domain import Source
from tivu.release import release_version
from tivu.source_driver import SourceReader


class SourceDriverTests(unittest.TestCase):
    def test_fetch_identifies_release(self):
        url = "https://example.com/playlist.m3u"

        with patch("tivu.source_driver.urllib.request.urlopen") as request:
            request.return_value.__enter__.return_value = io.BytesIO(b"playlist")
            reader = SourceReader({"channels_url": url})
            self.assertEqual(reader.fetch(Source.CHANNELS), b"playlist")

        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, url)
        self.assertEqual(sent.get_header("User-agent"), f"Tivu/{release_version()}")
