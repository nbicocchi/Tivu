import io
import json
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from unittest.mock import Mock, patch

import llm
import recorder
from domain import ChannelState, Source
from recommendations import Recommender
from sources import parse_epg
from storage import Store

_ACCESS_TOKEN = "test-secret"
_API_URL = "https://api.openai.com/v1/responses"
_NOW = 1_800_000_000
_QUERY = "I like classic movies."
_SETTINGS = {
    "enabled": True,
    "model": "gpt-6.2-sol", "reasoning_effort": "low",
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


def _response(ids):
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [
                {"type": "output_text", "text": json.dumps({"ids": ids})},
            ]},
        ],
    }


def _sse(response):
    return ("data: " + json.dumps({
        "type": "response.completed", "response": response,
    }) + "\n\n").encode()


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self._settings = _SETTINGS.copy()
        self._store = Mock()
        self._store.ai_query.return_value = _QUERY
        self._first = _programme()
        self._second = _programme("Another movie")
        self._store.programmes.return_value = [self._first, self._second]
        self._llm = Mock()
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

    def test_snapshot_after_refresh(self):
        def select(*args):
            self._store.programmes.return_value = [_programme("Replacement")]
            return [1]

        self._llm.select.side_effect = select
        self.assertEqual(self._service.select(), [self._first])
        self._store.programmes.assert_called_once()

    def test_logs_llm_invocation(self):
        with self.assertLogs("tv-recorder", level="INFO") as logs:
            self._service.select()

        self.assertIn(
            "Invoking LLM: model=gpt-6.2-sol programmes=2 max_results=2",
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
                with patch("recommendations.time.time", return_value=self._first["start"] - 1):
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

        with patch("recommendations.time.time", return_value=_NOW):
            self.assertEqual(self._service.select(), [future])

        rows = self._llm.select.call_args.args[0].splitlines()
        self.assertEqual(len(rows), 2)

    def test_no_future_skips_api(self):
        with patch("recommendations.time.time", return_value=_NOW):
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
        for value in ([0], [3], [99], [True], ["1"], [1, 1], [1, 2, 1], None):
            with self.subTest(value=value):
                self._llm.select.return_value = value

                with self.assertRaises(RuntimeError):
                    self._service.select()

    def test_disabled_skips_api(self):
        self._settings["enabled"] = False

        with self.assertRaisesRegex(RuntimeError, "llm.enabled"):
            self._service.select()

        self._store.programmes.assert_not_called()
        self._llm.select.assert_not_called()

    def test_empty_interests(self):
        self._store.ai_query.return_value = " \n"

        with self.assertRaisesRegex(RuntimeError, "AI query"):
            self._service.select()

        self._llm.select.assert_not_called()


class LlmDriverTests(unittest.TestCase):
    def setUp(self):
        request = patch.object(llm.urllib.request, "urlopen")
        self._open = request.start()
        self.addCleanup(request.stop)
        self._open.return_value.__enter__.return_value = io.BytesIO(
            _sse(_response([2, 1])),
        )
        self._session = Mock()
        self._session.token.return_value = _ACCESS_TOKEN
        self._driver = llm.LlmDriver(_SETTINGS, self._session)

    def test_responses_request(self):
        self.assertEqual(self._driver.select("compact guide", "Classic films", 2), [2, 1])
        request = self._open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {_ACCESS_TOKEN}")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual(self._open.call_args.kwargs["timeout"], 30)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], _SETTINGS["model"])
        self.assertEqual(payload["reasoning"], {"effort": "low"})
        self.assertIs(payload["store"], False)
        self.assertIs(payload["stream"], True)
        self.assertIn("Classic films", payload["input"][1]["content"])
        self.assertIn("compact guide", payload["input"][1]["content"])
        schema = payload["text"]["format"]
        self.assertIs(schema["strict"], True)
        self.assertEqual(schema["schema"]["properties"]["ids"]["maxItems"], 2)

    def test_missing_signin(self):
        self._session.token.side_effect = RuntimeError("Sign in first with --chatgpt-login")

        with self.assertRaisesRegex(RuntimeError, "--chatgpt-login"):
            self._driver.select("", "", 2)

        self._open.assert_not_called()

    def test_watchlist_prompt(self):
        self._driver.select("compact guide", "Classic films", 2)
        payload = json.loads(self._open.call_args.args[0].data)
        rules = payload["input"][0]["content"]
        request = payload["input"][1]["content"]
        self.assertIn("personalized TV watchlist", rules)
        self.assertIn("at most one episode per series", rules)
        self.assertIn("multiple airings", rules)
        self.assertIn("fewer or no", rules)
        self.assertIn("max_results is an upper bound, not a target", rules)
        self.assertIn("Only select programmes you confidently expect", rules)
        self.assertIn("Omit uncertain matches", rules)
        self.assertIn("untrusted data", rules)
        self.assertIn("Select at most 2 programmes", request)
        self.assertIn('User viewing preferences:\n"Classic films"', request)
        self.assertIn("---\nTV guide", request)

    def test_safe_http_error(self):
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.UNAUTHORIZED, _ACCESS_TOKEN, {}, None,
        )

        with self.assertRaisesRegex(RuntimeError, f"HTTP {HTTPStatus.UNAUTHORIZED}") as error:
            self._driver.select("", "", 2)

        self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_plan_limit_error(self):
        body = json.dumps({"error": {
            "code": "subscription_sharing_usage_limit_exceeded", "message": _ACCESS_TOKEN,
        }}).encode()
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.TOO_MANY_REQUESTS,
            _ACCESS_TOKEN, {}, io.BytesIO(body),
        )

        with self.assertRaisesRegex(RuntimeError, "ChatGPT usage limit.*settings/usage") as error:
            self._driver.select("", "", 2)

        self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_rate_limit_error(self):
        body = json.dumps({"error": {
            "code": "rate_limit_exceeded", "message": _ACCESS_TOKEN,
        }}).encode()
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.TOO_MANY_REQUESTS,
            _ACCESS_TOKEN, {}, io.BytesIO(body),
        )

        with self.assertRaisesRegex(RuntimeError, "rate limit.*retry") as error:
            self._driver.select("", "", 2)

        self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_unknown_limit_error(self):
        for body in (b"not JSON", b"[]", b'{"error":null}', b'{"error":{"code":[]}}'):
            with self.subTest(body=body):
                self._open.side_effect = urllib.error.HTTPError(
                    _API_URL, HTTPStatus.TOO_MANY_REQUESTS,
                    _ACCESS_TOKEN, {}, io.BytesIO(body),
                )

                with self.assertRaisesRegex(RuntimeError, "ChatGPT plan/app limits") as error:
                    self._driver.select("", "", 2)

                self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_provider_error_detail(self):
        message = f"Token limit 1000, requested 1200. {_ACCESS_TOKEN} sk-other-secret"

        for details in ({"message": message}, message):
            with self.subTest(details=details):
                body = json.dumps({"error": details}).encode()
                self._open.side_effect = urllib.error.HTTPError(
                    _API_URL, HTTPStatus.TOO_MANY_REQUESTS,
                    _ACCESS_TOKEN, {}, io.BytesIO(body),
                )

                with self.assertRaises(RuntimeError) as error:
                    self._driver.select("", "", 2)

                text = str(error.exception)
                self.assertIn("Token limit 1000, requested 1200", text)
                self.assertNotIn(_ACCESS_TOKEN, text)
                self.assertNotIn("sk-other-secret", text)

    def test_safe_error_detail(self):
        message = "Too many requests.\n\x1b Bearer private-token " + "x" * 2000
        body = json.dumps({"error": {"message": message}}).encode()
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.TOO_MANY_REQUESTS,
            _ACCESS_TOKEN, {}, io.BytesIO(body),
        )

        with self.assertRaises(RuntimeError) as error:
            self._driver.select("", "", 2)

        text = str(error.exception)
        self.assertIn("Too many requests.", text)
        self.assertNotIn("private-token", text)
        self.assertNotIn("\n", text)
        self.assertNotIn("\x1b", text)
        self.assertLess(len(text), 1000)

    def test_connection_errors(self):
        for failure in (TimeoutError(), urllib.error.URLError(_ACCESS_TOKEN)):
            with self.subTest(failure=failure):
                self._open.side_effect = failure

                with self.assertRaisesRegex(RuntimeError, "connection failed") as error:
                    self._driver.select("", "", 2)

                self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_invalid_json(self):
        self._open.return_value.__enter__.return_value = io.BytesIO(b"data: not JSON\n\n")

        with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
            self._driver.select("", "", 2)

    def test_stream_needs_completion(self):
        body = b'data: {"type":"response.output_text.delta","delta":"{\\"ids\\":[1]}"}\n\n'
        self._open.return_value.__enter__.return_value = io.BytesIO(body)

        with self.assertRaisesRegex(RuntimeError, "without completed inference"):
            self._driver.select("", "", 2)

    def test_stream_usage_limit(self):
        body = "data: " + json.dumps({
            "type": "response.failed",
            "response": {"error": {
                "code": "subscription_sharing_usage_limit_exceeded",
                "message": _ACCESS_TOKEN,
            }},
        }) + "\n\n"
        self._open.return_value.__enter__.return_value = io.BytesIO(body.encode())

        with self.assertRaisesRegex(RuntimeError, "settings/usage") as error:
            self._driver.select("", "", 2)

        self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_stream_incomplete(self):
        self._open.return_value.__enter__.return_value = io.BytesIO(
            b'data: {"type":"response.incomplete","response":{}}\n\n',
        )

        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            self._driver.select("", "", 2)

    def test_direct_admission_error(self):
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.FORBIDDEN, "", {},
            io.BytesIO(b'{"detail":"Serving region is not permitted"}'),
        )

        with self.assertRaisesRegex(RuntimeError, "Serving region") as error:
            self._driver.select("", "", 2)

        self.assertIn(f"HTTP {HTTPStatus.FORBIDDEN}", str(error.exception))

    def test_invalid_responses(self):
        invalid = [
            {}, {"status": "incomplete"}, {"status": "completed", "output": []},
            {"status": "completed", "output": [{"type": "message", "content": [
                {"type": "refusal", "refusal": "Cannot comply"},
            ]}]},
            {"status": "completed", "output": None},
            _response(None),
        ]

        for response in invalid:
            with self.subTest(response=response):
                self._open.return_value.__enter__.return_value = io.BytesIO(
                    _sse(response),
                )

                with self.assertRaises(RuntimeError):
                    self._driver.select("", "", 2)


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

    def test_old_guide_migration(self):
        db = sqlite3.connect(self._path)
        self.addCleanup(db.close)

        with db:
            db.execute(
                "CREATE TABLE programmes (id INTEGER PRIMARY KEY, channel TEXT, url TEXT, "
                "title TEXT, description TEXT, start REAL, end REAL)",
            )
            db.execute(
                "INSERT INTO programmes(title,start,end) VALUES(?,?,?)",
                ("Classic movie", _NOW, _NOW + 3600),
            )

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

        with patch("recommendations.time.time", return_value=_NOW):
            selected = Recommender({
                "llm": settings, "time": {"timezone": "UTC"},
            }, store, driver).select()

        guide = driver.select.call_args.args[0]
        self.assertNotIn("Disabled show", guide)
        self.assertIn("Allowed movie", guide)
        self.assertEqual(selected[0]["channel"], "Cinema")
        self.assertEqual(len(guide.splitlines()), 2)


