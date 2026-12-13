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
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.domain import ChannelState, RecordingGroup, RecordingOrigin, Source, Status
from tivu.recorder import Recorder
from tivu.storage import Store
from tivu.webserver import handler_for

_ROOT = files("tivu")
_PADDING = {"start": 60, "end": 120}
_PLAYLIST = b'#EXTM3U\n#EXTINF:-1 tvg-id="cinema",Cinema\nhttps://example.com/live\n'
_EPG = b"""<tv><channel id="cinema"/>
<programme channel="cinema" start="20991210200000 +0000" stop="20991210210000 +0000">
<title>Film</title></programme></tv>"""


class AiRecordingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._config = load_config(_ROOT / "config.toml")

        for key in ("database", "recordings_directory", "cache_directory"):
            self._config["storage"][key] = str(Path(temp.name) / key)

        driver = patch("tivu.recorder.LlmDriver")
        self._llm = driver.start().return_value
        self.addCleanup(driver.stop)
        self._llm.available.return_value = False
        self._store = Store(self._config["storage"]["database"])
        self._recorder = Recorder(self._config, store=self._store)
        self._now = time.time()
        self._programme = {
            "title": "Film", "channel": "Cinema", "url": "https://example.com/live",
            "start": self._now + 3600, "end": self._now + 7200,
        }

    def _schedule(self, *programmes):
        self._store.schedule_ai(programmes or [self._programme], _PADDING, self._now)

    def test_state_ai_enabled(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                self._llm.available.return_value = enabled
                self.assertEqual(self._recorder.state()["ai_enabled"], enabled)

    def test_query_persists(self):
        self.assertEqual(self._store.ai_query(), "")
        query = 'Film classici\nDocumentari "storici"'
        self._recorder.save_ai_query({"query": query})
        self.assertEqual(Store(self._config["storage"]["database"]).ai_query(), query)
        self.assertEqual(self._recorder.state()["ai_query"], query)
        self._recorder.save_ai_query({"query": ""})
        self.assertEqual(self._store.ai_query(), "")

    def test_invalid_query(self):
        for value in (None, 42, [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self._recorder.save_ai_query({"query": value})

    def test_save_resets_ai_queue(self):
        for query in ("Films", "Films", ""):
            with self.subTest(query=query):
                self._schedule()
                self._recorder.save_ai_query({"query": query})
                self._store.prune_recordings()
                self.assertEqual(self._store.recordings(), [])
                self.assertEqual(self._store.ai_query(), query)

    def test_save_resets_exclusions(self):
        for group in (None, RecordingGroup.AI):
            with self.subTest(group=group):
                self._schedule()
                row, = self._store.recordings()

                if group is None:
                    self._recorder.cancel(row["id"])
                else:
                    self._recorder.clear_recordings({"group": group})

                self._store.prune_recordings()
                self._schedule()
                self.assertEqual(self._store.recordings(), [])
                self._recorder.save_ai_query({"query": "Films"})
                self._schedule()
                row, = self._store.recordings()
                self.assertEqual(row["status"], Status.SCHEDULED)

    def test_save_keeps_captures(self):
        self._schedule()
        row, = self._store.recordings()

        with self._store.claim(row["id"], "film.ts"):
            pass

        self._store.add_recording(
            "Manual", self._programme["url"], self._programme["start"],
            self._programme["end"], self._now,
        )
        before = self._store.recordings()
        self._recorder.save_ai_query({"query": "Films"})
        self.assertEqual(self._store.recordings(), before)

    def test_manual_ai_run(self):
        with patch("tivu.guide.Recommender") as recommender:
            recommender.return_value.select.return_value = [self._programme]
            self._recorder.run_ai()

        row, = self._store.recordings()
        self.assertEqual(row["origin"], RecordingOrigin.AI)
        self.assertEqual(row["name"], self._programme["title"])

    def test_discovery_does_not_save(self):
        self._recorder.save_ai_query({"query": "Saved preferences"})
        query = "Space documentaries"

        with patch("tivu.guide.Recommender") as recommender:
            recommender.return_value.select.return_value = [self._programme]
            self.assertEqual(
                self._recorder.discover_ai({"query": query}), [self._programme],
            )
            recommender.return_value.select.assert_called_once_with(query)

        self.assertEqual(self._store.ai_query(), "Saved preferences")
        self.assertEqual(self._store.recordings(), [])

    def test_discovery_invalid_query(self):
        for value in (None, 42, [], {}, "", " \n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self._recorder.discover_ai({"query": value})

    def test_discovery_disabled(self):
        with self.assertRaisesRegex(RuntimeError, "--chatgpt-login"):
            self._recorder.discover_ai({"query": "Films"})

    def test_manual_ai_error(self):
        with patch("tivu.guide.Recommender") as recommender:
            recommender.return_value.select.side_effect = RuntimeError("AI unavailable")

            with self.assertRaisesRegex(RuntimeError, "AI unavailable"):
                self._recorder.run_ai()

    def test_http_ai_query_and_run(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self._recorder))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        try:
            base = f"http://127.0.0.1:{server.server_port}"

            def post(path, payload):
                request = urllib.request.Request(
                    base + path, data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                return urllib.request.urlopen(request)

            with post("/api/ai/query", {"query": "Film classici"}) as response:
                self.assertEqual(response.status, HTTPStatus.OK)

            self.assertEqual(self._store.ai_query(), "Film classici")

            with patch("tivu.guide.Recommender") as recommender:
                recommender.return_value.select.return_value = [self._programme]

                with post("/api/ai/run", {}) as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

                self.assertEqual(len(self._store.recordings()), 1)
                recommender.return_value.select.side_effect = RuntimeError("AI unavailable")

                with self.assertRaises(urllib.error.HTTPError) as error:
                    post("/api/ai/run", {})

                self.assertEqual(error.exception.code, HTTPStatus.SERVICE_UNAVAILABLE)
                self.assertEqual(json.load(error.exception), {"error": "AI unavailable"})
                error.exception.close()

            with self.assertRaises(urllib.error.HTTPError) as error:
                post("/api/ai/query", {"query": None})

            self.assertEqual(error.exception.code, HTTPStatus.BAD_REQUEST)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_schedule_and_persist(self):
        self._schedule()
        row, = Store(self._config["storage"]["database"]).recordings()
        self.assertEqual(row["origin"], RecordingOrigin.AI)
        self.assertEqual(row["status"], Status.SCHEDULED)
        self.assertEqual(row["start"], self._programme["start"] - _PADDING["start"])
        self.assertEqual(row["end"], self._programme["end"] + _PADDING["end"])
        self.assertEqual(self._store.due(row["start"]), [row])

    def test_replace_pending_pick(self):
        self._schedule()
        original, = self._store.recordings()
        updated = {**self._programme, "start": self._now + 4000, "end": self._now + 8000}
        self._schedule(updated, updated)
        row, = self._store.recordings()
        self.assertEqual(row["id"], original["id"])
        self.assertEqual(row["start"], updated["start"] - _PADDING["start"])
        self.assertEqual(row["end"], updated["end"] + _PADDING["end"])

    def test_keep_manual_recording(self):
        programme = self._programme
        self._store.add_recording(
            programme["title"], programme["url"], programme["start"],
            programme["end"], self._now,
        )
        before = self._store.recordings()
        self._schedule()
        self.assertEqual(self._store.recordings(), before)
        self.assertEqual(before[0]["origin"], RecordingOrigin.MANUAL)

    def test_keep_active_recording(self):
        self._schedule()
        row, = self._store.recordings()

        with self._store.claim(row["id"], "film.ts"):
            pass

        before = self._store.recordings()
        self._schedule({**self._programme, "end": self._programme["end"] + 60})
        self.assertEqual(self._store.recordings(), before)

    def test_keep_unselected_picks(self):
        self._schedule()
        self._store.schedule_ai([], _PADDING, self._now)
        self.assertEqual(len(self._store.recordings()), 1)

    def test_cancelled_ai_excluded(self):
        self._schedule()
        row, = self._store.recordings()
        self._recorder.cancel(row["id"])
        self._store.prune_recordings()
        self._store = Store(self._config["storage"]["database"])

        for shift in (-900, 0, 900):
            with self.subTest(shift=shift):
                self._schedule({
                    **self._programme, "title": "  FILM \n",
                    "start": self._programme["start"] + shift,
                })
                self.assertEqual(self._store.recordings(), [])

    def test_exclusion_start(self):
        padding = {"start": 1800, "end": 120}
        self._store.schedule_ai([self._programme], padding, self._now)
        row, = self._store.recordings()
        self._recorder.cancel(row["id"])
        self._store.prune_recordings()
        self._schedule()
        self.assertEqual(self._store.recordings(), [])

    def test_exclusion_epg_shift(self):
        self._schedule()
        shifted = {**self._programme, "start": self._programme["start"] + 1800}
        self._schedule(shifted)
        row, = self._store.recordings()
        self._recorder.cancel(row["id"])
        self._store.prune_recordings()
        self._schedule(shifted)
        self.assertEqual(self._store.recordings(), [])

    def test_exclusion_other_airings(self):
        self._schedule()
        row, = self._store.recordings()
        self._recorder.cancel(row["id"])
        self._store.prune_recordings()

        for changes in (
            {"channel": "Other channel"},
            {"title": "Other film"},
            {"start": self._programme["start"] + 901},
        ):
            with self.subTest(changes=changes):
                self._schedule({**self._programme, **changes})
                row, = self._store.recordings()
                self.assertEqual(row["status"], Status.SCHEDULED)
                self._store.finish(row["id"], Status.COMPLETED)
                self._store.prune_recordings()

    def test_clear_ai_exclusions(self):
        self._schedule()
        self._recorder.clear_recordings({"group": RecordingGroup.AI})
        self._store.prune_recordings()
        self._schedule()
        self.assertEqual(self._store.recordings(), [])

    def test_manual_cancel_allows_ai(self):
        programme = self._programme
        identifier = self._store.add_recording(
            programme["title"], programme["url"], programme["start"],
            programme["end"], self._now,
        )
        self._recorder.cancel(identifier)
        self._store.prune_recordings()
        self._schedule()
        self.assertEqual(len(self._store.recordings()), 1)

    def test_reset_ai_exclusions(self):
        self._schedule()
        row, = self._store.recordings()
        self._recorder.cancel(row["id"])
        self._store.reset()
        self._schedule()
        self.assertEqual(len(self._store.recordings()), 1)

    def test_active_pick_later_airing(self):
        self._schedule()
        row, = self._store.recordings()

        with self._store.claim(row["id"], "film.ts"):
            pass

        self._schedule({
            **self._programme,
            "start": self._programme["end"] + 3600,
            "end": self._programme["end"] + 7200,
        })
        rows = self._store.recordings()
        self.assertEqual(len(rows), 2)
        self.assertEqual(self._store.recording(row["id"])["status"], Status.RECORDING)

    def test_skip_disabled_channel(self):
        channel = {
            "name": self._programme["channel"], "epg_id": "cinema",
            "alias": "", "url": self._programme["url"],
        }
        self._store.save_source(Source.CHANNELS, [channel], [], self._now)

        self._store.set_channel_state(channel["name"], ChannelState.DISABLED, self._now)
        self._schedule()
        self.assertEqual(self._store.recordings(), [])

    def test_skip_invalid_windows(self):
        self._schedule(
            {**self._programme, "end": None},
            {**self._programme, "end": self._now - 1},
            {**self._programme, "end": self._programme["start"]},
        )
        self.assertEqual(self._store.recordings(), [])

    def test_skip_started_after_llm(self):
        self._schedule(
            {**self._programme, "start": self._now - 1},
            {**self._programme, "start": self._now},
        )
        self.assertEqual(self._store.recordings(), [])

    def test_elapsed_padding(self):
        programme = {**self._programme, "start": self._now + 1}
        self._schedule(programme)
        row, = self._store.recordings()
        self.assertGreater(row["start"], self._now)
        self.assertEqual(self._store.due(self._now), [])

    def test_restart_skips_overdue_ai(self):
        self._schedule()
        row, = self._store.recordings()
        manual_id = self._store.add_recording(
            "Manual", self._programme["url"], row["start"], row["end"], self._now,
        )

        with patch("tivu.recorder.time.time", return_value=row["start"] + 1):
            Recorder(self._config, store=self._store)

        self.assertIsNone(self._store.recording(row["id"]))
        self.assertEqual(self._store.recording(manual_id)["status"], Status.SCHEDULED)
        self.assertEqual(
            [entry["id"] for entry in self._store.due(row["start"] + 1)], [manual_id],
        )

    def test_restart_keeps_future_ai(self):
        self._schedule()
        before = self._store.recordings()
        Recorder(self._config, store=self._store)
        self.assertEqual(self._store.recordings(), before)

    def test_restart_skips_partial_ai(self):
        self._schedule()
        row, = self._store.recordings()

        with self._store.claim(row["id"], "partial.ts"):
            pass

        with patch("tivu.recorder.time.time", return_value=row["start"] + 1):
            Recorder(self._config, store=self._store)

        self.assertIsNone(self._store.recording(row["id"]))

    def test_only_epg_triggers_ai(self):
        self._llm.available.return_value = True

        with (
            patch("tivu.guide.Recommender") as recommender,
            patch("tivu.recorder.SourceReader.fetch", side_effect=[_PLAYLIST, _EPG, _EPG]),
        ):
            recommender.return_value.select.return_value = [self._programme]
            self._recorder._guide.refresh(Source.CHANNELS)
            recommender.assert_not_called()
            self._recorder._guide.refresh(Source.EPG)
            self._recorder._guide.refresh(Source.EPG)
            self.assertEqual(recommender.return_value.select.call_count, 2)

        self.assertEqual(len(self._store.recordings()), 1)

    def test_signed_out_skips_ai(self):
        with (
            patch("tivu.guide.Recommender") as recommender,
            patch("tivu.recorder.SourceReader.fetch", side_effect=[_PLAYLIST, _EPG]),
        ):
            self._recorder._guide.refresh(Source.CHANNELS)
            self._recorder._guide.refresh(Source.EPG)
            recommender.assert_not_called()

    def test_llm_error_keeps_guide(self):
        self._schedule()
        before = self._store.recordings()
        self._llm.available.return_value = True

        with (
            patch("tivu.guide.Recommender") as recommender,
            patch("tivu.recorder.SourceReader.fetch", side_effect=[_PLAYLIST, _EPG]),
        ):
            recommender.return_value.select.side_effect = RuntimeError("Unavailable")
            self._recorder._guide.refresh(Source.CHANNELS)

            with self.assertLogs("tivu", level="ERROR") as logs:
                self._recorder._guide.refresh(Source.EPG)

        self.assertEqual(
            logs.output,
            ["ERROR:tivu.guide:Could not refresh AI recordings: Unavailable"],
        )
        self.assertIsNone(logs.records[0].exc_info)
        self.assertEqual(self._store.recordings(), before)
        self.assertEqual(len(self._store.programmes(self._now)), 1)
        status = next(row for row in self._store.source_status() if row["name"] == Source.EPG)
        self.assertIsNone(status["error"])

    def test_failed_download_skips_ai(self):
        self._llm.available.return_value = True

        with (
            patch("tivu.guide.Recommender") as recommender,
            patch("tivu.recorder.SourceReader.fetch", side_effect=OSError("Offline")),
            self.assertLogs("tivu", level="ERROR"),
        ):
            self._recorder._guide.refresh(Source.EPG)
            recommender.assert_not_called()
