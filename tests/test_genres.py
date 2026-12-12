import io
import json
import threading
import unittest
from unittest.mock import Mock, patch

from tivu.domain import Source
from tivu.genres import GenreNormalizer
from tivu.guide import GuideService
from tivu.llm import MAX_GENRES, LlmDriver

_SETTINGS = {
    "model": "test-model", "reasoning_effort": "low",
    "timeout_seconds": 30,
}
_MAPPING = {
    "Movie": ["Film"], "Film": ["Film"], "Comedy": ["Commedia"],
    "Romantic comedy": ["Commedia", "Romantico"],
}


class GenreTests(unittest.TestCase):
    def setUp(self):
        self._settings = _SETTINGS.copy()
        self._driver = Mock()
        self._driver.available.return_value = True
        self._driver.normalize.return_value = _MAPPING
        self._service = GenreNormalizer(self._settings, self._driver)
        self._programmes = [
            {"title": "First", "categories": ["Movie", "Film", "Comedy"]},
            {"title": "Second", "categories": ["Romantic comedy", "Comedy"]},
            {"title": "Unknown", "categories": []},
        ]

    def test_unique_genres(self):
        self._service.normalize(self._programmes)
        self._driver.normalize.assert_called_once_with(sorted(_MAPPING))
        self.assertEqual(self._programmes, [
            {"title": "First", "categories": ["Film", "Commedia"]},
            {"title": "Second", "categories": ["Commedia", "Romantico"]},
            {"title": "Unknown", "categories": []},
        ])

    def test_signed_out_keeps_genres(self):
        self._driver.available.return_value = False
        self._service.normalize(self._programmes)
        self._driver.normalize.assert_not_called()
        self.assertEqual(self._programmes[0]["categories"], ["Movie", "Film", "Comedy"])

    def test_empty_skips_llm(self):
        for programmes in ([], [{"categories": []}]):
            self._service.normalize(programmes)

        self._driver.normalize.assert_not_called()

    def test_mapping_is_atomic(self):
        invalid = [
            None, [], {}, {**_MAPPING, "Extra": ["Other"]},
            {**_MAPPING, "Romantic comedy": []},
            {**_MAPPING, "Romantic comedy": "Commedia"},
            {**_MAPPING, "Romantic comedy": [None]},
            {**_MAPPING, "Romantic comedy": [" "]},
        ]

        for mapping in invalid:
            with self.subTest(mapping=mapping):
                self._driver.normalize.return_value = mapping

                with self.assertLogs("tv-recorder", level="ERROR"):
                    self._service.normalize(self._programmes)

                self.assertEqual(
                    self._programmes[0]["categories"], ["Movie", "Film", "Comedy"],
                )
                self.assertEqual(
                    self._programmes[1]["categories"], ["Romantic comedy", "Comedy"],
                )

    def test_failure_keeps_originals(self):
        self._driver.normalize.side_effect = RuntimeError("Unavailable")

        with self.assertLogs("tv-recorder", level="ERROR"):
            self._service.normalize(self._programmes)

        self.assertEqual(self._programmes[0]["categories"], ["Movie", "Film", "Comedy"])

    def test_flexible_category_count(self):
        for count in (MAX_GENRES - 1, MAX_GENRES, MAX_GENRES + 1):
            with self.subTest(count=count):
                programmes = [{"categories": ["Original"]}]
                self._driver.normalize.return_value = {
                    "Original": [f"Genre {index}" for index in range(count)],
                }

                with self.assertNoLogs("tv-recorder", level="ERROR"):
                    self._service.normalize(programmes)

                self.assertEqual(len(programmes[0]["categories"]), count)

    def test_label_deduplication(self):
        self._driver.normalize.return_value = {
            **_MAPPING, "Movie": [" Film "], "Comedy": ["  commedia  ", "Commedia"],
        }
        self._service.normalize(self._programmes)
        self.assertEqual(self._programmes[0]["categories"], ["Film", "commedia"])
        self.assertEqual(self._programmes[1]["categories"], ["commedia", "Romantico"])

    def test_refresh_saves_normalized(self):
        reader = Mock()
        reader.fetch.return_value = b"<tv/>"
        store = Mock()
        store.channels.return_value = []
        instance = GuideService(
            {
                "llm": self._settings,
                "recording": {"start_padding_seconds": 0, "end_padding_seconds": 0},
            },
            store, reader, self._driver, threading.Lock(), threading.Event(),
        )

        with (
            patch("tivu.guide.parse_epg", return_value=self._programmes),
            patch("tivu.guide.Recommender") as recommender,
            self.assertLogs("tv-recorder", level="INFO") as logs,
        ):
            recommender.return_value.select.return_value = []
            instance.refresh(Source.EPG)

        downloaded = next(
            index for index, line in enumerate(logs.output) if "Downloaded epg" in line
        )
        invoked = next(
            index for index, line in enumerate(logs.output) if "Invoking LLM:" in line
        )
        self.assertLess(downloaded, invoked)
        saved = store.save_source.call_args.args[2]
        self.assertEqual(saved[0]["categories"], ["Film", "Commedia"])
        store.schedule_ai.assert_called_once()

    def test_skip_playlist_genres(self):
        reader = Mock()
        reader.fetch.return_value = b"#EXTINF:-1,Channel\nhttps://example.com/live\n"
        reader.cached.return_value = b"<tv/>"
        store = Mock()
        instance = GuideService(
            {"llm": self._settings, "sources": {"disable_channels": []}},
            store, reader, self._driver, threading.Lock(), threading.Event(),
        )
        with patch("tivu.guide.parse_epg", return_value=self._programmes):
            instance.refresh(Source.CHANNELS)

        saved = store.save_source.call_args.args[2]
        self.assertEqual(saved[0]["categories"], ["Movie", "Film", "Comedy"])
        self._driver.normalize.assert_not_called()
        store.schedule_ai.assert_not_called()


class GenreDriverTests(unittest.TestCase):
    def test_mapping_request(self):
        response = {
            "status": "completed",
            "output": [{"type": "message", "content": [{
                "type": "output_text", "text": json.dumps(_MAPPING),
            }]}],
        }
        stream = io.BytesIO(("data: " + json.dumps({
            "type": "response.completed", "response": response,
        }) + "\n\n").encode())
        session = Mock()
        session.token.return_value = "test-token"
        driver = LlmDriver(_SETTINGS, session)

        with patch("tivu.llm.urllib.request.urlopen") as request:
            request.return_value.__enter__.return_value = stream
            self.assertEqual(driver.normalize(sorted(_MAPPING)), _MAPPING)

        payload = json.loads(request.call_args.args[0].data)
        self.assertEqual(json.loads(payload["input"][1]["content"]), sorted(_MAPPING))
        rules = payload["input"][0]["content"]
        self.assertIn("Merge synonyms, translations", rules)
        self.assertIn("predominant language of the supplied categories", rules)
        self.assertIn("No fixed taxonomy", rules)
        self.assertIn("at most 20 distinct simplified categories", rules)
        self.assertIn("untrusted data", rules)
        schema = payload["text"]["format"]["schema"]
        self.assertEqual(schema["required"], sorted(_MAPPING))
        self.assertEqual(set(schema["properties"]), set(_MAPPING))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["Movie"]["items"], {"type": "string"})
