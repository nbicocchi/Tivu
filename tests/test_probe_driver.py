import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tivu.probe_driver import MediaProbe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self._process = Mock()
        self._process.poll.return_value = None
        self._info = {"streams": [], "format": {"duration": "60"}}
        launch = patch("tivu.probe_driver.subprocess.Popen", side_effect=self._launch)
        launch.start()
        self.addCleanup(launch.stop)
        self._probe = MediaProbe(Path("video.ts"))
        self.addCleanup(self._probe.stop)

    def _launch(self, command, **options):
        options["stdout"].write(json.dumps(self._info).encode())
        options["stderr"].write(b"Invalid data")
        return self._process

    def test_running_returns_none(self):
        self.assertIsNone(self._probe.poll())
        self._process.wait.assert_not_called()

    def test_read_metadata(self):
        self._process.poll.return_value = 0
        self.assertEqual(self._probe.poll(), self._info)
        self.assertTrue(self._probe._output.closed)

    def test_error_details(self):
        self._process.poll.return_value = 1

        with self.assertRaisesRegex(RuntimeError, "Invalid data"):
            self._probe.poll()

        self.assertTrue(self._probe._error.closed)

    def test_timeout_stops_process(self):
        with (
            patch("tivu.probe_driver.time.monotonic", return_value=self._probe._deadline),
            self.assertRaisesRegex(RuntimeError, "timed out"),
        ):
            self._probe.poll()

        self._process.kill.assert_called_once()
        self._process.wait.assert_called_once()

    def test_stop_is_idempotent(self):
        self._probe.stop()
        self._probe.stop()
        self._process.kill.assert_called_once()
        self._process.wait.assert_called_once()

