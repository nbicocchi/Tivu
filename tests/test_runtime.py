import signal
import sys
import unittest
from unittest.mock import patch

from tivu import cli, runtime
from tivu.release import release_version

_SERVER = {"hosts": ["::1"], "port": 8000}


class RuntimeTests(unittest.TestCase):
    def test_capture_requires_ffprobe(self):
        with (
            patch.object(sys, "argv", ["tivu", "--config", "/unused.toml"]),
            patch.object(runtime.logging, "basicConfig"),
            patch.object(runtime, "load_config", return_value={"encoding": {"enabled": False}}),
            patch.object(runtime.shutil, "which", side_effect=["/usr/bin/ffmpeg", None]),
            patch.object(sys, "stderr") as stderr,
            self.assertRaises(SystemExit),
        ):
            cli.main()

        self.assertIn("ffprobe was not found", "".join(call.args[0] for call in stderr.write.call_args_list))

    def test_launch_service(self):
        config = {
            "server": _SERVER,
            "storage": {"database": "/unused", "recordings_directory": "/unused"},
        }
        with (
            patch.object(sys, "argv", ["tivu", "--config", "/unused.toml"]),
            patch.object(runtime.logging, "basicConfig"),
            patch.object(runtime, "load_config", return_value=config),
            patch.object(runtime.shutil, "which", return_value="/usr/bin/ffmpeg"),
            patch.object(runtime, "InstanceLock"),
            patch.object(runtime, "_serve") as serve,
        ):
            cli.main()

        serve.assert_called_once_with(config)

    def test_shutdown(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signum=signum):
                self._check_shutdown(signum)

    def _check_shutdown(self, signum):
        with (
            patch.object(runtime, "Recorder") as recorder,
            patch.object(runtime, "make_server") as server,
            patch.object(runtime.signal, "signal") as register,
            patch.object(runtime.threading, "Thread") as thread,
            self.assertLogs("tivu.runtime", level="INFO") as logs,
        ):
            service = recorder.return_value

            # Deliver the signal while the service waits for shutdown.
            def terminate():
                handlers = dict(call.args for call in register.call_args_list)
                handlers[signum](signum, None)
                service.stop.assert_called_once_with()

            service.wait.side_effect = terminate
            runtime._serve({"server": _SERVER})

        startup = "\n".join(logs.output)
        self.assertIn(f"Tivu {release_version()} starting", startup)
        self.assertIn(f"Dashboard: http://[::1]:{_SERVER['port']}", startup)
        service.wait.assert_called_once_with()
        server.return_value.shutdown.assert_called_once_with()
        server.return_value.server_close.assert_called_once_with()
        self.assertEqual(thread.return_value.join.call_count, 4)
