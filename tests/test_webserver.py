import json
import logging
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http import HTTPStatus
from pathlib import Path
from unittest.mock import Mock, call

from tivu.webserver import make_server

_HOST = "127.0.0.1"
_SECOND_HOST = "127.0.0.2"
_REQUEST_TIMEOUT = 5
_JSON_TYPE = "application/json"


class WebserverTests(unittest.TestCase):
    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_server(self):
        with make_server({"hosts": ["::1"], "port": 0}, Mock()) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = f"http://[::1]:{server.server_port}/health"
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(url, timeout=_REQUEST_TIMEOUT) as response:
                    self.assertEqual(json.load(response), {"ok": True})
            finally:
                server.shutdown()
                worker.join(_REQUEST_TIMEOUT)

    def test_wildcard_listener(self):
        with make_server({"hosts": ["0.0.0.0"], "port": 0}, Mock()) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = f"http://{_HOST}:{server.server_port}/health"
                for host in (_HOST, "localhost"):
                    request = urllib.request.Request(url, headers={"Host": host})
                    with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
                        self.assertEqual(response.status, HTTPStatus.OK)

                request = urllib.request.Request(url, headers={"Host": "untrusted.example"})
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

                with error.exception as response:
                    self.assertEqual(response.status, HTTPStatus.FORBIDDEN)
            finally:
                server.shutdown()
                worker.join(_REQUEST_TIMEOUT)

    def setUp(self):
        self._recorder = Mock()
        self._server = make_server({"hosts": [_HOST, _SECOND_HOST], "port": 0}, self._recorder)
        self._thread = threading.Thread(target=self._server.serve_forever)
        self._thread.start()
        self.addCleanup(self._close)
        self._base = f"http://{_HOST}:{self._server.server_port}"

    def _close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def _post(self, path, payload, **headers):
        request = urllib.request.Request(
            self._base + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": _JSON_TYPE, **headers},
        )
        return urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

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

    def test_second_listener(self):
        base = f"http://{_SECOND_HOST}:{self._server.server_port}"
        with urllib.request.urlopen(base + "/health", timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(json.load(response), {"ok": True})

        request = urllib.request.Request(
            base + "/api/refresh", data=b"{}", headers={"Content-Type": _JSON_TYPE, "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(json.load(response), {"ok": True})

        request.add_header("Origin", self._base)
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

        with error.exception as response:
            self.assertEqual(response.status, HTTPStatus.FORBIDDEN)

        self._recorder.refresh_sources.assert_called_once_with()

    def test_static_resources(self):
        for path in ("/", "/app.js", "/api.js", "/service.js", "/view.js", "/theme.js",
                     "/style.css", "/icon.svg"):
            with self.subTest(path=path), urllib.request.urlopen(
                self._base + path, timeout=_REQUEST_TIMEOUT,
            ) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                self.assertTrue(response.read())

        self.assertEqual(self._recorder.mock_calls, [])

    def test_post_access_is_debug(self):
        with (
            self.assertLogs("tivu", level="DEBUG") as logs,
            self._post("/api/ai/query", {"query": "private preferences"}) as response,
        ):
            response.read()

        self.assertEqual([record.levelno for record in logs.records], [logging.DEBUG])
        self.assertIn(f'"POST /api/ai/query HTTP/1.1" {HTTPStatus.OK}', logs.output[0])
        self.assertNotIn("private preferences", logs.output[0])

    def test_missing_route_is_debug(self):
        with self.assertLogs("tivu", level="DEBUG") as logs:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(self._base + "/health/unknown", timeout=_REQUEST_TIMEOUT)

            with error.exception as response:
                self.assertEqual(response.code, HTTPStatus.NOT_FOUND)

        self.assertEqual([record.levelno for record in logs.records], [logging.DEBUG])

    def test_http_error_is_warning(self):
        request = urllib.request.Request(self._base + "/health", method="DELETE")

        with self.assertLogs("tivu", level="WARNING") as logs:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

            error.exception.close()

        self.assertEqual([record.levelno for record in logs.records], [logging.WARNING])

    def test_ai_discovery(self):
        programmes = [{"id": 7, "title": "Film"}]
        self._recorder.discover_ai.return_value = programmes
        payload = {"query": "Classic films"}
        with self._post("/api/ai/discover", payload) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(json.load(response), {"programmes": programmes})

        self._recorder.discover_ai.assert_called_once_with(payload)
        self._recorder.save_ai_query.assert_not_called()
        self._recorder.run_ai.assert_not_called()

    def test_command_routes(self):
        channel = {"channel": "Cinema", "state": "disabled"}
        video = {"name": "video.ts"}
        query = {"query": "Films"}
        group = {"group": "ai-scheduled"}
        commands = (
            ("/api/refresh", "refresh_sources", {}, ()),
            ("/api/refresh?source=dashboard", "refresh_sources", {}, ()),
            ("/api/reset", "reset_guide", {}, ()),
            ("/api/ai/query", "save_ai_query", query, (query,)),
            ("/api/ai/run", "run_ai", {}, ()),
            ("/api/ai/reset", "reset_ai", {}, ()),
            ("/api/channels/state", "set_channel_state", channel, (channel,)),
            ("/api/files/delete", "delete_file", video, (video,)),
            ("/api/recordings/stop", "stop_recording",
             {"source": "video.mkv", "action": "discard"}, ({"source": "video.mkv", "action": "discard"},)),
            ("/api/series/7/delete", "delete_series", {}, (7,)),
            ("/api/recordings/7/cancel", "cancel", {}, (7,)),
            ("/api/recordings/clear", "clear_recordings", group, (group,)),
        )

        # Test route contracts here; recorder tests cover their domain effects.
        for path, method, payload, args in commands:
            self._recorder.reset_mock()
            with self.subTest(path=path), self._post(path, payload) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(json.load(response), {"ok": True})
                self.assertEqual(self._recorder.mock_calls, [getattr(call, method)(*args)])

    def test_recording_file(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        video = directory / "video.ts"
        video.write_bytes(b"0123456789")
        self._recorder.video_path.return_value = video

        with urllib.request.urlopen(self._base + "/api/files/video.ts", timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(response.headers.get_content_type(), "video/mp2t")
            self.assertEqual(
                response.headers["Content-Disposition"],
                'inline; filename="video.ts"',
            )
            self.assertEqual(response.headers["Accept-Ranges"], "bytes")
            self.assertEqual(response.headers["Content-Length"], "10")
            self.assertEqual(response.read(), b"0123456789")

        self._recorder.video_path.assert_called_once_with({"name": "video.ts"})

        request = urllib.request.Request(self._base + "/api/files/video.ts", method="HEAD")
        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.OK)
            self.assertEqual(response.headers["Content-Length"], "10")
            self.assertEqual(response.read(), b"")

        request = urllib.request.Request(
            self._base + "/api/files/video.ts", headers={"Range": "bytes=2-5"},
        )
        with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT) as response:
            self.assertEqual(response.status, HTTPStatus.PARTIAL_CONTENT)
            self.assertEqual(response.headers["Content-Range"], "bytes 2-5/10")
            self.assertEqual(response.read(), b"2345")

    def test_playlist(self):
        playlist = "#EXTM3U\n#EXTINF:-1,Channel One\nhttps://example.com/one\n"
        self._recorder.playlist.return_value = playlist
        cases = (
            ({"kind": "live", "name": "Cinema"}, 'attachment; filename="Cinema.m3u"'),
            ({"kind": "file", "name": "Recorded show.ts"},
             "attachment; filename*=utf-8''Recorded%20show.ts.m3u"),
        )

        for payload, disposition in cases:
            self._recorder.reset_mock()
            with self.subTest(payload=payload), self._post("/api/playlist", payload) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(response.headers.get_content_type(), "audio/x-mpegurl")
                self.assertEqual(response.headers["Content-Disposition"], disposition)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.read().decode(), playlist)

            self._recorder.playlist.assert_called_once_with(payload, self._base + "/")

    def test_application_errors(self):
        cases = (
            (ValueError, HTTPStatus.BAD_REQUEST),
            (TypeError, HTTPStatus.BAD_REQUEST),
            (FileNotFoundError, HTTPStatus.BAD_REQUEST),
            (PermissionError, HTTPStatus.FORBIDDEN),
            (RuntimeError, HTTPStatus.SERVICE_UNAVAILABLE),
        )
        for failure, status in cases:
            self._recorder.video_path.side_effect = failure("Unavailable")

            with self.subTest(failure=failure), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(
                    self._base + "/api/files/video.ts", timeout=_REQUEST_TIMEOUT,
                )

            with error.exception as response:
                self.assertEqual(response.status, status)
                self.assertEqual(json.load(response), {"error": "Unavailable"})

        for failure, status in cases:
            self._recorder.playlist.side_effect = failure("Unavailable")

            with self.subTest(failure=failure), self.assertRaises(urllib.error.HTTPError) as error:
                self._post("/api/playlist", {"kind": "file", "name": "video.ts"})

            with error.exception as response:
                self.assertEqual(response.status, status)
                self.assertEqual(json.load(response), {"error": "Unavailable"})

    def test_no_process_endpoint(self):
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._post("/api/files/process", {})

        with error.exception as response:
            self.assertEqual(response.status, HTTPStatus.METHOD_NOT_ALLOWED)

        self.assertEqual(self._recorder.mock_calls, [])

    def test_openapi(self):
        with urllib.request.urlopen(self._base + "/openapi.json", timeout=_REQUEST_TIMEOUT) as response:
            paths = json.load(response)["paths"]

        self.assertIn("get", paths["/health"])
        self.assertIn("get", paths["/api/state"])
        self.assertIn("get", paths["/api/files/{name}"])
        self.assertIn("post", paths["/api/playlist"])
        self.assertIn("post", paths["/api/recordings/{recording_id}/cancel"])
        self.assertNotIn("/api/live", paths)
        self.assertNotIn("/api/play", paths)
        self.assertNotIn("/api/files/process", paths)
        schema = paths["/api/recordings"]["post"]["requestBody"]["content"][_JSON_TYPE]["schema"]
        self.assertEqual(schema["required"], ["name", "url", "start", "end"])

        with urllib.request.urlopen(self._base + "/docs", timeout=_REQUEST_TIMEOUT) as response:
            page = response.read()

        self.assertIn(b"/openapi.json", page)
        self.assertNotIn(b"https://", page)
        for asset in ("swagger-ui.css", "swagger-ui-bundle.js"):
            self.assertIn(f"/docs/{asset}".encode(), page)
            with urllib.request.urlopen(self._base + f"/docs/{asset}", timeout=_REQUEST_TIMEOUT) as response:
                self.assertTrue(response.read(1))

        self.assertEqual(self._recorder.mock_calls, [])

    def test_invalid_origin(self):
        for origin in ("http://[", "https://untrusted.example"):
            with self.subTest(origin=origin), self.assertRaises(urllib.error.HTTPError) as error:
                self._post("/api/refresh", {}, Origin=origin)

            with error.exception as response:
                self.assertEqual(response.status, HTTPStatus.FORBIDDEN)

        self._recorder.refresh_sources.assert_not_called()

    def test_invalid_payloads(self):
        cases = (
            (b"[]", _JSON_TYPE, HTTPStatus.BAD_REQUEST),
            (b"{", _JSON_TYPE, HTTPStatus.BAD_REQUEST),
            (b"{}", "text/plain", HTTPStatus.UNSUPPORTED_MEDIA_TYPE),
            (b" " * 65_537, _JSON_TYPE, HTTPStatus.BAD_REQUEST),
        )
        for data, media_type, status in cases:
            request = urllib.request.Request(
                self._base + "/api/refresh", data=data, headers={"Content-Type": media_type},
            )
            with self.subTest(status=status), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT)

            with error.exception as response:
                self.assertEqual(response.status, status)
                self.assertIn("error", json.load(response))

        self.assertEqual(self._recorder.mock_calls, [])

    def test_untrusted_host(self):
        # A rebound domain must not read local data or invoke recorder actions.
        self._recorder.state.return_value = {}

        for path, data in (("/api/state", None), ("/docs", None), ("/api/refresh", b"{}")):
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
