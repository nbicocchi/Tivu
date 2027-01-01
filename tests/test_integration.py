import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import (
    BaseHTTPRequestHandler,
    SimpleHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from tivu.artwork import Artwork
from tivu.configuration import load_config
from tivu.curation import Curator
from tivu.domain import (
    ACTIVITY_RETENTION_SECONDS,
    AiUnavailable,
    ChannelState,
    Conflict,
    EncoderVariant,
    Toggle,
)
from tivu.encoding_driver import EncodingRun, check_encoder, encoder_args
from tivu.genres import GENRES
from tivu.recorder import Recorder
from tivu.source_service import SourceService
from tivu.storage import Store
from tivu.webserver import make_server


class StorageConfigTest(unittest.TestCase):
    def test_explicit_data_directory_is_the_storage_root(self):
        with patch.dict(os.environ, {
            "TIVU_DATA_DIR": "/data", "XDG_DATA_HOME": "/unused",
        }):
            storage = load_config()["storage"]
        self.assertEqual(storage["database"], "/data/db/recorder.sqlite")
        self.assertEqual(storage["recordings_directory"], "/data/recordings")


class RecorderTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": directory}))
        self.config = load_config()
        self.store = Store(self.config["storage"]["database"])
        self.now = time.time()
        self.store.save_channels([{
            "id": "test.us", "name": "Fixture", "country": "US",
            "streams": ["https://example.com/fixture.ts"],
        }], self.now)

    def test_startup(self):
        recorder = Recorder(self.config, self.store)
        self.assertEqual(recorder.get_settings()["max_parallel"], 4)

    def test_environment_config_and_saved_settings(self):
        with patch.dict(os.environ, {
            "TIVU_HOST": "127.0.0.1", "TIVU_PORT": "18000",
            "TIVU_EPG_DIR": "/tmp/epg", "TIVU_RESERVE_FREE_GB": "2",
        }):
            config = load_config()
        self.assertEqual(config["server"], {"hosts": ["127.0.0.1"], "port": 18000})
        self.assertEqual(config["storage"]["data_directory"], self.config["storage"]["data_directory"])
        self.assertEqual(config["storage"]["reserve_free_gb"], 2.0)
        self.assertEqual(config["sources"]["epg_shared_directory"], "/tmp/epg")
        recorder = Recorder(config, self.store)
        settings = recorder.get_settings()
        self.assertEqual(settings["countries"], [])
        self.assertEqual(settings["timezone"], "Europe/Rome")
        self.assertEqual(settings["max_parallel"], 4)
        self.assertEqual(settings["storage_cap_bytes"], 100_000_000_000)
        self.assertFalse(settings["auto_record"])
        self.assertNotIn("ai_configured", settings)
        recorder.save_settings({
            "revision": settings["revision"], "countries": ["IT"], "timezone": "Europe/Paris",
            "max_parallel": 7, "ai_model": "from-settings", "ai_endpoint": "https://example.com/v1",
        })
        restarted = Recorder(load_config()).get_settings()
        self.assertEqual(restarted["countries"], ["IT"])
        self.assertEqual(restarted["timezone"], "Europe/Paris")
        self.assertEqual(restarted["max_parallel"], 7)
        self.assertEqual(restarted["ai_model"], "from-settings")
        self.assertFalse(restarted["auto_record"])
        self.assertNotIn("ai_configured", restarted)

    def test_channel_disable_persists_and_excludes_epg(self):
        shared = Path(self.config["storage"]["data_directory"]) / "epg"
        self.config["sources"]["epg_shared_directory"] = str(shared)
        self.store.save_channels([{
            "id": "test.us", "name": "Fixture", "country": "US",
            "streams": ["https://example.com/fixture.ts"],
            "guide_id": "Fixture.us@SD", "guide_site": "example.com",
            "guide_site_id": "1", "guide_lang": "en",
        }], self.now)
        recorder = Recorder(self.config, self.store)
        self.store.replace_programmes([{
            "id": "live-fixture", "title": "Fixture", "channel_id": "test.us",
            "start": self.now + 60, "end": self.now + 120,
        }], self.now)
        result = recorder.set_channel_state("test.us", ChannelState.DISABLED, self.now)
        self.assertFalse(result["enabled"])
        self.assertEqual(self.store.channel("test.us")["state"], "disabled")
        available = {row["id"]: row for row in recorder.channels()["available"]}
        self.assertFalse(available["test.us"]["enabled"])
        self.assertEqual(recorder.guide(now=self.now)["items"], [])
        with self.assertRaises(KeyError):
            recorder.channel_playlist("test.us", "http://localhost", self.now)
        self.assertNotIn("Fixture.us@SD", (shared / "channels.xml").read_text())
        self.store.save_channels([{
            "id": "test.us", "name": "Fixture", "country": "US",
            "streams": ["https://example.com/fixture.ts"], "state": "enabled",
            "guide_id": "Fixture.us@SD", "guide_site": "example.com",
            "guide_site_id": "1", "guide_lang": "en",
        }], self.now)
        self.assertEqual(self.store.channel("test.us")["state"], "disabled")
        self.assertTrue(recorder.set_channel_state("test.us", ChannelState.ENABLED, self.now)["enabled"])
        self.assertEqual(self.store.channel("test.us")["state"], "enabled")
        self.assertIn("Fixture.us@SD", (shared / "channels.xml").read_text())
        self.assertIn("Fixture.us@SD", recorder.channel_playlist(
            "test.us", "http://localhost", self.now,
        )[0])

    def test_recording_pause_stops_captures_and_blocks_launch(self):
        recorder = Recorder(self.config, self.store)
        staging = Path(self.config["storage"]["staging_directory"])
        partial = staging / "active.capture.mkv"
        partial.write_bytes(b"partial")
        self.store.create_job({
            "id": "active", "title": "Active", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": self.now - 10, "end": self.now + 60,
            "broadcast_start": self.now - 10, "broadcast_end": self.now + 50,
            "stage": "recording", "temp_path": partial.name,
            "created": self.now, "updated": self.now,
        })
        self.store.create_job({
            "id": "due", "title": "Due", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": self.now - 1, "end": self.now + 60,
            "broadcast_start": self.now - 1, "broadcast_end": self.now + 59,
            "stage": "scheduled", "created": self.now, "updated": self.now,
        })

        class FakeCapture:
            reason = None

            def stop(self, reason):
                self.reason = reason

            def poll(self):
                return 1

        capture = FakeCapture()
        recorder._active_captures["active"] = {"capture": capture, "end": self.now + 60}
        result = recorder.set_recording_paused(True, self.now)
        self.assertTrue(result["paused"])
        self.assertTrue(recorder.status(self.now)["recording_paused"])
        active = self.store.job("active")
        self.assertEqual(active["stage"], "failed")
        self.assertEqual(active["error"], "Recording stopped by pause")
        self.assertEqual(active["stopped"], 1)
        recorder._poll_captures(self.now)
        self.assertEqual(capture.reason, "stopped")
        self.assertNotIn("active", recorder._active_captures)
        self.assertFalse(partial.exists())

        with patch.object(recorder._captures, "start") as start_capture:
            recorder._launch_due(self.now)
            start_capture.assert_not_called()
        due = self.store.job("due")
        self.assertEqual(due["stage"], "failed")
        self.assertEqual(due["error"], "Recording missed: recording paused")
        self.assertTrue(Recorder(self.config).status(self.now)["recording_paused"])

        self.assertFalse(recorder.set_recording_paused(False, self.now)["paused"])
        self.store.create_job({
            "id": "after", "title": "After", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": self.now, "end": self.now + 60,
            "broadcast_start": self.now, "broadcast_end": self.now + 60,
            "stage": "scheduled", "created": self.now, "updated": self.now,
        })
        with patch.object(recorder._captures, "start", return_value=FakeCapture()) as start_capture:
            recorder._launch_due(self.now)
            start_capture.assert_called_once()
        self.assertEqual(self.store.job("after")["stage"], "recording")

    def test_disabling_channel_cancels_scheduled_jobs(self):
        recorder = Recorder(self.config, self.store)
        start = self.now + 600
        self.store.replace_programmes([{
            "id": "disabled-channel-programme", "title": "Fixture",
            "channel_id": "test.us", "start": start, "end": start + 60,
        }], self.now)
        job_id = recorder.schedule("disabled-channel-programme", now=self.now)["id"]
        recorder.set_channel_state("test.us", ChannelState.DISABLED, self.now)
        self.assertIsNone(self.store.job(job_id))

    def test_launch_drops_scheduled_jobs_on_disabled_channel(self):
        recorder = Recorder(self.config, self.store)
        self.store.set_channel_state("test.us", ChannelState.DISABLED.value, self.now)
        start = self.now + 10
        self.store.create_job({
            "id": "stale-disabled", "title": "Stale", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": start, "end": start + 60, "broadcast_start": start,
            "broadcast_end": start + 60, "stage": "scheduled",
            "created": self.now, "updated": self.now,
        })
        with patch.object(recorder._captures, "start") as start_capture:
            recorder._launch_due(self.now)
            start_capture.assert_not_called()
        self.assertIsNone(self.store.job("stale-disabled"))

    def test_guide_live_now_filter(self):
        recorder = Recorder(self.config, self.store)
        self.store.replace_programmes([
            {"id": "past", "title": "Past", "channel_id": "test.us", "start": self.now - 200, "end": self.now - 100},
            {"id": "live", "title": "Live", "channel_id": "test.us", "start": self.now - 100, "end": self.now + 100},
            {"id": "future", "title": "Future", "channel_id": "test.us", "start": self.now + 100, "end": self.now + 200},
        ], self.now)
        guide = recorder.guide(date="live", now=self.now)
        self.assertEqual([item["id"] for item in guide["items"]], ["live"])

    def test_tmdb_is_not_supported(self):
        self.assertNotIn("metadata", self.config)
        recorder = Recorder(self.config, self.store)
        settings = recorder.get_settings()
        self.assertNotIn("tmdb_api_key_set", settings)
        self.assertNotIn("tmdb_enabled", settings)
        self.assertNotIn("metadata_languages", settings["options"])
        status = recorder.status()
        self.assertNotIn("metadata", status)
        for payload in (
            {"revision": settings["revision"], "tmdb_enabled": False},
            {"revision": settings["revision"], "tmdb_api_key": "fixture"},
            {"revision": settings["revision"], "metadata_language": "it"},
            {"revision": settings["revision"], "exploration": 50},
        ):
            with self.assertRaisesRegex(ValueError, "Unknown setting"):
                recorder.save_settings(payload)
        self.assertEqual(self.store.credential("tmdb_api_key"), "")

    def test_country_playlist_codes(self):
        source = SourceService(self.config, self.store)
        with patch("tivu.source_service.fetch_url") as fetch:
            response = fetch.return_value = (unittest.mock.Mock(), b"#EXTM3U\n")
            response[0].headers.get_content_charset.return_value = "utf-8"
            source._fetch_manifest("GB")
        self.assertTrue(fetch.call_args.args[0].endswith("/countries/uk.m3u"))

    def test_source_refresh_preserves_guide(self):
        recorder = Recorder(self.config, self.store)
        recorder.save_settings({"revision": 1, "countries": ["IT", "GB"]})
        shared = Path(self.config["storage"]["data_directory"]) / "epg"
        self.config["sources"]["epg_shared_directory"] = str(shared)
        source = SourceService(self.config, self.store)
        manifest = '#EXTM3U\n#EXTINF:-1 tvg-id="{0}",Fixture\nhttps://example.com/fixture.ts\n'
        mapping = {"channel": "Fixture.it", "site": "example.com", "site_id": "4", "lang": "it"}
        with (
            patch.object(source, "_fetch_manifest", side_effect=[
                manifest.format("Fixture.it"), manifest.format("NoGuide.uk"),
            ]),
            patch("tivu.source_service.fetch_json", return_value=[mapping]),
        ):
            self.assertTrue(source.refresh_channels(self.now))
        self.assertIn('site_id="4"', (shared / "channels.xml").read_text())
        xml = b'''<tv><channel id="Fixture.it"/>
          <programme channel="Fixture.it" start="20990329010000 +0100" stop="20990329040000 +0200">
            <title>Sea</title><category>Documentari</category>
          </programme></tv>'''
        with patch.object(source, "_fetch_epg", side_effect=[xml, b"<broken>"]):
            self.assertTrue(source.refresh_epg(self.now))
            self.assertFalse(source.refresh_epg(self.now))
        with patch.object(source, "_fetch_epg", return_value=b"\x1f\x8b\x08\x00"):
            self.assertFalse(source.refresh_epg(self.now))
        guide = recorder.guide(now=self.now)
        self.assertEqual(guide["items"][0]["end"] - guide["items"][0]["start"], 7200)
        self.assertEqual(guide["categories"], ["Documentari"])
        self.assertEqual(len(recorder.channels()["available"]), 2)

    def test_http_media_and_playlist(self):
        recorder = Recorder(self.config, self.store)
        path = Path(self.config["storage"]["recordings_directory"]) / "fixture.mp4"
        content = b"fixture file contents"
        path.write_bytes(content)
        self.store.insert_media({
            "id": "fixture", "origin_job_id": "job", "relative_path": path.name,
            "title": "Fixture", "recorded_at": 1, "added_at": 1, "size": len(content),
        })
        server = make_server({"hosts": ["127.0.0.1"], "port": 0}, recorder)
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def request(method, path, headers=None, body=None):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request(method, path, body=body, headers=headers or {})
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        status, headers, body = request("GET", "/app.js", {"Accept-Encoding": "gzip"})
        self.assertEqual((status, headers.get("content-encoding")), (200, "gzip"))
        self.assertLess(len(body), 133720)
        self.assertIn(b"Tivu production frontend", gzip.decompress(body))
        video = "/api/media/fixture/video"
        self.assertIn("text/html", request("GET", "/")[1]["content-type"])
        status, _, body = request("GET", "/api/media?q=fixture")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"][0]["id"], "fixture")
        self.assertEqual(request("GET", video)[2], content)
        status, headers, body = request("HEAD", video)
        self.assertEqual((status, int(headers["content-length"]), body), (200, len(content), b""))
        status, headers, body = request("GET", video, {"Range": "bytes=0-6"})
        self.assertEqual((status, headers["content-range"], body), (206, f"bytes 0-6/{len(content)}", b"fixture"))
        self.assertEqual(request("GET", video, {"Range": "bytes=100-"})[0], 416)
        status, headers, body = request("GET", "/api/channels/test.us/playlist")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["content-disposition"])
        self.assertIn(b"https://example.com/fixture.ts\n", body)
        status, headers, body = request("GET", "/api/media/fixture/playlist")
        self.assertEqual((status, headers["content-type"]), (200, "audio/x-mpegurl"))
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertIn("attachment", headers["content-disposition"])
        self.assertIn(b"#EXTM3U\n", body)
        self.assertIn(b"Fixture", body)
        self.assertIn(
            f"http://127.0.0.1:{server.server_port}/api/media/fixture/video\n".encode(),
            body,
        )
        self.assertEqual(request("GET", "/api/media/missing/playlist")[0], 404)
        poster_video = Path(self.config["storage"]["recordings_directory"]) / "poster.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15",
            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(poster_video),
        ], check=True, timeout=15)
        self.store.insert_media({
            "id": "poster", "origin_job_id": "poster", "relative_path": "poster.mp4",
            "title": "Poster", "duration": 1, "recorded_at": 1, "added_at": 1,
        })
        status, _, body = request(
            "POST", "/api/media/poster/poster", {"Content-Type": "application/json"}, b"{}",
        )
        self.assertEqual(status, 200)
        self.assertIn("/api/artwork/poster?v=", json.loads(body)["poster_url"])
        self.assertEqual(request("GET", "/api/status", {"Host": "untrusted.example"})[0], 400)
        with patch.object(recorder, "discover", side_effect=AiUnavailable("AI request failed: timeout")):
            status, _, body = request(
                "POST", "/api/guide/discover",
                {"Content-Type": "application/json"}, b'{"query":"fixture"}',
            )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["error"]["code"], "ai_unavailable")
        with patch.object(recorder, "finish_recording", return_value={"ok": True, "id": "job"}) as finish:
            status, _, _ = request(
                "POST", "/api/activity/job/finish",
                {"Content-Type": "application/json"}, b"{}",
            )
        self.assertEqual(status, 200)
        finish.assert_called_once_with("job")
        self.assertEqual(request("PUT", "/api/settings", {
            "Origin": "https://untrusted.example", "Content-Type": "application/json",
        }, "{}")[0], 403)
        status, _, body = request("PUT", "/api/channels/test.us/state", {
            "Content-Type": "application/json",
        }, b'{"enabled":false}')
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["enabled"])
        self.assertEqual(request("GET", "/api/channels/test.us/playlist")[0], 404)
        status, _, body = request("PUT", "/api/channels/test.us/state", {
            "Content-Type": "application/json",
        }, b'{"enabled":true}')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["enabled"])
        self.assertEqual(request("GET", "/api/channels/test.us/playlist")[0], 200)
        self.assertEqual(request("PUT", "/api/settings", {
            "Content-Type": "text/plain",
        }, "{}")[0], 415)
        self.assertEqual(request("GET", "/assets/%2e%2e/service.js")[0], 404)
        status, _, body = request("PUT", "/api/settings", {
            "Content-Type": "application/json",
        }, '{"revision":1,"ai_api_key":"fixture-secret"}')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ai_api_key_set"])
        self.assertNotIn(b"fixture-secret", body)
        self.assertEqual(self.store.credential("ai_api_key"), "fixture-secret")
        status, _, body = request(
            "PUT", "/api/recording/paused",
            {"Content-Type": "application/json"}, b'{"paused":true}',
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["paused"])
        self.assertTrue(json.loads(request("GET", "/api/status")[2])["recording_paused"])
        status, _, body = request(
            "PUT", "/api/recording/paused",
            {"Content-Type": "application/json"}, b'{"paused":false}',
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["paused"])

    def test_previous_database_is_rejected(self):
        database = Path(self.config["storage"]["database"]).with_name("previous.sqlite")
        with closing(sqlite3.connect(database)) as old:
            old.execute("CREATE TABLE recordings (name TEXT)")
            old.execute("INSERT INTO recordings VALUES ('Old recording')")
            old.commit()
        original = database.read_bytes()

        with self.assertRaisesRegex(RuntimeError, "Use a new data directory"):
            Store(database)
        self.assertEqual(database.read_bytes(), original)
        self.assertEqual(list(database.parent.glob("previous*")), [database])

    def test_incompatible_schema_version_is_rejected(self):
        database = Path(self.config["storage"]["database"]).with_name("old-schema.sqlite")
        with closing(sqlite3.connect(database)) as old:
            old.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            old.execute("CREATE TABLE settings(id INTEGER PRIMARY KEY)")
            old.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY)")
            old.execute("CREATE TABLE media(id TEXT PRIMARY KEY)")
            old.execute("INSERT INTO meta VALUES('schema_version','6')")
            old.commit()
        original = database.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "Use a new data directory"):
            Store(database)
        self.assertEqual(database.read_bytes(), original)

    def test_existing_files_are_not_imported(self):
        recordings = Path(self.config["storage"]["recordings_directory"])
        recordings.mkdir(parents=True)
        original = recordings / "previous.mkv"
        original.write_bytes(b"old media")
        recorder = Recorder(self.config)
        self.assertEqual(recorder.list_media()["total"], 0)
        self.assertEqual(list(recordings.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"old media")

    def test_activity_expires_at_boundary(self):
        self.store.create_job({
            "id": "finished", "title": "Fixture", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": 10, "end": 20, "broadcast_start": 10, "broadcast_end": 20,
            "stage": "failed", "created": 10, "updated": 20, "outcome": 20,
        })
        self.assertEqual(self.store.prune_activity(19 + ACTIVITY_RETENTION_SECONDS), [])
        self.assertEqual(len(self.store.prune_activity(20 + ACTIVITY_RETENTION_SECONDS)), 1)

    def test_activity_active_first_then_recent_outcome(self):
        recorder = Recorder(self.config, self.store)
        self.store.create_job({
            "id": "old-active", "title": "Active", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": 100, "end": 200, "broadcast_start": 100, "broadcast_end": 200,
            "stage": "recording", "created": 100, "updated": 300, "started": 300,
        })
        for identifier, created, outcome in (
            ("older-done", 200, 200), ("newer-done", 250, 250),
        ):
            self.store.create_job({
                "id": identifier, "title": identifier, "channel_id": "test.us",
                "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
                "start": created, "end": created + 60,
                "broadcast_start": created, "broadcast_end": created + 60,
                "stage": "ready", "created": created, "updated": outcome, "outcome": outcome,
            })
        jobs = recorder.activity(now=1000)["jobs"]
        self.assertEqual([row["id"] for row in jobs], ["old-active", "newer-done", "older-done"])

    def test_late_jobs_are_missed_when_start_passed(self):
        recorder = Recorder(self.config, self.store)
        start = self.now + 10
        self.store.create_job({
            "id": "late", "title": "Late", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": start, "end": start + 60, "broadcast_start": start,
            "broadcast_end": start + 60, "stage": "scheduled",
            "created": self.now, "updated": self.now,
        })
        with patch.object(recorder._captures, "start") as start_capture:
            recorder._launch_due(start + 6)
            start_capture.assert_not_called()
        self.assertEqual(self.store.job("late")["stage"], "failed")
        self.assertIn("missed", self.store.job("late")["error"].lower())

    def test_scheduled_job_started_before_restart_is_missed(self):
        start = self.now - 10
        self.store.create_job({
            "id": "restart-late", "title": "Restart", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": start, "end": start + 120, "broadcast_start": start,
            "broadcast_end": start + 120, "stage": "scheduled",
            "created": start, "updated": start,
        })
        recorder = Recorder(self.config, self.store)
        with patch.object(recorder._captures, "start") as start_capture:
            recorder._launch_due(self.now)
            start_capture.assert_not_called()
        self.assertEqual(self.store.job("restart-late")["stage"], "failed")
        self.assertIn("missed", self.store.job("restart-late")["error"].lower())

    def test_due_job_without_recorder_slot_is_missed(self):
        recorder = Recorder(self.config, self.store)
        self.store.save_settings_fields({"max_parallel": 1}, self.now)
        start = self.now + 10
        self.store.create_job({
            "id": "blocked", "title": "Blocked", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": start, "end": start + 60, "broadcast_start": start,
            "broadcast_end": start + 60, "stage": "scheduled",
            "created": self.now, "updated": self.now,
        })
        recorder._active_captures["busy"] = {"capture": object(), "end": start + 60}
        with patch.object(recorder._captures, "start") as start_capture:
            recorder._launch_due(start)
            start_capture.assert_not_called()
        self.assertEqual(self.store.job("blocked")["stage"], "failed")
        self.assertIn("missed", self.store.job("blocked")["error"].lower())

    def test_due_job_with_slot_launches(self):
        recorder = Recorder(self.config, self.store)
        start = self.now + 10
        self.store.create_job({
            "id": "on-time", "title": "On time", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": start, "end": start + 60, "broadcast_start": start,
            "broadcast_end": start + 60, "stage": "scheduled",
            "created": self.now, "updated": self.now,
        })

        class FakeCapture:
            def stop(self, reason):
                pass

        with patch.object(recorder._captures, "start", return_value=FakeCapture()) as start_capture:
            recorder._launch_due(start)
            start_capture.assert_called_once()
        self.assertEqual(self.store.job("on-time")["stage"], "recording")

    def test_capture_retry_keeps_job_active(self):
        recorder = Recorder(self.config, self.store)
        job_id = "retry-job"
        self.store.create_job({
            "id": job_id, "title": "Retry", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": self.now - 10, "end": self.now + 60, "broadcast_start": self.now - 10,
            "broadcast_end": self.now + 50, "stage": "recording",
            "started": self.now - 10, "created": self.now - 10, "updated": self.now - 10,
        })

        class FailCapture:
            reason = None

            def poll(self):
                return 1

            def stop(self, reason):
                pass

        class OkCapture:
            reason = None

            def stop(self, reason):
                pass

        recorder._active_captures[job_id] = {
            "capture": FailCapture(), "end": self.now + 60,
        }
        with patch.object(recorder._captures, "start", return_value=OkCapture()) as start:
            recorder._poll_captures(self.now)
            start.assert_called_once()
        self.assertIn(job_id, recorder._active_captures)
        self.assertIsInstance(recorder._active_captures[job_id]["capture"], OkCapture)
        self.assertEqual(self.store.job(job_id)["attempts"], 1)

    def test_failed_capture_at_window_end_reports_capture_error(self):
        recorder = Recorder(self.config, self.store)
        job_id = "end-fail"
        self.store.create_job({
            "id": job_id, "title": "Retry", "channel_id": "test.us",
            "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
            "start": self.now - 70, "end": self.now - 1, "broadcast_start": self.now - 70,
            "broadcast_end": self.now - 11, "stage": "recording",
            "started": self.now - 70, "created": self.now - 70, "updated": self.now - 70,
        })

        class FailCapture:
            reason = None

            def poll(self):
                return 1

            def stop(self, reason):
                self.reason = reason

            def complete(self):
                raise FileNotFoundError("missing capture")

        recorder._active_captures[job_id] = {
            "capture": FailCapture(), "end": self.now - 1,
        }
        recorder._poll_captures(self.now)
        job = self.store.job(job_id)
        self.assertEqual(job["stage"], "failed")
        self.assertEqual(job["error"], "Capture failed (code 1)")

    def test_home_collections_sorted_by_added_at(self):
        recorder = Recorder(self.config, self.store)
        for identifier, title, added in (
            ("m-z", "Zulu", 300), ("m-a", "alpha", 100), ("m-b", "Bravo", 200),
        ):
            self.store.insert_media({
                "id": identifier, "origin_job_id": identifier,
                "relative_path": identifier + ".mp4", "title": title,
                "genres": ["Drama"],
                "recorded_at": added, "added_at": added,
                "favorite": 1, "resume_position": 5,
                "series_key": "series-" + identifier, "series_title": title,
            })
        expected_added = ["Zulu", "Bravo", "alpha"]
        expected_continue = ["alpha", "Bravo", "Zulu"]
        home = recorder.library_home(now=self.now)
        rows = {row["key"]: row for row in home["rows"]}
        self.assertNotIn("recent", rows)
        self.assertNotIn("recent", home["counts"])
        self.assertNotIn("recent", home["collections"])
        for key in ("favorites", "series", "genre:Drama"):
            self.assertEqual(
                [row["title"] for row in rows[key]["items"]], expected_added, key,
            )
        self.assertEqual(
            [row["title"] for row in rows["continue"]["items"]], expected_continue,
        )
        for collection in ("favorites",):
            titles = [
                row["title"] for row in recorder.list_media(
                    collection=collection, now=self.now,
                )["items"]
            ]
            self.assertEqual(titles, expected_added, collection)
        continue_titles = [
            row["title"] for row in recorder.list_media(
                collection="continue", now=self.now,
            )["items"]
        ]
        self.assertEqual(continue_titles, expected_continue)
        genre_titles = [
            row["title"] for row in recorder.list_media(genre="Drama", now=self.now)["items"]
        ]
        self.assertEqual(genre_titles, expected_added)
        series_titles = [
            row["title"] for row in recorder.series_list(now=self.now)["items"]
        ]
        self.assertEqual(series_titles, expected_added)
        search_titles = [
            row["title"] for row in recorder.list_media(q="a", now=self.now)["items"]
        ]
        self.assertEqual(search_titles, ["alpha", "Bravo", "Zulu"])
        with self.assertRaises(ValueError):
            recorder.list_media(collection="recent", now=self.now)

    def test_continue_watching_sorted_by_last_progress(self):
        recorder = Recorder(self.config, self.store)
        for identifier, title, added in (
            ("m-z", "Zulu", 100), ("m-a", "alpha", 200), ("m-b", "Bravo", 300),
        ):
            self.store.insert_media({
                "id": identifier, "origin_job_id": identifier,
                "relative_path": identifier + ".mp4", "title": title,
                "duration": 100, "recorded_at": added, "added_at": added,
            })
        recorder.update_progress("m-a", 10, now=self.now + 1)
        recorder.update_progress("m-b", 10, now=self.now + 2)
        recorder.update_progress("m-z", 10, now=self.now + 3)
        expected = ["Zulu", "Bravo", "alpha"]
        home = recorder.library_home(now=self.now + 5)
        rows = {row["key"]: row for row in home["rows"]}
        self.assertEqual([row["title"] for row in rows["continue"]["items"]], expected)
        items = recorder.list_media(collection="continue", now=self.now + 5)["items"]
        self.assertEqual([row["title"] for row in items], expected)

    def test_only_capture_and_encoding_can_stop(self):
        recorder = Recorder(self.config, self.store)
        for stage in ("recording", "encoding", "verifying", "enriching"):
            self.store.create_job({
                "id": stage, "title": stage, "channel_id": "test.us", "channel_name": "Fixture",
                "stream_url": "https://example.com/fixture.ts", "start": self.now,
                "end": self.now + 60, "broadcast_start": self.now,
                "broadcast_end": self.now + 60, "stage": stage,
                "created": self.now, "updated": self.now,
            })
        for stage in ("recording", "encoding"):
            self.assertIn("stopped by user", recorder.stop_job(stage, self.now)["error"])
        jobs = {job["id"]: job for job in recorder.activity(self.now)["jobs"]}
        self.assertEqual(jobs["recording"]["label"], "Failed")
        self.assertEqual(jobs["encoding"]["label"], "Failed")
        self.assertFalse(jobs["verifying"]["can_stop"])
        self.assertFalse(jobs["verifying"]["can_finish"])
        self.assertEqual(jobs["enriching"]["label"], "Finalizing")
        self.assertEqual(recorder.list_media()["total"], 0)

    def test_finish_recording_sends_capture_to_pipeline(self):
        recorder = Recorder(self.config, self.store)
        job_id = "finish-me"
        for identifier, stage in ((job_id, "recording"), ("encoding-job", "encoding")):
            self.store.create_job({
                "id": identifier, "title": "Fixture", "channel_id": "test.us",
                "channel_name": "Fixture", "stream_url": "https://example.com/fixture.ts",
                "start": self.now, "end": self.now + 60,
                "broadcast_start": self.now, "broadcast_end": self.now + 60,
                "stage": stage, "created": self.now, "updated": self.now,
            })

        class FakeCapture:
            def __init__(self):
                self.reason = None

            def stop(self, reason):
                self.reason = reason

        capture = FakeCapture()
        recorder._active_captures[job_id] = {"capture": capture, "end": self.now + 60}
        result = recorder.finish_recording(job_id, now=self.now)
        self.assertEqual(capture.reason, "completed")
        self.assertEqual(result["stage"], "recording")
        self.assertFalse(self.store.job(job_id)["stopped"])
        jobs = {row["id"]: row for row in recorder.activity(self.now)["jobs"]}
        self.assertTrue(jobs[job_id]["can_finish"])
        self.assertFalse(jobs["encoding-job"]["can_finish"])
        with self.assertRaises(Conflict):
            recorder.finish_recording("encoding-job", now=self.now)

    def test_retention_protects_playback_and_favorites(self):
        recorder = Recorder(self.config, self.store)
        recordings = Path(self.config["storage"]["recordings_directory"])
        self.store.save_settings_fields({"storage_cap_bytes": 100}, self.now)
        self.config["storage"]["reserve_free_gb"] = 0
        for index, size in enumerate((30, 30, 10, 20)):
            name = f"media-{index}"
            path = recordings / (name + ".mp4")
            path.write_bytes(bytes(size))
            self.store.insert_media({
                "id": name, "origin_job_id": name, "relative_path": path.name,
                "title": name, "size": size, "recorded_at": index + 1, "added_at": index + 1,
            })
        favorite = recorder.set_favorite("media-0", Toggle.ON, self.now)
        self.assertTrue(favorite["favorite"])
        self.assertNotIn("favorite_until", favorite)
        recorder.begin_playback("media-1")
        try:
            status = recorder.maintain(self.now)
        finally:
            recorder.end_playback("media-1")
        self.assertEqual(status["storage"]["used_bytes"], 60)
        self.assertEqual({row["id"] for row in recorder.list_media()["items"]}, {"media-0", "media-1"})
        future = self.now + 10 * 365 * 24 * 60 * 60
        restarted = Recorder(self.config)
        self.assertTrue(restarted.get_media("media-0", future)["favorite"])
        self.assertIn("media-0", {row["id"] for row in restarted.list_media(collection="favorites", now=future)["items"]})
        removed = restarted.set_favorite("media-0", Toggle.OFF, future)
        self.assertFalse(removed["favorite"])

    def test_curation_keeps_all_confident_batch_proposals(self):
        class FakeLlm:
            def __init__(self):
                self.messages = []

            def available(self):
                return True

            def generate(self, messages, _schema, _name):
                self.messages = messages
                return {
                    "interest": [{"id": index, "genre": "Drama"} for index in range(1, 31)],
                }

        llm = FakeLlm()
        programmes = [{
            "id": f"p-{index}", "title": f"Show {index}",
            "start": self.now + 60 + index, "end": self.now + 120 + index,
        } for index in range(30)]
        interest = Curator(llm).select(
            "drama", programmes, now=self.now, max_candidates=3000,
        )
        self.assertEqual(len(interest), 30)
        system = llm.messages[0]["content"]
        self.assertIn("confident", system)
        self.assertNotIn("At most", system)

    def test_curation_validates_before_replacing_jobs(self):
        recorder = Recorder(self.config, self.store)
        start = self.now + 600
        self.store.replace_programmes([
            {"id": identifier, "title": title, "channel_id": "test.us", "start": start, "end": start + 60}
            for identifier, title in [("manual", "Daily news"), ("sea", "Sea"), ("mountains", "Mountains")]
        ], self.now)
        manual_id = recorder.schedule("manual", now=self.now)["id"]
        recorder.save_settings({
            "revision": 1, "auto_record": True, "query": "Nature",
            "ai_endpoint": "https://example.com/v1", "ai_model": "fixture",
        })
        with patch("tivu.llm.LlmClient.generate", return_value={
            "interest": [
                {"id": 3, "genre": "NotAGenre"},
                {"id": 999, "genre": "Drama"},
                {"id": 2, "genre": "Comedy"},
            ],
        }) as generate:
            self.assertEqual(recorder.run_curation(self.now)["scheduled"], 2)
        messages, schema, _ = generate.call_args.args
        self.assertIn('[3,"Sea"', messages[1]["content"])
        self.assertEqual(schema["properties"]["interest"]["items"]["properties"]["id"]["type"], "integer")
        self.assertEqual(
            schema["properties"]["interest"]["items"]["properties"]["genre"]["enum"],
            list(GENRES),
        )
        snapshots = {job["programme_id"]: job["snapshot"] for job in self.store.jobs()}
        self.assertEqual(snapshots["sea"]["ai_genre"], "Other")
        self.assertEqual(snapshots["mountains"]["ai_genre"], "Comedy")
        original = self.store.jobs()
        with patch("tivu.llm.LlmClient.generate", return_value={"ids": [3, 999]}):
            self.assertEqual(recorder.discover("Sea", self.now)["items"][0]["id"], "sea")
        with patch("tivu.llm.LlmClient.generate", return_value={"interest": [{"id": 999, "genre": "Drama"}]}):
            self.assertTrue(recorder.run_curation(self.now)["skipped"])
        ai_status = recorder.status(self.now)["ai"]
        self.assertEqual(ai_status["curation_state"], "error")
        self.assertIn("unknown programme", ai_status["curation_error"])
        self.assertEqual(self.store.jobs(), original)
        recorder.save_settings({"revision": 2, "auto_record": False})
        ai_status = recorder.status(self.now)["ai"]
        self.assertEqual(ai_status["curation_state"], "off")
        self.assertEqual(ai_status["curation_error"], "")
        self.assertEqual([job["id"] for job in self.store.jobs()], [manual_id])

    def test_auto_record_requires_complete_ai_setup(self):
        recorder = Recorder(self.config, self.store)
        settings = recorder.get_settings()
        revision = settings["revision"]
        payloads = (
            {"revision": revision, "auto_record": True},
            {
                "revision": revision, "auto_record": True, "query": "Nature",
            },
            {
                "revision": revision, "auto_record": True, "query": "Nature",
                "ai_model": "fixture", "ai_endpoint": "https://api.openai.com/v1",
            },
        )
        messages = (
            "persistent preference",
            "AI model",
            "AI credential",
        )
        for payload, message in zip(payloads, messages):
            with self.assertRaisesRegex(ValueError, message):
                recorder.save_settings(payload)
        self.assertEqual(recorder.get_settings()["revision"], revision)
        self.assertFalse(recorder.get_settings()["auto_record"])
        saved = recorder.save_settings({
            "revision": revision, "auto_record": True, "query": "Nature",
            "ai_model": "fixture", "ai_endpoint": "https://api.openai.com/v1",
            "ai_api_key": "fixture-key",
        })
        self.assertTrue(saved["auto_record"])
        self.assertEqual(saved["query"], "Nature")

    def test_curation_status_tracks_activity_and_errors(self):
        from tivu.curation import Curator

        recorder = Recorder(self.config, self.store)
        start = self.now + 600
        self.store.replace_programmes([{
            "id": "sea", "title": "Sea", "channel_id": "test.us",
            "start": start, "end": start + 60,
        }], self.now)
        initial = recorder.status(self.now)["ai"]
        self.assertEqual(initial["curation_state"], "off")
        self.assertNotIn("configured", initial)
        self.assertNotIn("available", initial)

        recorder.save_settings({
            "revision": 1, "auto_record": True, "query": "Nature",
            "ai_endpoint": "https://example.com/v1", "ai_model": "fixture",
        })
        self.assertEqual(recorder.status(self.now)["ai"]["curation_state"], "waiting")

        observed = []
        original = Curator.select

        def fail_select(curator_self, *args, **kwargs):
            observed.append(recorder.status(self.now)["ai"]["curation_state"])
            raise RuntimeError("provider exploded")

        with patch.object(Curator, "select", fail_select):
            self.assertTrue(recorder.run_curation(self.now)["skipped"])
        self.assertEqual(observed, ["running"])
        failed = Recorder(self.config, self.store).status(self.now)["ai"]
        self.assertEqual(failed["curation_state"], "error")
        self.assertEqual(failed["curation_error"], "provider exploded")

        with patch.object(Curator, "select", return_value=[]):
            self.assertEqual(recorder.run_curation(self.now)["scheduled"], 0)
        succeeded = recorder.status(self.now)["ai"]
        self.assertEqual(succeeded["curation_state"], "success")
        self.assertEqual(succeeded["curation_last_success"], self.now)
        self.assertEqual(succeeded["curation_error"], "")
        self.assertEqual(Curator.select, original)

    def test_opencode_go_session_header(self):
        from tivu.llm import LlmClient

        response = json.dumps({
            "choices": [{"message": {"content": "{\"ids\":[1]}"}, "finish_reason": "stop"}],
        }).encode()
        client = LlmClient("https://opencode.ai/inference/go/v1", "fixture", "fixture-key")
        with patch("tivu.llm.fetch_url", return_value=(object(), response)) as fetch:
            client.generate([{"role": "user", "content": "fixture"}], {"type": "object"})
            client.generate([{"role": "user", "content": "fixture"}], {"type": "object"})
        headers = [call.kwargs["headers"] for call in fetch.call_args_list]
        session = headers[0].get("x-opencode-session")
        self.assertTrue(session)
        self.assertEqual(headers[1].get("x-opencode-session"), session)
        standard = LlmClient("https://example.com/v1", "fixture", "fixture-key")
        with patch("tivu.llm.fetch_url", return_value=(object(), response)) as fetch:
            standard.generate([{"role": "user", "content": "fixture"}], {"type": "object"})
        self.assertNotIn("x-opencode-session", fetch.call_args.kwargs["headers"])

    def test_ai_reports_provider_error_message(self):
        from tivu.llm import LlmClient, LlmError

        class ProviderHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.dumps({
                    "error": {"message": "Model fixture isn't included in OpenCode Go"},
                }).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = LlmClient(
            f"http://127.0.0.1:{server.server_port}/v1",
            "fixture", "fixture-key",
        )
        with self.assertRaisesRegex(LlmError, "Model fixture isn't included"):
            client.generate([{"role": "user", "content": "fixture"}], {"type": "object"})

    def test_ai_retries_transient_provider_failure(self):
        from tivu.llm import LlmClient
        from tivu.safe_http import FetchError

        client = LlmClient("https://example.com/v1", "fixture", "fixture-key")
        response = json.dumps({"choices": [{"message": {"content": "{\"ids\":[1]}"}, "finish_reason": "stop"}]}).encode()
        with (
            patch("tivu.llm.fetch_url", side_effect=[
                FetchError("Upstream request failed (HTTP 503)"), (object(), response),
            ]) as fetch,
            patch("tivu.llm.time.sleep"),
        ):
            result = client.generate([{"role": "user", "content": "fixture"}], {"type": "object"})
        self.assertEqual(result, {"ids": [1]})
        self.assertEqual(fetch.call_count, 2)

    def test_poster_frame_is_portrait(self):
        artwork = Artwork(self.config["storage"]["artwork_directory"])
        source = Path(self.config["storage"]["staging_directory"]) / "frame-fixture.mp4"
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15",
            "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
        ], check=True, timeout=15)
        relative = artwork.frame(source, "poster-test")
        self.assertTrue(relative.endswith(".webp"))
        path = artwork.resolve(relative)
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path),
        ], capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "600,900")

    def test_artwork_logo_is_resized_webp(self):
        artwork = Artwork(self.config["storage"]["artwork_directory"])
        source = Path(self.config["storage"]["staging_directory"]) / "logo.png"
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=800x600",
            "-frames:v", "1", str(source),
        ], check=True, timeout=15)
        with patch("tivu.artwork.fetch_image", return_value=(source.read_bytes(), ".png")):
            relative = artwork.fetch_logo("https://example.com/logo.png")
        self.assertTrue(relative.endswith(".webp"))
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0",
            str(artwork.resolve(relative)),
        ], capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "240,180")

    def test_regenerate_poster_replaces_previous(self):
        recorder = Recorder(self.config, self.store)
        recordings = Path(self.config["storage"]["recordings_directory"])
        recordings.mkdir(parents=True, exist_ok=True)
        video = recordings / "poster.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15",
            "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
        ], check=True, timeout=15)
        root = Path(self.config["storage"]["artwork_directory"])
        posters = root / "posters"
        posters.mkdir(parents=True, exist_ok=True)
        old = posters / "old.webp"
        old.write_bytes(b"old")
        self.store.insert_media({
            "id": "m-poster", "origin_job_id": "poster-job", "relative_path": "poster.mp4",
            "title": "Poster", "duration": 2, "poster_path": "posters/old.webp",
            "recorded_at": 1, "added_at": 1,
        })
        first = recorder.regenerate_poster("m-poster", self.now)
        first_path = self.store.media("m-poster")["poster_path"]
        self.assertFalse(old.exists())
        self.assertTrue((root / first_path).is_file())
        self.assertIn("?v=", first["poster_url"])
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0",
            str(root / first_path),
        ], capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "600,900")
        second = recorder.regenerate_poster("m-poster", self.now + 1)
        second_path = self.store.media("m-poster")["poster_path"]
        self.assertEqual(first_path, second_path)
        self.assertNotEqual(first["poster_url"], second["poster_url"])
        self.assertTrue((root / second_path).is_file())
        self.assertEqual(second_path, f"posters/frame-{hashlib.sha1(b'm-poster').hexdigest()[:16]}.webp")

    def test_poster_frame_uses_middle_timestamp(self):
        artwork = Artwork(self.config["storage"]["artwork_directory"])
        source = Path(self.config["storage"]["staging_directory"]) / "middle-fixture.mp4"
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=red:s=320x240:r=15:d=4",
            "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=15:d=3",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
        ], check=True, timeout=15)
        relative = artwork.frame(source, "middle-test")
        pixel = subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(artwork.resolve(relative)),
            "-vf", "crop=2:2:300:450,scale=1:1,format=rgb24", "-frames:v", "1",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ], capture_output=True, check=True).stdout
        self.assertGreater(pixel[0], pixel[2] + 80)

    def test_encoder_templates_disable_filter_reinit(self):
        for variant in EncoderVariant:
            args = encoder_args(variant)
            self.assertIn("-reinit_filter", args)
            self.assertEqual(args[args.index("-reinit_filter") + 1], "0")

    def test_vaapi_encoder_decodes_in_hardware(self):
        args = encoder_args(EncoderVariant.VAAPI)
        self.assertEqual(args[args.index("-hwaccel") + 1], "vaapi")
        self.assertEqual(args[args.index("-hwaccel_output_format") + 1], "vaapi")
        self.assertIn("scale_vaapi=format=nv12", args)

    def test_vaapi_encoding_survives_resolution_change(self):
        try:
            check_encoder(EncoderVariant.VAAPI)
        except RuntimeError:
            self.skipTest("VAAPI unavailable")
        staging = Path(self.config["storage"]["staging_directory"])
        staging.mkdir(parents=True, exist_ok=True)
        parts = []
        for name, size in (("first", "1280x720"), ("second", "1216x684")):
            part = staging / f"{name}.mkv"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=10",
                "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(part),
            ], check=True, timeout=15)
            parts.append(part)
        listing = staging / "concat.txt"
        listing.write_text("".join(f"file '{part}'\n" for part in parts))
        source = staging / "switch.mkv"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "concat", "-safe", "0",
            "-i", str(listing), "-c", "copy", str(source),
        ], check=True, timeout=15)
        output = staging / "switch.mp4"
        run = EncodingRun(source, output, 2.0, EncoderVariant.VAAPI)
        run.start()
        try:
            deadline = time.monotonic() + 15
            result = None
            while result is None and time.monotonic() < deadline:
                result = run.poll()
                if result is None:
                    time.sleep(0.05)
            self.assertIs(result, True, run.validation_error())
        finally:
            run.stop()
            run.cleanup()

    def test_capture_maps_hls_streams_by_type_and_merges_pmt_versions(self):
        from tivu.capture_driver import Capture

        class FakeProbe:
            def __init__(self, url):
                self.stopped = False

            def poll(self):
                return {
                    "format": {"format_name": "mpegts"},
                    "streams": [
                        {"index": 0, "codec_type": "audio", "codec_name": "aac"},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                        {"index": 2, "codec_type": "video", "width": 640, "height": 360},
                        {"index": 3, "codec_type": "audio", "codec_name": "aac"},
                        {"index": 4, "codec_type": "video", "width": 1280, "height": 720},
                    ],
                }

            def stop(self):
                self.stopped = True

        class FakeProcess:
            def __init__(self, command, **kwargs):
                self.command = command

            def poll(self):
                return None

        staging = Path(self.config["storage"]["staging_directory"])
        staging.mkdir(parents=True, exist_ok=True)
        capture = None
        with patch("tivu.capture_driver.MediaProbe", FakeProbe), patch(
            "tivu.capture_driver.subprocess.Popen", FakeProcess,
        ):
            capture = Capture(staging / "probe.mkv", "https://example.com/live.ts",
                              {"id": "probe", "end": time.time() + 60})
            self.assertIsNone(capture.poll())
            command = capture._process.command
            capture._hls = True
            capture._start(1, 0)
            hls_command = capture._process.command
        maps = [command[i + 1] for i, part in enumerate(command) if part == "-map"]
        self.assertEqual(maps, ["0:v:1", "0:a:0"])
        self.assertIn("-seg_format_options", hls_command)
        self.assertIn("merge_pmt_versions=1", hls_command)

    def test_finalization_uses_ai_genre_or_other(self):
        recorder = Recorder(self.config, self.store)
        staging = Path(self.config["storage"]["staging_directory"])
        source = staging / "sample.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=10",
            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(source),
        ], check=True, timeout=15)
        for name, ai_genre, expected in (
            ("valid", "Documentary", "Documentary"),
            ("invalid", "NotAGenre", "Other"),
        ):
            job_id = "j-" + name
            filename = f"{job_id}.mp4"
            shutil.copyfile(source, staging / filename)
            self.store.create_job({
                "id": job_id, "programme_id": "p-" + name, "title": "Fixture " + name,
                "channel_id": "test.us", "channel_name": "Fixture",
                "stream_url": "https://example.com/fixture.ts",
                "start": self.now, "end": self.now + 60,
                "broadcast_start": self.now, "broadcast_end": self.now + 60,
                "stage": "enriching", "temp_path": filename,
                "snapshot": {
                    "title": "Fixture " + name, "channel_id": "test.us",
                    "channel_name": "Fixture", "ai_genre": ai_genre,
                    "broadcast_start": self.now, "broadcast_end": self.now + 60,
                },
                "created": self.now, "updated": self.now,
            })
            recorder._enrich_job(self.store.job(job_id))
            media = self.store.media_by_job(job_id)
            self.assertIsNotNone(media)
            self.assertEqual(media["genres"], [expected])
        source.unlink(missing_ok=True)

    def test_artwork_rejects_internal_symlink(self):
        artwork = Artwork(self.config["storage"]["artwork_directory"])
        posters = Path(self.config["storage"]["artwork_directory"]) / "posters"
        posters.mkdir(parents=True, exist_ok=True)
        target = posters / "real.svg"
        target.write_text("<svg/>", encoding="utf-8")
        link = posters / "link.svg"
        os.symlink(target.name, link)
        self.assertIsNone(artwork.resolve("posters/link.svg"))

    def test_curation_batch_ids_are_local_per_batch(self):
        import json

        from tivu.curation import _ROW_FIELDS, _batches

        rows = [
            {"id": f"p-{index}", "title": f"Show {index}", **{
                field: "" for field in _ROW_FIELDS[1:] if field != "title"
            }}
            for index in range(4)
        ]
        with patch("tivu.curation._BATCH_BYTES", 220):
            batches = list(_batches(rows))
        self.assertGreaterEqual(len(batches), 2)
        for guide, allowed in batches:
            lines = guide.splitlines()
            self.assertEqual(json.loads(lines[0]), list(_ROW_FIELDS))
            ids = [json.loads(line)[0] for line in lines[1:]]
            self.assertEqual(ids, list(range(1, len(ids) + 1)))
            self.assertEqual(sorted(allowed), list(range(1, len(ids) + 1)))

    def test_guide_search_folds_accents_and_skips_disabled_categories(self):
        recorder = Recorder(self.config, self.store)
        self.store.save_channels([
            {"id": "test.us", "name": "Fixture", "country": "US",
             "streams": ["https://example.com/fixture.ts"], "state": "enabled"},
            {"id": "off.us", "name": "Off", "country": "US",
             "streams": ["https://example.com/off.ts"], "state": "disabled"},
        ], self.now)
        start = self.now + 60
        self.store.replace_programmes([
            {"id": "accent", "title": "Émission spéciale", "channel_id": "test.us",
             "start": start, "end": start + 60, "categories": ["Documentari"]},
            {"id": "off", "title": "Hidden", "channel_id": "off.us",
             "start": start, "end": start + 60, "categories": ["DisabledCat"]},
        ], self.now)
        guide = recorder.guide(q="emission", now=self.now)
        self.assertEqual([item["id"] for item in guide["items"]], ["accent"])
        self.assertEqual(guide["categories"], ["Documentari"])

    def test_fallback_publication_and_restart(self):
        recorder = Recorder(self.config, self.store)
        staging = Path(self.config["storage"]["staging_directory"])
        stream_dir = staging.parent / "fixture-stream"
        stream_dir.mkdir()
        source = stream_dir / "fixture.ts"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15",
            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
            "-c:v", "mpeg2video", "-c:a", "mp2", str(source),
        ], check=True, timeout=15)

        class FixtureHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=stream_dir, **kwargs)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.store.save_channels([{
            "id": "test.us", "name": "Fixture", "country": "US",
            "streams": [f"http://127.0.0.1:{server.server_port}/{source.name}"],
        }], self.now)
        start = time.time() + 1
        self.store.replace_programmes([{
            "id": "fixture", "title": "Sea", "channel_id": "test.us",
            "start": start, "end": start + 60,
            "categories": ["Documentary"], "description": "A sea documentary.",
        }], self.now)
        job = recorder.schedule("fixture", now=self.now)["id"]
        with (
            patch.dict(os.environ, {"TIVU_AI_API_KEY": ""}),
            patch.object(SourceService, "refresh_channels", return_value=False),
            patch.object(SourceService, "refresh_epg", return_value=False),
            self.assertLogs("tivu.recorder", level="INFO") as logs,
        ):
            recorder.start_workers()
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    row = self.store.job(job)
                    if row["stage"] in ("ready", "failed"):
                        break
                    time.sleep(0.1)
                self.assertEqual(row["stage"], "ready", row["error"])
            finally:
                recorder.stop()
                recorder.join()
        output = "\n".join(logs.output)
        for stage in ("Recording:", "Verifying:", "Encoding:", "Finalizing:", "Finished:"):
            self.assertIn(stage, output)
        restarted = Recorder(self.config)
        items = restarted.list_media()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["genres"], ["Other"])
        self.assertEqual(items[0]["synopsis"], "A sea documentary.")
        self.assertNotIn("director", items[0])
        self.assertNotIn("cast", items[0])
        self.assertNotIn("provider_status", items[0])
        self.assertEqual(items[0]["audio_codec"], "aac")
