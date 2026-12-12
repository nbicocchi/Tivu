import io
import json
import unittest
import urllib.error
from http import HTTPStatus
from unittest.mock import Mock, patch

from tivu.llm import LlmDriver
from tivu.openai_driver import OpenAIDriver

_SETTINGS = {"model": "test-model", "timeout_seconds": 30}
_ACCESS_TOKEN = "test-secret"
_API_URL = "https://api.openai.com/v1/responses"
_MESSAGES = [{"role": "system", "content": "Return JSON."}, {"role": "user", "content": "Test"}]
_OUTPUT = {
    "type": "json_schema", "name": "test", "strict": True,
    "schema": {"type": "object", "properties": {}, "additionalProperties": False},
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


class OpenAIDriverTests(unittest.TestCase):
    def test_available_without_token(self):
        session = Mock()
        session.available.return_value = False
        driver = OpenAIDriver(_SETTINGS, session)
        self.assertFalse(driver.available())
        session.token.assert_not_called()

    def test_structured_result(self):
        session = Mock()
        session.token.return_value = "test-token"
        driver = OpenAIDriver(_SETTINGS, session)
        event = {
            "type": "response.completed",
            "response": {"status": "completed", "output": [{
                "type": "message", "content": [{"type": "output_text", "text": "{}"}],
            }]},
        }

        with patch("tivu.openai_driver.urllib.request.urlopen") as request:
            request.return_value = io.BytesIO(f"data: {json.dumps(event)}\n\n".encode())
            self.assertEqual(driver.generate(_MESSAGES, _OUTPUT), {})

        payload = json.loads(request.call_args.args[0].data)
        self.assertEqual(payload["input"][0]["role"], "developer")
        self.assertEqual(payload["text"]["format"], _OUTPUT)
        self.assertNotIn("reasoning", payload)
        self.assertIs(payload["store"], False)
        self.assertIs(payload["stream"], True)
        self.assertEqual(_MESSAGES[0]["role"], "system")

    def test_local_skips_session(self):
        settings = {**_SETTINGS, "endpoints": [{
            "driver": "openai-compatible",
            "base_url": "http://localhost:1234/v1", "model": "local-model",
        }]}

        with patch("tivu.openai_driver.ChatGPTSession") as session:
            self.assertTrue(LlmDriver(settings).available())

        session.assert_not_called()


class OpenAIEndpointTests(unittest.TestCase):
    def setUp(self):
        request = patch("tivu.openai_driver.urllib.request.urlopen")
        self._open = request.start()
        self.addCleanup(request.stop)
        self._open.return_value.__enter__.return_value = io.BytesIO(_sse(_response([2, 1])))
        self._session = Mock()
        self._session.token.return_value = _ACCESS_TOKEN
        self._driver = LlmDriver({
            "endpoints": [{"driver": "openai", **_SETTINGS, "reasoning_effort": "low"}],
            "timeout_seconds": 30,
        }, self._session)

    def test_responses_request(self):
        self.assertEqual(self._driver.select("compact guide", "Classic films", 2), [2, 1])
        request = self._open.call_args.args[0]
        self.assertEqual(request.full_url, _API_URL)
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

    def test_safe_http_error(self):
        self._open.side_effect = urllib.error.HTTPError(
            _API_URL, HTTPStatus.UNAUTHORIZED, _ACCESS_TOKEN, {}, None,
        )

        with self.assertRaisesRegex(RuntimeError, f"HTTP {HTTPStatus.UNAUTHORIZED}") as error:
            self._driver.select("", "", 2)

        self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_limit_errors(self):
        cases = (
            ("subscription_sharing_usage_limit_exceeded", "ChatGPT usage limit.*settings/usage"),
            ("rate_limit_exceeded", "rate limit.*retry"),
        )

        for code, message in cases:
            with self.subTest(code=code):
                body = json.dumps({"error": {"code": code, "message": _ACCESS_TOKEN}}).encode()
                self._open.side_effect = urllib.error.HTTPError(
                    _API_URL, HTTPStatus.TOO_MANY_REQUESTS, "", {}, io.BytesIO(body),
                )

                with self.assertRaisesRegex(RuntimeError, message) as error:
                    self._driver.select("", "", 2)

                self.assertNotIn(_ACCESS_TOKEN, str(error.exception))

    def test_unknown_limit_error(self):
        for body in (b"not JSON", b"[]", b'{"error":null}', b'{"error":{"code":[]}}'):
            with self.subTest(body=body):
                self._open.side_effect = urllib.error.HTTPError(
                    _API_URL, HTTPStatus.TOO_MANY_REQUESTS, _ACCESS_TOKEN, {}, io.BytesIO(body),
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
                    _API_URL, HTTPStatus.TOO_MANY_REQUESTS, "", {}, io.BytesIO(body),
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
            _API_URL, HTTPStatus.TOO_MANY_REQUESTS, "", {}, io.BytesIO(body),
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
                "code": "subscription_sharing_usage_limit_exceeded", "message": _ACCESS_TOKEN,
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
            {"status": "completed", "output": None}, _response(None),
        ]

        for response in invalid:
            with self.subTest(response=response):
                self._open.return_value.__enter__.return_value = io.BytesIO(_sse(response))

                with self.assertRaises(RuntimeError):
                    self._driver.select("", "", 2)
