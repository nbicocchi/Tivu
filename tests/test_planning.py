import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from tivu.domain import SECONDS_PER_MINUTE
from tivu.planning import schedule_ai
from tivu.storage import Store

_NOW = 1000
_START = _NOW + SECONDS_PER_MINUTE
_END = _START + SECONDS_PER_MINUTE
_PROGRAMME = {
    "title": "Film", "channel": "Cinema", "url": "https://example.com/live",
    "start": _START, "end": _END,
}
_PADDING = {"start": 10, "end": 20}


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self._queue = Mock()
        self._queue.excluded.return_value = False
        self._queue.channel_enabled.return_value = True
        self._queue.covered.return_value = False

    def test_padding(self):
        schedule_ai(self._queue, [_PROGRAMME], _PADDING, _NOW)
        self._queue.save.assert_called_once_with(
            _PROGRAMME, _START - _PADDING["start"], _END + _PADDING["end"], _NOW,
        )

    def test_elapsed_preroll(self):
        padding = {**_PADDING, "start": _START - _NOW}
        schedule_ai(self._queue, [_PROGRAMME], padding, _NOW)
        self.assertEqual(self._queue.save.call_args.args[1], _START)

    def test_ineligible_windows(self):
        for start, end in ((_NOW, _END), (_START, None), (_START, _START)):
            with self.subTest(start=start, end=end):
                schedule_ai(
                    self._queue, [{**_PROGRAMME, "start": start, "end": end}], _PADDING, _NOW,
                )

        self.assertEqual(self._queue.mock_calls, [])

    def test_skip_existing(self):
        for operation, result in (
            ("excluded", True), ("channel_enabled", False), ("covered", True),
        ):
            with self.subTest(operation=operation):
                self._queue.reset_mock()
                method = getattr(self._queue, operation)
                previous = method.return_value
                method.return_value = result
                schedule_ai(self._queue, [_PROGRAMME], _PADDING, _NOW)
                self._queue.save.assert_not_called()
                method.return_value = previous

    def test_batch_is_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(str(Path(directory) / "recorder.sqlite"))

            with self.assertRaises(KeyError):
                store.schedule_ai([_PROGRAMME, {"start": _START, "end": _END}], _PADDING, _NOW)

            self.assertEqual(store.recordings(), [])
