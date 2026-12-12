import io
import json
import unittest
import urllib.error
from http import HTTPStatus
from unittest.mock import Mock, patch

from tivu.llm import LlmDriver

_LOCAL = {
    "driver": "openai-compatible",
    "base_url": "http://localhost:1234/v1/", "model": "local-model",
}
_REMOTE = {
    **_LOCAL, "base_url": "https://example.com/v1",
    "api_key_env": "TEST_LLM_KEY", "model": "remote-model",
}
_SETTINGS = {"timeout_seconds": 30, "endpoints": [_LOCAL]}
_SECRET = "private-api-key"


def _response(value, finish="stop"):
    return io.BytesIO(json.dumps({
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(value)}}],
    }).encode())


def _error(status):
    return urllib.error.HTTPError(
        _LOCAL["base_url"], status, "failure", {}, io.BytesIO(json.dumps({
            "error": {"message": f"Rejected Bearer {_SECRET} and {_SECRET}"},
        }).encode()),
    )


class OpenAICompatibleTests(unittest.TestCase):
    def setUp(self):
        self._session = Mock()
        self._session.available.return_value = False
        self._driver = LlmDriver(_SETTINGS, self._session)
        request = patch("tivu.openai_compatible_driver.urllib.request.urlopen")
        self._request = request.start()
        self.addCleanup(request.stop)
        self._request.return_value = _response({"ids": [2, 1]})

    def test_local_selection(self):
        self.assertTrue(self._driver.available())
        self.assertEqual(self._driver.select("guide", "Films", 2), [2, 1])
        request = self._request.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "http://localhost:1234/v1/chat/completions")
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(payload["model"], _LOCAL["model"])
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertIn("Films", payload["messages"][1]["content"])
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        schema = payload["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertEqual(schema["schema"]["properties"]["ids"]["maxItems"], 2)
        self.assertNotIn("reasoning_effort", payload)
        self.assertFalse(payload["stream"])
        self._session.token.assert_not_called()

    def test_normalize(self):
        mapping = {"Movie": ["Film"], "Comedy": ["Commedia"]}
        self._request.return_value = _response(mapping)
        self.assertEqual(self._driver.normalize(list(mapping)), mapping)
        payload = json.loads(self._request.call_args.args[0].data)
        self.assertEqual(
            payload["response_format"]["json_schema"]["schema"]["required"], list(mapping),
        )

    def test_remote_credentials(self):
        endpoint = {**_REMOTE, "timeout_seconds": 120, "reasoning_effort": "low"}
        driver = LlmDriver({**_SETTINGS, "endpoints": [endpoint]}, self._session)

        with patch.dict("os.environ", {"TEST_LLM_KEY": _SECRET}):
            self.assertTrue(driver.available())
            self.assertEqual(driver.select("guide", "Films", 2), [2, 1])

        request = self._request.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {_SECRET}")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual(self._request.call_args.kwargs["timeout"], 120)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], _REMOTE["model"])
        self.assertEqual(payload["reasoning_effort"], "low")

    def test_missing_credentials(self):
        driver = LlmDriver({**_SETTINGS, "endpoints": [_REMOTE]}, self._session)

        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(driver.available())

            with self.assertRaisesRegex(RuntimeError, "No configured LLM"):
                driver.select("guide", "Films", 2)

        self._request.assert_not_called()

    def test_ordered_fallback(self):
        settings = {**_SETTINGS, "endpoints": [_LOCAL, _REMOTE]}
        driver = LlmDriver(settings, self._session)
        failures = [
            OSError("offline"), TimeoutError(),
            _error(HTTPStatus.TOO_MANY_REQUESTS), _error(HTTPStatus.SERVICE_UNAVAILABLE),
        ]

        for failure in failures:
            with self.subTest(failure=failure), patch.dict(
                "os.environ", {"TEST_LLM_KEY": _SECRET},
            ):
                self._request.reset_mock()
                self._request.side_effect = [failure, _response({"ids": [1]})]
                self.assertEqual(driver.select("guide", "Films", 2), [1])
                requests = [call.args[0] for call in self._request.call_args_list]
                self.assertEqual([json.loads(row.data)["model"] for row in requests], [
                    _LOCAL["model"], _REMOTE["model"],
                ])
                self.assertIsNone(requests[0].get_header("Authorization"))

    def test_first_success_stops(self):
        driver = LlmDriver({**_SETTINGS, "endpoints": [_LOCAL, _REMOTE]}, self._session)
        driver.select("guide", "Films", 2)
        self._request.assert_called_once()

    def test_skip_missing_key(self):
        driver = LlmDriver({**_SETTINGS, "endpoints": [_REMOTE, _LOCAL]}, self._session)

        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(driver.select("guide", "Films", 2), [2, 1])

        self._request.assert_called_once()
        self.assertEqual(
            json.loads(self._request.call_args.args[0].data)["model"], _LOCAL["model"],
        )

    def test_all_unavailable(self):
        self._request.side_effect = TimeoutError()

        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self._driver.select("guide", "Films", 2)

    def test_permanent_failure_stops(self):
        driver = LlmDriver({**_SETTINGS, "endpoints": [_REMOTE, _LOCAL]}, self._session)

        for status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.BAD_REQUEST):
            with self.subTest(status=status), patch.dict(
                "os.environ", {"TEST_LLM_KEY": _SECRET},
            ):
                self._request.reset_mock()
                self._request.side_effect = _error(status)

                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}") as caught:
                    driver.select("guide", "Films", 2)

                self.assertNotIn(_SECRET, str(caught.exception))
                self._request.assert_called_once()

    def test_string_error_detail(self):
        detail = (
            "request (79240 tokens) exceeds the available context size (8192 tokens); "
            f"Bearer {_SECRET} {_SECRET}"
        )
        self._request.side_effect = urllib.error.HTTPError(
            _LOCAL["base_url"], HTTPStatus.BAD_REQUEST, "failure", {},
            io.BytesIO(json.dumps({"error": detail}).encode()),
        )

        with patch.dict("os.environ", {"TEST_LLM_KEY": _SECRET}):
            driver = LlmDriver({**_SETTINGS, "endpoints": [_REMOTE]}, self._session)

            with self.assertRaisesRegex(RuntimeError, "context size \\(8192 tokens\\)") as caught:
                driver.select("guide", "Films", 2)

        self.assertNotIn(_SECRET, str(caught.exception))

    def test_invalid_output(self):
        invalid = [
            b"not-json", b"[]", b'{"choices":[]}', b'{"choices":[{}]}',
            b'{"choices":[{"finish_reason":"stop","message":{"content":"not-json"}}]}',
        ]

        for data in invalid:
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                self._request.return_value = io.BytesIO(data)
                self._driver.select("guide", "Films", 2)

        for value in ({}, {"ids": "invalid"}, None):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self._request.return_value = _response(value)
                self._driver.select("guide", "Films", 2)

    def test_incomplete_output(self):
        for finish in ("length", "content_filter", "tool_calls", None):
            with self.subTest(finish=finish), self.assertRaisesRegex(RuntimeError, "not complete"):
                self._request.return_value = _response({"ids": [1]}, finish)
                self._driver.select("guide", "Films", 2)

    def test_chatgpt_fallback(self):
        self._session.available.return_value = True
        self._session.token.return_value = _SECRET
        endpoint = {
            "driver": "openai",
            "model": "chatgpt-model", "reasoning_effort": "low",
        }
        driver = LlmDriver({**_SETTINGS, "endpoints": [_LOCAL, endpoint]}, self._session)
        response = {
            "type": "response.completed",
            "response": {"status": "completed", "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": '{"ids":[1]}'}],
            }]},
        }
        self._request.side_effect = [
            OSError("offline"), io.BytesIO(f"data: {json.dumps(response)}\n\n".encode()),
        ]
        self.assertEqual(driver.select("guide", "Films", 2), [1])
        request = self._request.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(json.loads(request.data)["model"], endpoint["model"])

    def test_empty_endpoints(self):
        driver = LlmDriver({**_SETTINGS, "endpoints": []}, self._session)
        self.assertFalse(driver.available())
        self._request.assert_not_called()
