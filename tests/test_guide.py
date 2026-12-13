import threading
import unittest
from unittest.mock import Mock, patch

from guide_data import _EPG, _PLAYLIST

from tivu.domain import RefreshMode, Source
from tivu.guide import GuideService
from tivu.sources import parse_channels


class RefreshLoopTests(unittest.TestCase):
    def test_manual_refresh(self):
        reader = Mock()
        reader.fetch.side_effect = [_PLAYLIST.encode(), _EPG]
        reader.cached.return_value = None
        store = Mock()
        store.channels.return_value = parse_channels(_PLAYLIST)
        llm = Mock()
        llm.available.return_value = False
        instance = GuideService(
            {"sources": {"disable_channels": []}, "llm": {}},
            store, reader, llm, threading.Lock(), threading.Event(),
        )
        instance.refresh_sources()
        self.assertEqual(
            [call.args for call in reader.fetch.call_args_list],
            [(Source.CHANNELS,), (Source.EPG,)],
        )

    def test_manual_refresh_failure(self):
        reader = Mock()
        reader.fetch.side_effect = OSError("Offline")
        store = Mock()
        instance = GuideService(
            {"sources": {}, "llm": {}}, store, reader, Mock(),
            threading.Lock(), threading.Event(),
        )

        with self.assertLogs("tivu", level="ERROR"), self.assertRaisesRegex(RuntimeError, "Offline"):
            instance.refresh_sources()

        self.assertEqual(reader.fetch.call_count, len(Source))
        self.assertEqual(store.fail_source.call_count, len(Source))

    def _run_loop(self, *args):
        clock = [0]
        stop = Mock()
        stop.is_set.side_effect = lambda: clock[0] > 60

        def advance(seconds):
            clock[0] += seconds

        stop.wait.side_effect = advance
        instance = GuideService(
            {"sources": {"refresh_minutes": 1}, "llm": {}},
            Mock(), Mock(), Mock(), threading.Lock(), stop,
        )
        downloads = []
        instance.refresh = lambda source: downloads.append((source, clock[0]))

        with patch("tivu.guide.time.monotonic", side_effect=lambda: clock[0]):
            instance.refresh_loop(*args)

        return downloads

    def test_delayed_first_refresh(self):
        self.assertEqual(self._run_loop(), [(source, 60) for source in Source])

    def test_forced_then_periodic(self):
        self.assertEqual(
            self._run_loop(RefreshMode.IMMEDIATE),
            [(source, tick) for tick in (0, 60) for source in Source],
        )
