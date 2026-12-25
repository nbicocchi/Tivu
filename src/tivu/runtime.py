"""Compose services, workers and the HTTP server."""

import logging
import shutil
import signal
import threading
from pathlib import Path

from .configuration import load_config
from .domain import FFMPEG_COMMAND, FFPROBE_COMMAND, EncoderVariant, server_url
from .encoding_driver import check_encoder
from .instance_lock import InstanceLock
from .recorder import Recorder
from .release import release_version
from .webserver import make_server

_LOG = logging.getLogger(__name__)
_RECORDINGS_LOCK = ".tivu"


def _serve(config):
    _LOG.info("Tivu %s starting", release_version())
    recorder = Recorder(config)
    server = make_server(config["server"], recorder)

    def _shutdown(_signum, _frame):
        recorder.stop()

    try:
        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
    except ValueError:
        pass
    recorder.start_workers()
    http = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    http.start()

    for host in config["server"]["hosts"]:
        _LOG.info("Dashboard: %s", server_url(host, server.server_port))

    try:
        recorder.wait()
    finally:
        _LOG.info("Tivu stopping")
        recorder.stop()
        server.shutdown()
        server.server_close()
        recorder.join()
        _LOG.info("Tivu stopped")


def main(cli_error):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config()
    except ValueError as error:
        cli_error(str(error))
        return
    if not shutil.which(FFMPEG_COMMAND):
        cli_error("ffmpeg was not found in PATH")
        return
    if not shutil.which(FFPROBE_COMMAND):
        cli_error("ffprobe was not found in PATH")
        return

    storage = config["storage"]
    recordings = Path(storage["recordings_directory"]) / _RECORDINGS_LOCK
    try:
        check_encoder(EncoderVariant(config["encoding"]["variant"]))
        # A second process must not share queues or reset the database.
        with InstanceLock(storage["database"]), InstanceLock(recordings, "recordings folder"):
            _serve(config)
    except (OSError, RuntimeError) as error:
        cli_error(str(error))
