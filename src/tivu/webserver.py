"""HTTP transport; application operations go through Recorder."""

import json
import logging
import mimetypes
import re
import shutil
import socket
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .domain import LOOPBACK_HOSTS

_LOG = logging.getLogger("tv-recorder")
_WEB_ROOT = Path(__file__).resolve().parent / "web"
_JSON_TYPE = "application/json"
_ORIGIN_SCHEME = "http"
_BINARY_TYPE = "application/octet-stream"
_MAX_REQUEST_BYTES = 65_536
_STATIC_FILES = {
    "/": "index.html", "/app.js": "app.js", "/style.css": "style.css",
    "/api.js": "api.js", "/service.js": "service.js", "/theme.js": "theme.js",
    "/view.js": "view.js",
    "/icon.svg": "icon.svg",
}
_STATE_PATH = "/api/state"
_REFRESH_PATH = "/api/refresh"
_RESET_PATH = "/api/reset"
_HEALTH_PATH = "/health"
_RECORDINGS_PATH = "/api/recordings"
_CLEAR_RECORDINGS_PATH = "/api/recordings/clear"
_AI_QUERY_PATH = "/api/ai/query"
_AI_RUN_PATH = "/api/ai/run"
_AI_DISCOVER_PATH = "/api/ai/discover"
_PLAY_PATH = "/api/play"
_LIVE_PATH = "/api/live"
_CHANNEL_STATE_PATH = "/api/channels/state"
_DELETE_FILE_PATH = "/api/files/delete"
_DOWNLOAD_ROUTE = re.compile(r"/recordings/(\d+)/download")
_CANCEL_ROUTE = re.compile(r"/api/recordings/(\d+)/cancel")
_DELETE_SERIES_ROUTE = re.compile(r"/api/series/(\d+)/delete")


class _IPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def handler_for(recorder):
    class _Handler(BaseHTTPRequestHandler):
        # Keep access logs and missing routes quiet; retain warnings for other errors.
        def log_message(self, message, *args):
            _LOG.debug(message, *args)

        def log_error(self, message, *args):
            status = args[0] if args else None

            # Access logging already records missing routes at DEBUG.
            if status == HTTPStatus.NOT_FOUND:
                return

            _LOG.log(
                logging.WARNING, "%s %s: " + message,
                getattr(self, "command", None), getattr(self, "path", None), *args,
            )

        def _json(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", _JSON_TYPE)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _file(self, path, headers):
            if not path.is_file():
                return self.send_error(HTTPStatus.NOT_FOUND)

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or _BINARY_TYPE)
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")

            for name, value in headers.items():
                self.send_header(name, value)

            self.end_headers()

            try:
                with path.open("rb") as source:
                    shutil.copyfileobj(source, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _local_host(self):
            # Reject rebound domains even when their address resolves to loopback.
            try:
                host = urlparse("//" + self.headers.get("Host", "")).hostname
            except ValueError:
                return False

            return host in LOOPBACK_HOSTS

        def _same_origin(self):
            origin = self.headers.get("Origin")

            if not origin:
                return True

            try:
                address = urlparse(origin)
            except ValueError:
                return False

            return (
                address.scheme == _ORIGIN_SCHEME
                and address.netloc == self.headers.get("Host")
            )

        def do_GET(self):
            if not self._local_host():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Use a localhost address"})

            path = urlparse(self.path).path

            # Keep liveness independent of storage and background services.
            if path == _HEALTH_PATH:
                return self._json(HTTPStatus.OK, {"ok": True})

            if path == _STATE_PATH:
                return self._json(HTTPStatus.OK, recorder.state())

            if path in _STATIC_FILES:
                return self._file(_WEB_ROOT / _STATIC_FILES[path], {})

            match = _DOWNLOAD_ROUTE.fullmatch(path)

            if not match:
                return self.send_error(HTTPStatus.NOT_FOUND)

            try:
                file = recorder.recording_file(int(match[1]))
            except FileNotFoundError:
                return self.send_error(HTTPStatus.NOT_FOUND)
            except PermissionError:
                return self.send_error(HTTPStatus.FORBIDDEN)

            return self._file(file, {"Content-Disposition": "attachment"})

        def _payload(self):
            length = int(self.headers.get("Content-Length", "0"))

            if not 0 < length <= _MAX_REQUEST_BYTES:
                raise ValueError("Invalid request size")

            payload = json.loads(self.rfile.read(length))

            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")

            return payload

        def do_POST(self):
            if not self._local_host():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Use a localhost address"})

            # JSON and same-origin checks prevent browser CSRF.
            if not self._same_origin():
                return self._json(
                    HTTPStatus.FORBIDDEN, {"error": "Cross-origin requests are not allowed"},
                )

            if self.headers.get_content_type() != _JSON_TYPE:
                return self._json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Use application/json"},
                )

            try:
                payload = self._payload()
                path = urlparse(self.path).path

                if path == _REFRESH_PATH:
                    recorder.refresh_sources()
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _RESET_PATH:
                    recorder.reset_guide()
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _AI_QUERY_PATH:
                    recorder.save_ai_query(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _AI_RUN_PATH:
                    recorder.run_ai()
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _AI_DISCOVER_PATH:
                    programmes = recorder.discover_ai(payload)
                    return self._json(HTTPStatus.OK, {"programmes": programmes})

                if path == _PLAY_PATH:
                    recorder.play(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _LIVE_PATH:
                    recorder.play_live(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _CHANNEL_STATE_PATH:
                    recorder.set_channel_state(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _DELETE_FILE_PATH:
                    recorder.delete_file(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                if path == _RECORDINGS_PATH:
                    recording_id = recorder.schedule(payload)
                    return self._json(HTTPStatus.CREATED, {"id": recording_id})

                if path == _CLEAR_RECORDINGS_PATH:
                    recorder.clear_recordings(payload)
                    return self._json(HTTPStatus.OK, {"ok": True})

                match = _DELETE_SERIES_ROUTE.fullmatch(path)

                if match:
                    recorder.delete_series(int(match[1]))
                    return self._json(HTTPStatus.OK, {"ok": True})

                match = _CANCEL_ROUTE.fullmatch(path)

                if not match:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

                recorder.cancel(int(match[1]))
                return self._json(HTTPStatus.OK, {"ok": True})
            except (ValueError, TypeError) as error:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except PermissionError as error:
                return self._json(HTTPStatus.FORBIDDEN, {"error": str(error)})
            except OSError as error:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except RuntimeError as error:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)})

    return _Handler


def make_server(settings, recorder):
    # Match the socket family to the validated loopback configuration.
    server = _IPv6Server if settings["host"] == "::1" else ThreadingHTTPServer
    return server(
        (settings["host"], settings["port"]), handler_for(recorder),
    )
