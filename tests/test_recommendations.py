import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.domain import ChannelState, Source
from tivu.recommendations import Recommender
from tivu.sources import parse_epg
from tivu.storage import Store

_NOW = 1_800_000_000
_QUERY = "I like classic movies."
_SETTINGS = {
    "endpoints": [{
        "driver": "openai", "model": "gpt-6.2-sol", "reasoning_effort": "low",
    }],
    "max_results": 2,
    "max_programmes": 100,
    "timeout_seconds": 30,
}


def _programme(title="Classic movie"):
    return {
        "id": 99, "channel": "Cinema", "url": "https://example.com/stream",
        "title": title, "subtitle": "Restored edition", "year": "1954",
        "categories": ["Film", "Drama"], "description": "A classic film.",
        "start": _NOW, "end": _NOW + 3600,
    }


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self._settings = _SETTINGS.copy()
        self._store = Mock()
        self._store.ai_query.return_value = _QUERY
        self._first = _programme()
        self._second = _programme("Another movie")
        self._store.programmes.return_value = [self._first, self._second]
        self._llm = Mock()
        self._llm.available.return_value = True
        self._llm.select.return_value = [2, 1]
        self._config = {"llm": self._settings, "time": {"timezone": "UTC"}}
        self._service = Recommender(
            self._config, self._store, self._llm,
        )

    def test_compact_snapshot(self):
        self.assertEqual(self._service.select(), [self._second, self._first])
        guide, interests, limit = self._llm.select.call_args.args
        rows = [json.loads(row) for row in guide.splitlines()]
        self.assertEqual(rows[0], [
            "id", "title", "subtitle", "year", "start_hour", "end_hour", "genres", "description",
        ])
        self.assertEqual(rows[1], [
            1, "Classic movie", "Restored edition", "1954", 8, 9,
            ["Film", "Drama"], "A classic film.",
        ])
        self.assertEqual(rows[2][0], 2)
        self.assertNotIn(self._first["url"], guide)
        self.assertNotIn(self._first["channel"], guide)
        self.assertNotIn(str(_NOW), guide)
        self.assertEqual(interests, _QUERY)
        self.assertEqual(limit, self._settings["max_results"])

    def test_transient_query(self):
        query = "Documentaries about space"
        self.assertEqual(self._service.select(query), [self._second, self._first])
        self.assertEqual(self._llm.select.call_args.args[1], query)
        self._store.ai_query.assert_not_called()
        self._store.save_ai_query.assert_not_called()

    def test_snapshot_after_refresh(self):
        def select(*args):
            self._store.programmes.return_value = [_programme("Replacement")]
            return [1]

        self._llm.select.side_effect = select
        self.assertEqual(self._service.select(), [self._first])
        self._store.programmes.assert_called_once()

    def test_logs_llm_invocation(self):
        with self.assertLogs("tivu", level="INFO") as logs:
            self._service.select()

        self.assertIn(
            "Invoking LLM: programmes=2 max_results=2",
            logs.output[0],
        )
        self.assertNotIn(_QUERY, logs.output[0])

    def test_local_broadcast_hours(self):
        self._config["time"]["timezone"] = "Europe/Rome"
        cases = [
            ("2026-01-01T22:30:00+00:00", "2026-01-02T00:45:00+00:00", [23, 1]),
            ("2026-06-01T22:30:00+00:00", "2026-06-02T00:45:00+00:00", [0, 2]),
        ]

        for start, end, expected in cases:
            with self.subTest(start=start):
                self._first["start"] = datetime.fromisoformat(start).timestamp()
                self._first["end"] = datetime.fromisoformat(end).timestamp()
                with patch("tivu.recommendations.time.time", return_value=self._first["start"] - 1):
                    self._service.select()
                row = json.loads(self._llm.select.call_args.args[0].splitlines()[1])
                self.assertEqual(row[4:6], expected)
                self.assertTrue(all(type(hour) is int for hour in row[4:6]))

    def test_unknown_end_hour(self):
        self._first["end"] = None
        self._service.select()
        row = json.loads(self._llm.select.call_args.args[0].splitlines()[1])
        self.assertIsNone(row[5])

    def test_programme_limit(self):
        programmes = [_programme(f"Movie {index}") for index in range(105)]
        self._store.programmes.return_value = programmes
        self._llm.select.return_value = [100]

        self.assertEqual(self._service.select(), [programmes[99]])
        guide = self._llm.select.call_args.args[0]
        rows = [json.loads(row) for row in guide.splitlines()]
        self.assertEqual(len(rows), 101)
        self.assertEqual(rows[-1][0], 100)

    def test_text_compaction(self):
        self._first["title"] = 'A "film"\nwith\tspaces'
        self._first["description"] = "Long description. " * 100
        self._service.select()
        guide = self._llm.select.call_args.args[0]
        rows = [json.loads(row) for row in guide.splitlines()]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1], 'A "film" with spaces')
        self.assertLess(len(rows[1][-1]), len(self._first["description"]))
        self.assertTrue(rows[1][-1].endswith("…"))

    def test_unique_titles(self):
        repeat = {
            **self._first, "channel": "Other channel", "subtitle": "Another episode",
            "start": self._first["start"] + 3600,
        }
        self._store.programmes.return_value = [self._first, repeat, self._second]
        self._settings["max_programmes"] = 2

        self.assertEqual(self._service.select(), [self._second, self._first])
        guide = self._llm.select.call_args.args[0]
        rows = [json.loads(row) for row in guide.splitlines()]
        self.assertEqual([row[1] for row in rows[1:]], ["Classic movie", "Another movie"])
        self.assertEqual([row[0] for row in rows[1:]], [1, 2])

    def test_normalized_title_dedup(self):
        repeat = {**self._first, "title": "  CLASSIC \n movie  "}
        self._store.programmes.return_value = [self._first, repeat, self._second]

        self.assertEqual(self._service.select(), [self._second, self._first])
        self.assertEqual(len(self._llm.select.call_args.args[0].splitlines()), 3)

    def test_empty_guide_skips_api(self):
        self._store.programmes.return_value = []
        self.assertEqual(self._service.select(), [])
        self._llm.select.assert_not_called()

    def test_only_future_starts(self):
        future = {**self._first, "start": _NOW + 1}
        self._store.programmes.return_value = [
            {**self._first, "start": _NOW - 1},
            {**self._first, "start": _NOW},
            future,
        ]
        self._settings["max_programmes"] = 1
        self._llm.select.return_value = [1]

        with patch("tivu.recommendations.time.time", return_value=_NOW):
            self.assertEqual(self._service.select(), [future])

        rows = self._llm.select.call_args.args[0].splitlines()
        self.assertEqual(len(rows), 2)

    def test_no_future_skips_api(self):
        with patch("tivu.recommendations.time.time", return_value=_NOW):
            self.assertEqual(self._service.select(), [])

        self._llm.select.assert_not_called()

    def test_description_limit(self):
        self._first["description"] = "x" * 1000
        self._service.select()
        guide = self._llm.select.call_args.args[0]
        row = json.loads(guide.splitlines()[1])
        self.assertLessEqual(len(row[-1]), 500)

    def test_no_matches(self):
        self._llm.select.return_value = []
        self.assertEqual(self._service.select(), [])

    def test_invalid_ids(self):
        cases = [
            ([0, 3, 99, True, "1", None, {}, []], []),
            ([1, 1], [self._first]),
            ([1, 2, 1], [self._first, self._second]),
            ([99, True, 2, "1", 2, 1, None], [self._second, self._first]),
        ]

        for value, expected in cases:
            with self.subTest(value=value):
                self._llm.select.return_value = value
                self.assertEqual(self._service.select(), expected)

    def test_limit_after_filtering(self):
        self._settings["max_results"] = 1
        self._llm.select.return_value = [99, True, {}, [], 2, 2, 1]
        self.assertEqual(self._service.select(), [self._second])

    def test_invalid_selection(self):
        for value in (None, {}, "1"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self._llm.select.return_value = value
                self._service.select()

    def test_signed_out_skips_api(self):
        self._llm.available.return_value = False

        with self.assertRaisesRegex(RuntimeError, "--chatgpt-login"):
            self._service.select()

        self._store.programmes.assert_not_called()
        self._llm.select.assert_not_called()

    def test_empty_interests(self):
        self._store.ai_query.return_value = " \n"

        with self.assertRaisesRegex(RuntimeError, "AI query"):
            self._service.select()

        self._llm.select.assert_not_called()


class RecommendationDataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "recorder.sqlite"

    def test_metadata_round_trip(self):
        channels = [{
            "name": "Cinema", "epg_id": "cinema", "alias": "",
            "url": "https://example.com/stream",
        }]
        epg = b"""<tv><channel id="cinema"/>
        <programme channel="cinema" start="20990101000000 +0000" stop="20990101020000 +0000">
        <title>Classic movie</title><sub-title>Restored edition</sub-title>
        <date>19540101</date><category>Film</category><desc>A classic film.</desc>
        </programme></tv>"""
        programmes = parse_epg(epg, channels, _NOW)
        store = Store(self._path)
        store.save_source(Source.CHANNELS, channels, programmes, _NOW)
        loaded = store.programmes(_NOW)[0]
        self.assertEqual(loaded["year"], "1954")
        self.assertEqual(loaded["subtitle"], "Restored edition")
        self.assertEqual(loaded["description"], "A classic film.")
        store.set_channel_state("Cinema", ChannelState.DISABLED, _NOW)
        self.assertEqual(store.programmes(_NOW), [])

    def test_optional_metadata_reopen(self):
        store = Store(self._path)
        programme = _programme("Classic movie")
        programme.pop("year", None)
        programme.pop("subtitle", None)
        store.save_source(Source.EPG, [], [programme], _NOW)
        programme = Store(self._path).programmes(_NOW)[0]
        self.assertEqual(programme["title"], "Classic movie")
        self.assertEqual(programme["year"], "")
        self.assertEqual(programme["subtitle"], "")

    def test_disabled_not_sent(self):
        channels = [
            {"name": name, "epg_id": name, "alias": "", "url": "https://example.com/stream"}
            for name in ("Blocked", "Cinema")
        ]
        blocked = {**_programme("Disabled show"), "channel": "Blocked", "start": _NOW + 1}
        allowed = {**_programme("Allowed movie"), "start": _NOW + 2}
        store = Store(self._path)
        store.save_ai_query(_QUERY)
        store.save_source(Source.CHANNELS, channels, [blocked, allowed], _NOW)
        store.set_channel_state("Blocked", ChannelState.DISABLED, _NOW)
        driver = Mock()
        driver.select.return_value = [1]
        settings = {**_SETTINGS, "max_programmes": 1}

        with patch("tivu.recommendations.time.time", return_value=_NOW):
            selected = Recommender({
                "llm": settings, "time": {"timezone": "UTC"},
            }, store, driver).select()

        guide = driver.select.call_args.args[0]
        self.assertNotIn("Disabled show", guide)
        self.assertIn("Allowed movie", guide)
        self.assertEqual(selected[0]["channel"], "Cinema")
        self.assertEqual(len(guide.splitlines()), 2)
