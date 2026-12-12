import json
import logging
import socket
import threading
import unittest
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from unittest.mock import Mock

from tivu.webserver import handler_for, make_server

_HOST = "127.0.0.1"
_REQUEST_TIMEOUT = 5
_JSON_TYPE = "application/json"


class HealthTests(unittest.TestCase):
    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_server(self):
        with make_server({"host": "::1", "port": 0}, Mock()) as server:
            self.assertEqual(server.address_family, socket.AF_INET6)
            self.assertEqual(server.server_address[0], "::1")

    def setUp(self):
        self._recorder = Mock()
        self._server = ThreadingHTTPServer((_HOST, 0), handler_for(self._recorder))
        self._thread = threading.Thread(target=self._server.serve_forever)
        self._thread.start()
        self.addCleanup(self._close)
        self._base = f"http://{_HOST}:{self._server.server_port}"

    def _close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def test_health(self):
        # Liveness must not scan recordings or invoke application services.
        for path in ("/health", "/health?probe=liveness"):
            with self.subTest(path=path), urllib.request.urlopen(
                self._base + path, timeout=_REQUEST_TIMEOUT,
            ) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(response.headers.get_content_type(), _JSON_TYPE)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                body = response.read()
                self.assertEqual(int(response.headers["Content-Length"]), len(body))
                self.assertEqual(json.loads(body), {"ok": True})

        self.assertEqual(self._recorder.mock_calls, [])

    def test_view_resource(self):
        with urllib.request.urlopen(
            self._base + "/view.js", timeout=_REQUEST_TIMEOUT,
        ) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertIn(b"export function createView", response.read())

        self.assertEqual(self._recorder.mock_calls, [])

    def test_access_log_is_debug(self):
        with (
            self.assertLogs("tv-recorder", level="DEBUG") as logs,
            urllib.request.urlopen(self._base + "/health", timeout=_REQUEST_TIMEOUT) as response,
        ):
            response.read()

        self.assertEqual([record.levelno for record in logs.records], [logging.DEBUG])

    def test_missing_route_is_debug(self):
        with self.assertLogs("tv-recorder", level="DEBUG") as logs:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(self._base + "/missing", timeout=_REQUEST_TIMEOUT)

            error.exception.close()

        self.assertEqual([record.levelno for record in logs.records], [logging.DEBUG])
        self.assertIn('"GET /missing HTTP/1.1" 404 -', logs.output[0])

    def test_http_error_is_warning(self):
        request = urllib.request.Request(self._base + "/health", method="DELETE")

        with self.assertLogs("tv-recorder", level="WARNING") as logs:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

            error.exception.close()

        self.assertEqual([record.levelno for record in logs.records], [logging.WARNING])

    def test_unknown_stays_not_found(self):
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(self._base + "/health/unknown", timeout=_REQUEST_TIMEOUT)

        with error.exception as response:
            self.assertEqual(response.code, HTTPStatus.NOT_FOUND)

    def test_ai_discovery(self):
        programmes = [{"id": 7, "title": "Film"}]
        self._recorder.discover_ai.return_value = programmes
        payload = {"query": "Classic films"}
        request = urllib.request.Request(
            self._base + "/api/ai/discover",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": _JSON_TYPE}, method="POST",
        )

        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(json.load(response), {"programmes": programmes})

        self._recorder.discover_ai.assert_called_once_with(payload)
        self._recorder.save_ai_query.assert_not_called()
        self._recorder.run_ai.assert_not_called()

    def test_refresh_sources(self):
        request = urllib.request.Request(
            self._base + "/api/refresh", data=b"{}",
            headers={"Content-Type": _JSON_TYPE}, method="POST",
        )

        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(json.load(response), {"ok": True})

        self._recorder.refresh_sources.assert_called_once_with()

    def test_reset_guide(self):
        request = urllib.request.Request(
            self._base + "/api/reset", data=b"{}",
            headers={"Content-Type": _JSON_TYPE}, method="POST",
        )

        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(json.load(response), {"ok": True})

        self._recorder.reset_guide.assert_called_once_with()

    def test_refresh_query_string(self):
        request = urllib.request.Request(
            self._base + "/api/refresh?source=dashboard", data=b"{}",
            headers={"Content-Type": _JSON_TYPE}, method="POST",
        )

        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)

        self._recorder.refresh_sources.assert_called_once_with()

    def test_invalid_origin(self):
        request = urllib.request.Request(
            self._base + "/api/refresh", data=b"{}",
            headers={"Content-Type": _JSON_TYPE, "Origin": "http://["},
        )

        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

        with error.exception as response:
            self.assertEqual(response.status, HTTPStatus.FORBIDDEN)

        self._recorder.refresh_sources.assert_not_called()

    def test_untrusted_host(self):
        # A rebound domain must not read local data or invoke recorder actions.
        self._recorder.state.return_value = {}

        for path, data in (("/api/state", None), ("/api/refresh", b"{}")):
            request = urllib.request.Request(
                self._base + path, data=data,
                headers={"Host": "attacker.example", "Content-Type": _JSON_TYPE},
            )

            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

                with error.exception as response:
                    self.assertEqual(response.status, HTTPStatus.FORBIDDEN)

        self.assertEqual(self._recorder.mock_calls, [])
