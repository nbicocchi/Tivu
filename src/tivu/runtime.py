"""Compose application services and manage the daemon process."""

import logging
import shutil
import signal
import threading
from importlib.metadata import version
from pathlib import Path

from .chatgpt import ChatGPTSession
from .configuration import CONFIG_PATH_KEY, load_config
from .credentials import credentials_path
from .domain import FFMPEG_COMMAND, FFPROBE_COMMAND, server_url
from .instance_lock import InstanceLock
from .recorder import Recorder
from .webserver import make_server

_LOG = logging.getLogger(__name__)
_RECORDINGS_LOCK = ".tivu"


def _serve(config):
    _LOG.info("Tivu %s starting", version("tivu"))
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    # Signal handlers request shutdown; the main thread drains the workers.
    def _shutdown(_signum, _frame):
        recorder.stop()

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
        recorder.wait()
    finally:
        _LOG.info("Tivu stopping")
        recorder.stop()
        server.shutdown()
        server.server_close()
        for worker in workers:
            worker.join()
        _LOG.info("Tivu stopped")


def main(args, cli_error):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)

    if args.chatgpt_login or args.chatgpt_logout or args.chatgpt_status:
        try:
            session = ChatGPTSession(
                path=credentials_path(config.get(CONFIG_PATH_KEY)),
            )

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
            cli_error(str(error))

        return

    if not shutil.which(FFMPEG_COMMAND):
        cli_error("ffmpeg was not found in PATH")

    if not shutil.which(FFPROBE_COMMAND):
        cli_error("ffprobe was not found in PATH")

    storage = config["storage"]
    recordings = Path(storage["recordings_directory"]) / _RECORDINGS_LOCK
    try:
        # A second database must not reset queues used by a running daemon.
        with InstanceLock(storage["database"]), InstanceLock(recordings, "recordings folder"):
            _serve(config)
    except (OSError, RuntimeError) as error:
        cli_error(str(error))
