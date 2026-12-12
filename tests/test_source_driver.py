import io
import tempfile
import unittest
from importlib.metadata import version
from unittest.mock import patch

from tivu.domain import Source
from tivu.source_driver import SourceReader


class SourceDriverTests(unittest.TestCase):
    def test_fetch_identifies_release(self):
        url = "https://example.com/playlist.m3u"

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("tivu.source_driver.urllib.request.urlopen") as request,
        ):
            request.return_value.__enter__.return_value = io.BytesIO(b"playlist")
            reader = SourceReader({"channels_url": url}, directory)
            self.assertEqual(reader.fetch(Source.CHANNELS), b"playlist")

        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, url)
        self.assertEqual(sent.get_header("User-agent"), f"Tivu/{version('tivu')}")
