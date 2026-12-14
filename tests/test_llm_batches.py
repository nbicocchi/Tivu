import io
import json
import unittest
from unittest.mock import Mock, patch

from tivu.llm import LlmDriver
from tivu.llm_errors import LlmUnavailable

_INPUT_BUDGET = 2000
_BYTES_PER_TOKEN = 3
_GUIDE_MARKER = "TV guide (JSON lines; first row defines columns):\n"
_HEADER = '["id","title","description"]'
_ROWS = [
    json.dumps([index, f"Film {index}", "Descrizione. " * 50], ensure_ascii=False)
    for index in range(1, 13)
]
_GUIDE = "\n".join([_HEADER, *_ROWS])
_ENDPOINT = {
    "driver": "openai-compatible",
    "model": "test", "base_url": "http://localhost:1234/v1",
    "max_input_tokens": _INPUT_BUDGET,
}


def _rows(messages):
    guide = messages[1]["content"].split(_GUIDE_MARKER, 1)[1]
    return [json.loads(row) for row in guide.splitlines()[1:]]


class BatchTests(unittest.TestCase):
    def setUp(self):
        self._settings = {"timeout_seconds": 30, "endpoints": [_ENDPOINT]}
        self._driver = LlmDriver(self._settings, Mock())
        generate = patch("tivu.openai_compatible_driver.OpenAICompatibleDriver.generate")
        self._generate = generate.start()
        self.addCleanup(generate.stop)
        self._seen = []

        def select(messages, output):
            rows = _rows(messages)
            self._seen.append(rows)
            return {"ids": [rows[0][0]]}

        self._generate.side_effect = select

    def test_split_and_rank(self):
        self.assertEqual(self._driver.select(_GUIDE, "Film", 2), [1])
        self.assertGreater(self._generate.call_count, 1)
        self.assertEqual(
            {row[0] for batch in self._seen for row in batch}, set(range(1, 13)),
        )
        self.assertLess(len(self._seen[-1]), len(_ROWS))

        for call in self._generate.call_args_list:
            messages, output = call.args
            payload = {"messages": messages, "output": output}
            self.assertLessEqual(
                len(json.dumps(payload, ensure_ascii=False).encode()),
                _INPUT_BUDGET * _BYTES_PER_TOKEN,
            )
            self.assertEqual(messages[0]["role"], "system")
            self.assertIn('"Film"', messages[1]["content"])

    def test_small_guide_one_call(self):
        self.assertEqual(self._driver.select("\n".join([_HEADER, _ROWS[0]]), "Film", 2), [1])
        self._generate.assert_called_once()

    def test_log_each_call(self):
        with self.assertLogs("tivu.llm", level="INFO") as logs:
            self._driver.select(_GUIDE, "private preferences", 2)

        started = [line for line in logs.output if "LLM call started:" in line]
        completed = [line for line in logs.output if "LLM call completed:" in line]
        self.assertEqual(len(started), self._generate.call_count)
        self.assertEqual(len(completed), self._generate.call_count)
        self.assertTrue(all("duration=" in line for line in completed))
        self.assertNotIn("LLM endpoint=", "\n".join(logs.output))
        self.assertNotIn("private preferences", "\n".join(logs.output))

    def test_log_failed_call(self):
        self._generate.side_effect = LlmUnavailable("offline")

        with (
            self.assertLogs("tivu.llm", level="INFO") as logs,
            self.assertRaises(RuntimeError),
        ):
            self._driver.select("\n".join([_HEADER, _ROWS[0]]), "Film", 2)

        self.assertTrue(any("LLM call failed:" in line for line in logs.output))
        self.assertFalse(any("LLM call completed:" in line for line in logs.output))

    def test_global_ranking(self):
        self._generate.side_effect = lambda messages, output: {
            "ids": [row[0] for row in reversed(_rows(messages))][:2],
        }
        identifiers = self._driver.select(_GUIDE, "Film", 2)
        final_rows = _rows(self._generate.call_args.args[0])
        self.assertEqual(identifiers, [row[0] for row in reversed(final_rows)][:2])
        self.assertGreater(self._generate.call_count, 1)
        self.assertTrue(all(identifier in range(1, 13) for identifier in identifiers))

    def test_responses_budget(self):
        endpoint = {**_ENDPOINT, "driver": "openai"}
        session = Mock()
        session.available.return_value = True
        session.token.return_value = "test-token"
        driver = LlmDriver({**self._settings, "endpoints": [endpoint]}, session)

        def respond(request, timeout):
            payload = json.loads(request.data)
            rows = _rows(payload["input"])
            text = json.dumps({"ids": [True, 999, rows[0][0], rows[0][0]]})
            event = {
                "type": "response.completed",
                "response": {"status": "completed", "output": [{
                    "type": "message", "content": [{"type": "output_text", "text": text}],
                }]},
            }
            return io.BytesIO(f"data: {json.dumps(event)}\n\n".encode())

        with patch("tivu.openai_driver.urllib.request.urlopen", side_effect=respond) as request:
            self.assertEqual(driver.select(_GUIDE, "Film", 2), [1])
            self.assertGreater(request.call_count, 1)

        self._generate.assert_not_called()

    def test_no_budget_one_call(self):
        endpoint = {key: value for key, value in _ENDPOINT.items() if key != "max_input_tokens"}
        driver = LlmDriver({**self._settings, "endpoints": [endpoint]}, Mock())
        self.assertEqual(driver.select(_GUIDE, "Film", 2), [1])
        self._generate.assert_called_once()

    def test_budget_is_per_endpoint(self):
        self._generate.side_effect = [LlmUnavailable("offline"), {"ids": [12]}]
        remote = {
            key: value for key, value in _ENDPOINT.items()
            if key != "max_input_tokens"
        }
        driver = LlmDriver({**self._settings, "endpoints": [_ENDPOINT, remote]}, Mock())
        self.assertEqual(driver.select(_GUIDE, "Film", 2), [12])
        self.assertLess(len(_rows(self._generate.call_args_list[0].args[0])), len(_ROWS))
        self.assertEqual(len(_rows(self._generate.call_args_list[1].args[0])), len(_ROWS))

    def test_mid_batch_restart(self):
        self._generate.side_effect = [{"ids": [1]}, LlmUnavailable("offline"), {"ids": [12]}]
        remote = {key: value for key, value in _ENDPOINT.items() if key != "max_input_tokens"}
        driver = LlmDriver({**self._settings, "endpoints": [_ENDPOINT, remote]}, Mock())
        self.assertEqual(driver.select(_GUIDE, "Film", 2), [12])
        self.assertEqual(self._generate.call_count, 3)
        self.assertEqual(len(_rows(self._generate.call_args.args[0])), len(_ROWS))

    def test_oversized_row(self):
        guide = "\n".join([_HEADER, json.dumps([1, "Huge", "x" * 10_000])])

        with self.assertRaisesRegex(RuntimeError, "max_input_tokens"):
            self._driver.select(guide, "Film", 2)

        self._generate.assert_not_called()

    def test_oversized_preferences(self):
        with self.assertRaisesRegex(RuntimeError, "max_input_tokens"):
            self._driver.select(_GUIDE, "x" * 10_000, 2)

        self._generate.assert_not_called()

    def test_invalid_batch_ids(self):
        cases = [
            ([12], [12]), ([True], []), (["1"], []),
            ([1, 1], [1]), ([1, 2, 3], [1, 2]),
            ([{}, [], None, True, "1", 999, 2, 2, 1, 3], [2, 1]),
        ]

        for identifiers, expected in cases:
            with self.subTest(identifiers=identifiers):
                self._generate.side_effect = None
                self._generate.return_value = {"ids": identifiers}
                self.assertEqual(self._driver.select(_GUIDE, "Film", 2), expected)

    def test_invalid_rank_keeps_ids(self):
        def select(messages, output):
            rows = _rows(messages)

            if rows[-1][0] - rows[0][0] != len(rows) - 1:
                return {"ids": [999]}

            return {"ids": [rows[0][0]]}

        self._generate.side_effect = select
        identifiers = self._driver.select(_GUIDE, "Film", 2)
        candidates = _rows(self._generate.call_args.args[0])
        self.assertEqual(identifiers, [row[0] for row in candidates][:2])
        self.assertTrue(identifiers)

    def test_empty_ranking(self):
        def select(messages, output):
            rows = _rows(messages)

            if rows[-1][0] - rows[0][0] != len(rows) - 1:
                return {"ids": []}

            return {"ids": [rows[0][0]]}

        self._generate.side_effect = select
        self.assertEqual(self._driver.select(_GUIDE, "Film", 2), [])

    def test_no_matches(self):
        self._generate.side_effect = None
        self._generate.return_value = {"ids": []}
        self.assertEqual(self._driver.select(_GUIDE, "Film", 2), [])
        self.assertGreater(self._generate.call_count, 1)

    def test_no_progress_keeps_ids(self):
        self._generate.side_effect = lambda messages, output: {
            "ids": [row[0] for row in _rows(messages)],
        }

        self.assertEqual(self._driver.select(_GUIDE, "Film", len(_ROWS)), list(range(1, 13)))

        self.assertLessEqual(self._generate.call_count, len(_ROWS))
