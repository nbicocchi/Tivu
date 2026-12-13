"""Compose application services and manage the daemon process."""

import argparse
import logging
import shutil
import signal
import threading
from pathlib import Path

from .chatgpt import ChatGPTSession
from .configuration import load_config
from .domain import FFMPEG_COMMAND, FFPROBE_COMMAND, RefreshMode
from .instance_lock import InstanceLock
from .recorder import Recorder
from .webserver import make_server

_LOG = logging.getLogger(__name__)


def _serve(config, desktop=None, refresh=RefreshMode.DELAYED):
    _LOG.info("Tivu starting")
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    # Signal handlers request shutdown; the main thread drains the workers.
    def _shutdown(signum, frame):
        recorder.stop()

        if desktop is not None:
            desktop.close()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    scheduler = threading.Thread(target=recorder.scheduler_loop, name="scheduler")
    threads = [
        scheduler,
        threading.Thread(target=recorder.refresh_loop, args=(refresh,), name="sources", daemon=True),
        threading.Thread(target=server.serve_forever, name="http", daemon=True),
    ]

    for thread in threads:
        thread.start()

    _LOG.info("Dashboard: http://%s:%s", config["server"]["host"], config["server"]["port"])

    try:
        if desktop is None:
            recorder.wait()
        else:
            desktop.run(recorder.stop)
    finally:
        _LOG.info("Tivu stopping")
        recorder.stop()
        server.shutdown()
        server.server_close()
        scheduler.join()
        _LOG.info("Tivu stopped")


def main():
    parser = argparse.ArgumentParser(description="TV recording daemon and local dashboard")
    parser.add_argument("--config", type=Path, help="use a custom configuration file")
    parser.add_argument(
        "--refresh", action="store_true", help="download playlist and guide at startup",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true", help="run without the desktop tray")
    mode.add_argument(
        "--chatgpt-login", action="store_true", help="sign in with ChatGPT through the browser",
    )
    mode.add_argument("--chatgpt-logout", action="store_true", help="sign out of the active ChatGPT account")
    mode.add_argument("--chatgpt-status", action="store_true", help="list saved ChatGPT accounts")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)

    if args.chatgpt_login or args.chatgpt_logout or args.chatgpt_status:
        try:
            session = ChatGPTSession()

            if args.chatgpt_login:
                label = session.login()
                print(f"You're using your ChatGPT plan: {label}")
                print("AI enabled: guide updates may send programme metadata to OpenAI.")
                print("Manage usage: https://chatgpt.com/settings/usage")
            elif args.chatgpt_logout:
                session.logout()
                print("Signed out of ChatGPT.")
            else:
                print(session.status())
        except (RuntimeError, ValueError, OSError) as error:
            parser.error(str(error))

        return

    if not shutil.which(FFMPEG_COMMAND):
        parser.error("ffmpeg was not found in PATH")

    if not shutil.which(FFPROBE_COMMAND):
        parser.error("ffprobe was not found in PATH")

    try:
        with InstanceLock(config["storage"]["database"]):
            desktop = None

            if not args.daemon:
                from .desktop import TrayDriver, has_display

                # Headless sessions run without importing Qt.
                if has_display():
                    desktop = TrayDriver(config["server"])

            refresh = RefreshMode.IMMEDIATE if args.refresh else RefreshMode.DELAYED
            _serve(config, desktop, refresh)
    except RuntimeError as error:
        parser.error(str(error))