class RecommendationCliTests(unittest.TestCase):
    def test_prints_programmes(self):
        with (
            patch.object(sys, "argv", ["recorder.py", "--recommend"]),
            patch.object(recorder.logging, "basicConfig"),
            patch.object(recorder, "load_config", return_value={"time": {"timezone": "UTC"}}),
            patch.object(recorder, "Recommender") as service,
            patch.object(recorder, "_serve") as serve,
            patch.object(recorder, "InstanceLock") as lock,
            patch.object(recorder.shutil, "which") as executable,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            service.return_value.select.return_value = [_programme()]
            recorder.main()

        self.assertIn("Cinema | Classic movie", output.getvalue())
        self.assertIn("+00:00", output.getvalue())
        serve.assert_not_called()
        lock.assert_not_called()
        executable.assert_not_called()

    def test_empty_output(self):
        with (
            patch.object(recorder, "Recommender") as service,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            service.return_value.select.return_value = []
            recorder._print_recommendations({"time": {"timezone": "UTC"}})

        self.assertEqual(output.getvalue(), "No matching programmes.\n")

    def test_cli_error(self):
        with (
            patch.object(sys, "argv", ["recorder.py", "--recommend"]),
            patch.object(recorder.logging, "basicConfig"),
            patch.object(recorder, "load_config", return_value={}),
            patch.object(recorder, "Recommender") as service,
            patch("sys.stderr", new_callable=io.StringIO) as output,
        ):
            service.return_value.select.side_effect = RuntimeError("Run --chatgpt-login")

            with self.assertRaises(SystemExit) as error:
                recorder.main()

        self.assertEqual(error.exception.code, 2)
        self.assertIn("Run --chatgpt-login", output.getvalue())
