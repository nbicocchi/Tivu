import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path

from tivu.configuration import load_config
from tivu.domain import RecordingGroup, Source, Status
from tivu.recorder import Recorder
from tivu.storage import Store
from tivu.webserver import handler_for

_ROOT = files("tivu")
_JSON_TYPE = "application/json"


class ClearRecordingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = load_config(_ROOT / "config.toml")

        for key in ("database", "recordings_directory", "cache_directory"):
            config["storage"][key] = str(Path(temp.name) / key)

        self._store = Store(config["storage"]["database"])
        self._recorder = Recorder(config, store=self._store)
        self._now = time.time()
        self._ids = {}
        self._file = Path(config["storage"]["recordings_directory"]) / "retained.ts"
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_bytes(b"recorded video")

        programmes = [
            {
                "title": f"Series {index}", "channel": "Cinema",
                "url": "https://example.com/series", "description": "",
                "start": self._now + 3600, "end": self._now + 7200,
            }
            for index in range(3)
        ]
        self._store.save_source(Source.EPG, [], programmes, self._now)

        for programme in programmes:
            self._store.add_series(
                programme["title"], programme["channel"], {"start": 0, "end": 0}, self._now,
            )

        self._ids[RecordingGroup.RECURRING] = [row["id"] for row in self._store.recordings()]
        self._ids[RecordingGroup.MANUAL] = [
            self._store.add_recording(
                f"Manual {index}", "https://example.com/manual",
                self._now + 3600, self._now + 7200, self._now,
            )
            for index in range(3)
        ]
        self._store.schedule_ai(
            [{**programme, "title": f"AI {index}"} for index, programme in enumerate(programmes)],
            {"start": 0, "end": 0}, self._now,
        )
        self._ids[RecordingGroup.AI] = [
            row["id"] for row in self._store.recordings() if row["ai_channel"] is not None
        ]

        for ids in self._ids.values():
            with self._store.claim(ids[0], self._file.name):
                pass

            with self._store.claim(ids[1], self._file.name):
                pass

            self._store.finish(ids[1], Status.COMPLETED)

    def test_clear_each_group(self):
        for group in RecordingGroup:
            with self.subTest(group=group):
                before = {row["id"]: row for row in self._store.recordings()}
                self._recorder.clear_recordings({"group": group})

                for identifier, original in before.items():
                    row = self._store.recording(identifier)

                    if identifier == self._ids[group][2]:
                        self.assertEqual(row["status"], Status.CANCELLED)
                        continue

                    self.assertEqual(row, original)

                self.assertEqual(self._file.read_bytes(), b"recorded video")
                self._recorder.clear_recordings({"group": group})

        self.assertEqual(self._store.series(), [])

    def test_manual_clear_rules(self):
        before = {row["id"]: row for row in self._store.recordings()}
        self._recorder.clear_recordings({"group": RecordingGroup.MANUAL})
        self.assertEqual(self._store.series(), [])

        for group, ids in self._ids.items():
            for identifier in ids:
                original = before[identifier]
                row = self._store.recording(identifier)

                if group != RecordingGroup.AI and original["status"] == Status.SCHEDULED:
                    self.assertEqual(row["status"], Status.CANCELLED)
                    continue

                self.assertEqual(row, original)

        self.assertEqual(self._file.read_bytes(), b"recorded video")

    def test_invalid_group_keeps_all(self):
        before = self._store.recordings()

        for payload in ({}, {"group": "unknown"}, {"group": None}):
            with self.assertRaises(ValueError):
                self._recorder.clear_recordings(payload)

        self.assertEqual(self._store.recordings(), before)

    def test_http_clear(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self._recorder))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        try:
            url = f"http://127.0.0.1:{server.server_port}/api/recordings/clear"
            request = urllib.request.Request(
                url, data=json.dumps({"group": RecordingGroup.AI}).encode(),
                headers={"Content-Type": _JSON_TYPE}, method="POST",
            )

            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(json.load(response), {"ok": True})

            self.assertEqual(
                self._store.recording(self._ids[RecordingGroup.AI][2])["status"], Status.CANCELLED,
            )
            request.data = b'{"group":"unknown"}'

            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request)

            self.assertEqual(error.exception.code, HTTPStatus.BAD_REQUEST)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
