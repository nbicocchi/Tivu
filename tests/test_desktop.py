import os
import signal
import sys
import unittest
from unittest.mock import Mock, patch

from tivu import desktop
from tivu import runtime as recorder

_SERVER = {"hosts": ["127.0.0.1"], "port": 8000}


class TrayTests(unittest.TestCase):
    def setUp(self):
        self._widgets = Mock()
        self._gui = Mock()
        self._core = Mock()
        modules = {
            "PySide6.QtWidgets": self._widgets,
            "PySide6.QtGui": self._gui,
            "PySide6.QtCore": self._core,
        }
        imports = patch.object(desktop, "import_module", side_effect=modules.__getitem__)
        imports.start()
        self.addCleanup(imports.stop)
        env = patch.dict(os.environ, {"DISPLAY": ":0"})
        env.start()
        self.addCleanup(env.stop)

    def test_dashboard_and_exit(self):
        tray = desktop.TrayDriver(_SERVER)
        menu = self._widgets.QMenu.return_value
        self.assertEqual(
            [call.args[0] for call in menu.addAction.call_args_list],
            ["Show dashboard", "Exit"],
        )
        callbacks = menu.addAction.return_value.triggered.connect.call_args_list
        callbacks[0].args[0]()
        self._core.QUrl.assert_called_once_with("http://127.0.0.1:8000")
        self._gui.QDesktopServices.openUrl.assert_called_once_with(self._core.QUrl.return_value)
        callbacks[1].args[0]()
        self._widgets.QApplication.return_value.quit.assert_called_once()

        stop = Mock()
        tray.run(stop)
        stop.assert_called_once()
        self._widgets.QSystemTrayIcon.return_value.show.assert_called_once()
        self._widgets.QSystemTrayIcon.return_value.hide.assert_called_once()
        self._core.QTimer.return_value.stop.assert_called_once()

    def test_ipv6_dashboard(self):
        desktop.TrayDriver({"hosts": ["::1"], "port": 8000})
        self._core.QUrl.assert_called_once_with("http://[::1]:8000")

    def test_kde_icon(self):
        desktop.TrayDriver(_SERVER)
        calls = self._gui.QIcon.fromTheme.call_args_list
        self.assertEqual([call.args[0] for call in calls], [
            "video-display", "video-television",
        ])
        self._widgets.QSystemTrayIcon.assert_called_once_with(
            self._gui.QIcon.fromTheme.return_value,
        )

    def test_loop_failure_stops(self):
        tray = desktop.TrayDriver(_SERVER)
        self._widgets.QApplication.return_value.exec.side_effect = RuntimeError("Qt failed")
        stop = Mock()

        with self.assertRaisesRegex(RuntimeError, "Qt failed"):
            tray.run(stop)

        stop.assert_called_once()
        self._widgets.QSystemTrayIcon.return_value.hide.assert_called_once()

    def test_no_graphical_session(self):
        with (
            patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}),
            self.assertRaisesRegex(RuntimeError, "graphical session"),
        ):
            desktop.TrayDriver(_SERVER)

        desktop.import_module.assert_not_called()

    def test_missing_dependency(self):
        with (
            patch.object(desktop, "import_module", side_effect=ImportError),
            self.assertRaisesRegex(RuntimeError, "requires PySide6"),
        ):
            desktop.TrayDriver(_SERVER)

    def test_missing_tray(self):
        self._widgets.QSystemTrayIcon.isSystemTrayAvailable.return_value = False

        with self.assertRaisesRegex(RuntimeError, "System tray unavailable"):
            desktop.TrayDriver(_SERVER)


class LauncherTests(unittest.TestCase):
    def test_capture_requires_ffprobe(self):
        with (
            patch.object(sys, "argv", ["recorder.py", "--daemon"]),
            patch.object(recorder.logging, "basicConfig"),
            patch.object(recorder, "load_config", return_value={"encoding": {"enabled": False}}),
            patch.object(recorder.shutil, "which", side_effect=["/usr/bin/ffmpeg", None]),
            patch.object(sys, "stderr"),
            self.assertRaises(SystemExit) as error,
        ):
            recorder.main()

        self.assertNotEqual(error.exception.code, 0)

    def test_launch_modes(self):
        config = {
            "server": _SERVER,
            "storage": {"database": "/unused", "recordings_directory": "/unused"},
        }
        cases = (
            ([], {}, None),
            ([], {"DISPLAY": ":0"}, "tray"),
            (["--daemon"], {"DISPLAY": ":0"}, None),
        )
        for args, env, expected_tray in cases:
            with (
                self.subTest(args=args, env=env),
                patch.object(sys, "argv", ["tivu", *args]),
                patch.dict(os.environ, env, clear=True),
                patch.dict(sys.modules, {"PySide6": None}),
                patch.object(recorder.logging, "basicConfig"),
                patch.object(recorder, "load_config", return_value=config),
                patch.object(recorder.shutil, "which", return_value="/usr/bin/ffmpeg"),
                patch.object(recorder, "InstanceLock"),
                patch.object(desktop, "TrayDriver", return_value="tray") as tray,
                patch.object(recorder, "_serve") as serve,
            ):
                recorder.main()
                serve.assert_called_once_with(config, expected_tray)
                if expected_tray:
                    tray.assert_called_once_with(_SERVER)
                else:
                    tray.assert_not_called()

    def test_shutdown_modes(self):
        for mode in ("headless", "tray", "signal", "failure"):
            with self.subTest(mode=mode):
                self._check_shutdown(mode)

    def _check_shutdown(self, mode):
        tray = None if mode == "headless" else Mock()

        with (
            patch.object(recorder, "Recorder") as service,
            patch.object(recorder, "make_server") as server,
            patch.object(recorder.signal, "signal") as handler,
            patch.object(recorder.threading, "Thread") as thread,
        ):
            if mode == "signal":
                def terminate(stop):
                    handler.call_args_list[0].args[1](signal.SIGTERM, None)

                tray.run.side_effect = terminate

            if mode == "failure":
                tray.run.side_effect = RuntimeError("Tray failed")

                with self.assertRaisesRegex(RuntimeError, "Tray failed"):
                    recorder._serve({"server": _SERVER}, tray)
            elif mode == "headless":
                with self.assertLogs("tivu.runtime", level="INFO") as logs:
                    recorder._serve({"server": {**_SERVER, "hosts": ["::1"]}})
                self.assertIn(f"Dashboard: http://[::1]:{_SERVER['port']}", "\n".join(logs.output))
            else:
                recorder._serve({"server": _SERVER}, tray)

            service.return_value.stop.assert_called()
            server.return_value.shutdown.assert_called_once()
            server.return_value.server_close.assert_called_once()
            self.assertEqual(thread.return_value.join.call_count, 4)

            if mode == "headless":
                service.return_value.wait.assert_called_once()
                return

            service.return_value.wait.assert_not_called()
            tray.run.assert_called_once_with(service.return_value.stop)

            if mode == "signal":
                tray.close.assert_called_once()
