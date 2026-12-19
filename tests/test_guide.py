import threading
import unittest
from unittest.mock import Mock, call, patch

from guide_data import _EPG, _PLAYLIST

from tivu.domain import SECONDS_PER_MINUTE, Source
from tivu.guide import GuideService
from tivu.recorder import Recorder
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
            {
                "sources": {"disable_channels": []},
                "recording": {"start_padding_seconds": 0, "end_padding_seconds": 0},
                "llm": {},
            },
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

    def test_startup_refresh(self):
        now = 1_000
        interval = SECONDS_PER_MINUTE
        refresh = list(map(call, Source))
        cases = (
            ("first launch", {}, refresh),
            ("missing EPG", {Source.CHANNELS: now}, refresh),
            ("failed playlist", {Source.CHANNELS: None, Source.EPG: now}, refresh),
            ("stale playlist", {Source.CHANNELS: now - interval - 1, Source.EPG: now}, refresh),
            ("stale EPG", {Source.CHANNELS: now, Source.EPG: now - interval - 1}, refresh),
            ("fresh", {Source.CHANNELS: now, Source.EPG: now - interval}, []),
        )

        for label, successes, expected in cases:
            with self.subTest(label=label):
                self._check_startup(now, interval, successes, expected)

    def _check_startup(self, now, interval, successes, expected):
        clock = [0]
        config = {
            "sources": {"refresh_minutes": interval / SECONDS_PER_MINUTE, "disable_channels": []},
            "recording": {"start_padding_seconds": 0, "end_padding_seconds": 0},
        }
        stop = Mock()
        stop.is_set.side_effect = lambda: clock[0] > 2 * interval
        store = Mock()
        store.source_status.return_value = [
            {"name": source, "last_success": success} for source, success in successes.items()
        ]
        store.channels.return_value = parse_channels(_PLAYLIST)
        reader = Mock()
        reader.cached.return_value = None
        reader.fetch.side_effect = [_PLAYLIST.encode(), _EPG]
        llm = Mock()
        llm.available.return_value = False

        instance = Recorder.__new__(Recorder)
        instance._config = config
        instance._guide = GuideService(config, store, reader, llm, threading.Lock(), stop)
        instance._stop_event = stop
        ticks = []
        instance._periodic_cycle = lambda: ticks.append(clock[0])

        def wait(seconds):
            clock[0] += seconds
            return stop.is_set()

        with (
            patch.object(stop, "wait", side_effect=wait),
            patch("tivu.recorder.time.monotonic", side_effect=lambda: clock[0]),
            patch("tivu.guide.time.time", return_value=now),
        ):
            instance.refresh_loop()

        self.assertEqual(reader.fetch.call_args_list, expected)
        self.assertEqual(ticks, [interval, 2 * interval])
