"""Compose application services and manage the daemon process."""

import argparse
import logging
import shutil
import signal
import threading
from pathlib import Path

from .chatgpt import ChatGPTSession
from .configuration import load_config
from .domain import FFMPEG_COMMAND, FFPROBE_COMMAND, server_url
from .instance_lock import InstanceLock
from .recorder import Recorder
from .webserver import make_server

_LOG = logging.getLogger(__name__)
_RECORDINGS_LOCK = ".tivu"


def _serve(config, desktop=None):
    _LOG.info("Tivu starting")
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    # Signal handlers request shutdown; the main thread drains the workers.
    def _shutdown(_signum, _frame):
        recorder.stop()

        if desktop is not None:
            desktop.close()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    workers = [threading.Thread(target=target, name=name) for name, target in (
        ("scheduler", recorder.scheduler_loop), ("verify", recorder.verify_loop),
        ("encode", recorder.encode_loop), ("periodic", recorder.refresh_loop),
    )]
    http = threading.Thread(target=server.serve_forever, name="http", daemon=True)

    for thread in [*workers, http]:
        thread.start()

    for host in config["server"]["hosts"]:
        _LOG.info("Dashboard: %s", server_url(host, config["server"]["port"]))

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
        for worker in workers:
            worker.join()
        _LOG.info("Tivu stopped")


def main():
    parser = argparse.ArgumentParser(description="TV recording daemon and local dashboard")
    parser.add_argument("--config", type=Path, help="use a custom configuration file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true", help="run without the desktop tray")
    mode.add_argument(
        "--chatgpt-login", action="store_true", help="sign in with ChatGPT through the browser",
    )
    mode.add_argument("--chatgpt-logout", action="store_true", help="sign out of the active ChatGPT account")
    mode.add_argument("--chatgpt-status", action="store_true", help="list saved ChatGPT accounts")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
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

    storage = config["storage"]
    recordings = Path(storage["recordings_directory"]) / _RECORDINGS_LOCK
    try:
        # A second database must not reset queues used by a running daemon.
        with InstanceLock(storage["database"]), InstanceLock(recordings, "recordings folder"):
            desktop = None

            if not args.daemon:
                from .desktop import TrayDriver, has_display

                # Headless sessions run without importing Qt.
                if has_display():
                    desktop = TrayDriver(config["server"])

            _serve(config, desktop)
    except (OSError, RuntimeError) as error:
        parser.error(str(error))
