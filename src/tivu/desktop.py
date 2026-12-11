"""Optional desktop tray driver; headless launches never import Qt."""

import os
from importlib import import_module

_SIGNAL_POLL_MS = 250


def has_display():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class TrayDriver:
    def __init__(self, server):
        if not has_display():
            raise RuntimeError("Tray requires a graphical session; use --daemon for headless mode")

        try:
            widgets = import_module("PySide6.QtWidgets")
            gui = import_module("PySide6.QtGui")
            core = import_module("PySide6.QtCore")
        except ImportError as error:
            raise RuntimeError("Tray requires PySide6; install with pipx install '.[desktop]'") from error

        self._app = widgets.QApplication([])
        self._app.setQuitOnLastWindowClosed(False)

        if not widgets.QSystemTrayIcon.isSystemTrayAvailable():
            raise RuntimeError("System tray unavailable; GNOME needs an AppIndicator extension")

        host = server["host"]
        host = f"[{host}]" if ":" in host else host
        url = core.QUrl(f"http://{host}:{server['port']}")
        self._menu = widgets.QMenu()
        show = self._menu.addAction("Show dashboard")
        show.triggered.connect(lambda: gui.QDesktopServices.openUrl(url))
        self._menu.addSeparator()
        exit_action = self._menu.addAction("Exit")
        exit_action.triggered.connect(self.close)

        # Prefer KDE's television icon while respecting the active desktop theme.
        fallback = self._app.style().standardIcon(widgets.QStyle.StandardPixmap.SP_ComputerIcon)
        fallback = gui.QIcon.fromTheme("video-display", fallback)
        icon = gui.QIcon.fromTheme("video-television", fallback)
        self._tray = widgets.QSystemTrayIcon(icon)
        self._tray.setToolTip("Tivu")
        self._tray.setContextMenu(self._menu)

        # Let Python handle SIGTERM/SIGINT while Qt owns the main loop.
        self._timer = core.QTimer()
        self._timer.setInterval(_SIGNAL_POLL_MS)
        self._timer.timeout.connect(lambda: None)

    def run(self, stop):
        self._tray.show()
        self._timer.start()

        try:
            self._app.exec()
        finally:
            self._timer.stop()
            self._tray.hide()
            stop()

    def close(self):
        self._app.quit()
