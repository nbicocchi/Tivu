import time
import unittest

from guide_data import _EPG, _PLAYLIST

from tivu.domain import ChannelState
from tivu.sources import parse_channels, parse_epg


class SourceTests(unittest.TestCase):
    def test_invalid_programme_window(self):
        channels = parse_channels(_PLAYLIST)

        for stop in (b"20991210190000", b"20991210200000"):
            epg = _EPG.replace(b"20991210210000", stop)

            with self.subTest(stop=stop):
                self.assertEqual(parse_epg(epg, channels, 0), [])

    def test_playlist_icons(self):
        icon = "https://example.com/logo.png"
        playlist = _PLAYLIST.replace('tvg-id="one"', f'tvg-id="one" tvg-logo="{icon}"')
        channels = parse_channels(playlist)
        self.assertEqual(channels[0]["icon"], icon)
        self.assertEqual(channels[1]["icon"], "")

    def test_invalid_icons(self):
        for icon in ("", "file:///logo.png", "javascript:alert(1)", "/logo.png", "http://["):
            with self.subTest(icon=icon):
                playlist = _PLAYLIST.replace(
                    'tvg-id="one"', f'tvg-id="one" tvg-logo="{icon}"',
                )
                self.assertEqual(parse_channels(playlist)[0]["icon"], "")

    def test_programme_categories(self):
        epg = _EPG.replace(
            b"<title>Available programme</title>",
            b"<title>Available programme</title>"
            b"<category> Film </category><category>Commedia</category>"
            b"<category>Film</category><category> </category><category/>",
        )
        programmes = parse_epg(epg, parse_channels(_PLAYLIST, ["*Sky*"]), 0)
        self.assertEqual(programmes[0]["categories"], ["Film", "Commedia"])

    def test_missing_categories(self):
        programmes = parse_epg(_EPG, parse_channels(_PLAYLIST, ["*Sky*"]), 0)
        self.assertEqual(programmes[0]["categories"], [])

    def test_available_channels(self):
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels[1]["state"], ChannelState.DISABLED)
        programmes = parse_epg(_EPG, channels, time.time())
        self.assertEqual([row["title"] for row in programmes], ["Available programme"])

    def test_bad_sources(self):
        with self.assertRaises(ValueError):
            parse_channels("<html>Error</html>")

        with self.assertRaises(ValueError):
            parse_epg(b"<html/>", [], 0)

    def test_quality_selection(self):
        channels = parse_channels(
            _PLAYLIST + '#EXTINF:-1 tvg-id="one",Channel One (1080p)\nhttps://example.com/better\n'
        )
        self.assertEqual(channels[0]["url"], "https://example.com/better")

    def test_ambiguous_names(self):
        epg = _EPG.replace(b"Channel Two", b"Channel One")
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        channels[0]["epg_id"] = ""
        self.assertEqual(parse_epg(epg, channels, 0), [])
