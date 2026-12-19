import io
import json
import signal
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import closing
from http import HTTPStatus
from pathlib import Path
from unittest.mock import Mock, patch

from guide_data import _EPG, _PLAYLIST

from tivu import recorder
from tivu.configuration import load_config
from tivu.domain import (
    BYTES_PER_GB,
    DEFAULT_MAX_GB,
    ChannelState,
    Source,
    Status,
)
from tivu.library_driver import StorageDriver
from tivu.recorder import Recorder
from tivu.source_driver import SourceReader
from tivu.sources import parse_channels, parse_epg
from tivu.storage import Store
from tivu.webserver import make_server

_ROOT = Path(recorder.__file__).resolve().parent
_FUTURE_START_SECONDS = 60
_FUTURE_END_SECONDS = 120
_WAIT_TIMEOUT_SECONDS = 5
_WAIT_POLL_SECONDS = 0.02
_JOIN_TIMEOUT_SECONDS = 15
_STREAM_URL = "https://example.com/live"
_JSON_TYPE = "application/json"


class _FakeProcess:
    def __init__(self):
        self.stdin = io.BytesIO()
        self._code = None

    def poll(self):
        if self.stdin.getvalue():
            self._code = 0

        return self._code

    def kill(self):
        self._code = -signal.SIGKILL


class RecorderTests(unittest.TestCase):
    def test_patterns_disable(self):
        self._config["sources"]["disable_channels"] = ["*sKy*"]

        with patch.object(self._reader, "fetch", return_value=_PLAYLIST.encode()):
            self._recorder._guide.refresh(Source.CHANNELS)

        channels = self._recorder.state()["channels"]
        self.assertEqual(
            [(row["name"], row["state"]) for row in channels],
            [
                ("Channel One HD", ChannelState.ENABLED),
                ("Sky Cinema", ChannelState.DISABLED),
            ],
        )

        self._recorder.set_channel_state({
            "channel": "Sky Cinema", "state": ChannelState.ENABLED,
        })
        self.assertEqual(self._store.channels()[1]["state"], ChannelState.ENABLED)

    def test_patterns_disable_all(self):
        self._config["sources"]["disable_channels"] = ["*"]

        with patch.object(self._reader, "fetch", return_value=_PLAYLIST.encode()):
            self._recorder._guide.refresh(Source.CHANNELS)

        channels = self._recorder.state()["channels"]
        self.assertEqual(len(channels), 2)
        self.assertTrue(all(row["state"] == ChannelState.DISABLED for row in channels))

    def test_log_ai_startup(self):
        for available, status in ((False, "disabled"), (True, "enabled")):
            with self.subTest(status=status), patch("tivu.recorder.LlmDriver") as driver:
                driver.return_value.available.return_value = available

                with self.assertLogs("tivu", level="INFO") as logs:
                    Recorder(self._config, store=self._store)

                self.assertEqual(logs.output, [f"INFO:tivu.recorder:AI service: {status}"])

    def test_channel_disable_enable(self):
        channels = parse_channels(_PLAYLIST)
        programmes = parse_epg(_EPG, channels, time.time())
        self._store.save_source(Source.CHANNELS, channels, programmes, time.time(), self._padding())
        name = channels[0]["name"]
        self._recorder.set_channel_state({"channel": name, "state": ChannelState.DISABLED})
        state = self._recorder.state()
        self.assertEqual(state["channels"][0]["state"], ChannelState.DISABLED)
        self.assertEqual(state["channels"][1]["state"], ChannelState.ENABLED)
        self.assertEqual(state["programmes"], [])

        with self.assertRaises(ValueError):
            self._recorder.playlist(
                {"kind": "live", "name": name}, "http://tivu.test/",
            )

        self._recorder.set_channel_state({"channel": name, "state": ChannelState.ENABLED})
        self.assertEqual(self._recorder.state()["channels"][0]["state"], ChannelState.ENABLED)
        self.assertEqual(len(self._recorder.state()["programmes"]), len(programmes))

    def test_channel_state_persists(self):
        channels = parse_channels(_PLAYLIST)
        name = channels[0]["name"]
        self._store.save_source(Source.CHANNELS, channels, [], time.time(), self._padding())
        self._recorder.set_channel_state({"channel": name, "state": ChannelState.DISABLED})
        self._store.save_source(Source.CHANNELS, [], [], time.time(), self._padding())
        channels[0]["url"] = _STREAM_URL
        self._store.save_source(
            Source.CHANNELS, channels, parse_epg(_EPG, channels, time.time()), time.time(),
            self._padding(),
        )
        restarted = Recorder(self._config)
        self.assertEqual(restarted.state()["channels"][0]["state"], ChannelState.DISABLED)
        self.assertEqual(restarted.state()["programmes"], [])

    def test_invalid_channel_state(self):
        for payload in (
            {}, {"channel": []}, {"channel": "Missing", "state": ChannelState.DISABLED},
            {"channel": "Missing", "state": "unknown"},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self._recorder.set_channel_state(payload)

    def test_disabled_channel_series(self):
        episode = self._episode()
        channel = {
            "name": episode["channel"], "epg_id": "one", "alias": "", "url": episode["url"],
        }
        self._store.save_source(Source.CHANNELS, [channel], [episode], time.time(), self._padding())
        self._series(episode)
        self._recorder.set_channel_state({
            "channel": channel["name"], "state": ChannelState.DISABLED,
        })
        later = self._episode(_FUTURE_END_SECONDS)
        self._guide([episode, later])
        self.assertEqual(len(self._store.recordings()), 1)
        self.assertEqual(self._store.recordings()[0]["status"], Status.SCHEDULED)

        self._recorder.set_channel_state({
            "channel": channel["name"], "state": ChannelState.ENABLED,
        })
        self.assertEqual(len(self._store.recordings()), 2)

    def test_channel_icons_state(self):
        icon = "https://example.com/logo.png"
        playlist = _PLAYLIST.replace('tvg-id="one"', f'tvg-id="one" tvg-logo="{icon}"')
        channels = parse_channels(playlist)
        self._store.save_source(Source.CHANNELS, channels, [], time.time(), self._padding())
        self.assertEqual(self._recorder.state()["channels"][0]["icon"], icon)

    def test_channel_icons_reopen(self):
        channels = parse_channels(_PLAYLIST)
        self._store.save_source(Source.CHANNELS, channels, [], time.time(), self._padding())
        reopened = Store(self._config["storage"]["database"])

        self.assertEqual(reopened.channels(), self._store.channels())
        self.assertEqual(reopened.channels()[0]["icon"], "")

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self._config = load_config(_ROOT / "config.toml")
        driver = patch("tivu.recorder.LlmDriver")
        driver.start().return_value.available.return_value = False
        self.addCleanup(driver.stop)

        for key in ("database", "recordings_directory", "cache_directory"):
            self._config["storage"][key] = str(Path(self._temp.name) / key)

        self._store = Store(self._config["storage"]["database"])
        self._reader = SourceReader(
            self._config["sources"], self._config["storage"]["cache_directory"],
        )
        self._recorder = Recorder(self._config, store=self._store, reader=self._reader)

    def tearDown(self):
        self._temp.cleanup()

    def _schedule(self):
        now = time.time()
        return self._recorder.schedule({
            "name": "Test", "url": _STREAM_URL,
            "start": now + _FUTURE_START_SECONDS, "end": now + _FUTURE_END_SECONDS,
        })

    def test_log_recording_commands(self):
        with self.assertLogs("tivu", level="INFO") as logs:
            recording_id = self._schedule()
            self._recorder.cancel(recording_id)
            self._recorder.save_ai_query({"query": "private preferences"})
            self._recorder.reset_guide()

        text = "\n".join(logs.output)
        self.assertIn(f"Recording scheduled: id={recording_id}", text)
        self.assertIn(f"Recording cancelled: id={recording_id}", text)
        self.assertIn("AI preferences saved", text)
        self.assertIn("Guide reset", text)
        self.assertNotIn(_STREAM_URL, text)
        self.assertNotIn("private preferences", text)

    def test_log_capture_lifecycle(self):
        recording_id = self._schedule()
        capture = Mock(reason=Status.COMPLETED)
        capture.poll.return_value = 0

        with (
            patch.object(self._recorder._captures, "start", return_value=capture),
            self.assertLogs("tivu", level="INFO") as logs,
        ):
            self._recorder._scheduler._launch(self._store.recording(recording_id))
            self._recorder._scheduler._poll_active(time.time())

        text = "\n".join(logs.output)
        self.assertIn(f"Recording started: id={recording_id}", text)
        self.assertIn(f"Recording finished: id={recording_id} status=completed", text)

    def test_reset_guide(self):
        self._schedule()
        self._store.save_source(Source.CHANNELS, [{
            "name": "Channel One", "epg_id": "one", "alias": "", "url": _STREAM_URL,
        }], [], time.time(), self._padding())
        self._guide([self._episode()])
        self._store.add_series(
            "Show", "Channel One", self._padding(), time.time(),
        )
        self._store.set_channel_state(
            "Channel One", ChannelState.DISABLED, time.time(), self._padding(),
        )
        self._store.save_ai_query("Films")
        self._store.fail_source(Source.CHANNELS, time.time(), "Test error")
        video = Path(self._config["storage"]["recordings_directory"]) / "saved.ts"
        video.write_bytes(b"video")

        self._recorder.reset_guide()

        with closing(sqlite3.connect(self._config["storage"]["database"])) as db:
            tables = db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
            ).fetchall()

            for (table,) in tables:
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0], 0)

        self.assertEqual(video.read_bytes(), b"video")
        self.assertEqual(self._recorder.state()["programmes"], [])
        self.assertEqual(self._store.ai_query(), "")
        self._schedule()
        self.assertEqual(len(self._store.recordings()), 1)

    def test_reset_blocks_active(self):
        self._schedule()
        self._recorder._scheduler._active[1] = Mock()

        with self.assertRaisesRegex(ValueError, "Stop all recordings"):
            self._recorder.reset_guide()

        self.assertEqual(len(self._store.recordings()), 1)

    def _padding(self):
        recording = self._config["recording"]
        return {
            "start": recording["start_padding_seconds"],
            "end": recording["end_padding_seconds"],
        }

    def _guide(self, programmes):
        self._store.save_source(Source.EPG, [], programmes, time.time(), self._padding())

    def _episode(self, offset=0):
        now = time.time()
        return {
            "title": "Show", "channel": "Channel One", "url": _STREAM_URL,
            "description": "", "start": now + _FUTURE_START_SECONDS + offset,
            "end": now + _FUTURE_END_SECONDS + offset,
        }

    def _series(self, episode):
        return self._recorder.schedule({
            "mode": "series", "name": episode["title"], "channel": episode["channel"],
            "url": episode["url"], "start": episode["start"], "end": episode["end"],
        })

    def test_series_matches_and_pads(self):
        episode = self._episode()
        self._guide([
            episode, self._episode(_FUTURE_END_SECONDS),
            {**episode, "channel": "Other channel"},
            {**episode, "title": "Other show"},
            {**episode, "end": None},
        ])
        series_id = self._series(episode)
        rows = self._store.recordings()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["series_id"] == series_id for row in rows))
        first = min(rows, key=lambda row: row["start"])
        self.assertEqual(
            first["start"],
            episode["start"] - self._config["recording"]["start_padding_seconds"],
        )
        self.assertEqual(
            first["end"], episode["end"] + self._config["recording"]["end_padding_seconds"],
        )

    def test_series_refresh_restart(self):
        episode = self._episode()
        self._guide([episode])
        series_id = self._series(episode)
        self.assertEqual(self._series(episode), series_id)
        self._recorder.cancel(self._store.recordings()[0]["id"])
        self._guide([])
        restarted = Recorder(self._config)
        self.assertEqual(restarted.state()["series"][0]["id"], series_id)
        later = self._episode(_FUTURE_END_SECONDS)
        self._guide([episode, later])
        self._guide([episode, later])
        rows = self._store.recordings()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["programme_start"], later["start"])

    def test_series_keeps_airing_ids(self):
        episode = self._episode()
        self._guide([episode])
        self._series(episode)
        row, = self._store.recordings()
        self._store.finish(row["id"], Status.COMPLETED)
        self._store.prune_recordings()
        self._store = Store(self._config["storage"]["database"])
        self._guide([episode])

        self.assertEqual(self._store.recordings(), [])

    def test_epg_reconciles_series(self):
        first, later = self._episode(), self._episode(_FUTURE_END_SECONDS)
        self._guide([first, later])
        self._series(first)
        _, original = self._store.recordings()
        revised = {**first, "url": "https://example.com/new", "end": first["end"] + 30}
        moved = {**later, "start": later["start"] + 15}
        self._guide([revised, moved])
        rows = self._store.recordings()
        self.assertEqual([r["programme_start"] for r in rows], [moved["start"], first["start"]])
        self.assertEqual(rows[1]["id"], original["id"])
        self.assertEqual(rows[1]["url"], revised["url"])
        self.assertEqual(rows[1]["end"], revised["end"] + self._config["recording"]["end_padding_seconds"])

        # A removed airing may return in a later guide.
        self._guide([])
        self.assertEqual(self._store.recordings(), [])
        self._guide([first])
        self.assertEqual(len(self._store.recordings()), 1)

    def test_reset_keeps_encoding(self):
        identifier = self._schedule()

        with self._store.claim(identifier, "video.mkv"):
            pass

        directory = Path(self._config["storage"]["recordings_directory"])
        queued = directory / "to_encode/video.mkv"
        queued.write_bytes(b"video")
        self._recorder.reset_guide()

        self.assertEqual(queued.read_bytes(), b"video")
        self.assertEqual(self._store.recordings(), [])

    def test_delete_series(self):
        episode = self._episode()
        self._guide([episode, self._episode(_FUTURE_END_SECONDS)])
        series_id = self._series(episode)
        recording_id = self._store.recordings()[0]["id"]

        with self._store.claim(recording_id, "running.ts"):
            pass

        self._recorder.delete_series(series_id)
        self.assertEqual(self._recorder.state()["series"], [])
        self.assertEqual(self._store.recording(recording_id)["status"], Status.RECORDING)
        self.assertEqual(
            sum(row["status"] == Status.CANCELLED for row in self._store.recordings()), 1,
        )
        self._guide([self._episode(_FUTURE_END_SECONDS * 2)])
        self.assertEqual(len(self._store.recordings()), 2)

    def test_series_avoids_single(self):
        episode = self._episode()
        self._guide([episode])
        self._recorder.schedule({
            "name": episode["title"], "url": episode["url"],
            "start": episode["start"], "end": episode["end"],
        })
        self._series(episode)
        self.assertEqual(len(self._store.recordings()), 1)

    def test_padded_series_episodes(self):
        episode = self._episode()
        later = {
            **episode, "start": episode["end"],
            "end": episode["end"] + episode["end"] - episode["start"],
        }
        self._guide([episode])
        self._series(episode)
        self._guide([episode, later])

        self.assertEqual(len(self._store.recordings()), 2)

    def test_series_current_padding(self):
        first = self._episode()
        self._guide([first])
        self._config["recording"]["start_padding_seconds"] = 10
        self._config["recording"]["end_padding_seconds"] = 20
        series_id = self._series(first)
        row = next(
            row for row in self._store.recordings()
            if row["programme_start"] == first["start"]
        )
        self.assertEqual(row["start"], first["start"] - 10)
        self.assertEqual(row["end"], first["end"] + 20)
        self.assertEqual(set(self._store.series()[0]), {"id", "title", "channel"})

        second = self._episode(_FUTURE_END_SECONDS)
        self._config["recording"]["start_padding_seconds"] = 30
        self._config["recording"]["end_padding_seconds"] = 40
        self._guide([first, second])
        rows = {
            row["programme_start"]: row
            for row in self._store.recordings() if row["series_id"] == series_id
        }
        self.assertEqual(rows[first["start"]]["start"], first["start"] - 30)
        self.assertEqual(rows[first["start"]]["end"], first["end"] + 40)
        self.assertEqual(rows[second["start"]]["start"], second["start"] - 30)
        self.assertEqual(rows[second["start"]]["end"], second["end"] + 40)

        revised = {**first, "end": first["end"] + 5}
        self._guide([revised, second])
        rows = {
            row["programme_start"]: row
            for row in self._store.recordings() if row["series_id"] == series_id
        }
        self.assertEqual(rows[first["start"]]["end"], revised["end"] + 40)

    def test_series_rejects_bad_match(self):
        episode = self._episode()
        self._guide([episode])

        with self.assertRaises(ValueError):
            self._series({**episode, "channel": "Other channel"})

        self.assertEqual(self._store.series(), [])

    def test_schedule_persists(self):
        recording_id = self._schedule()
        restarted = Recorder(self._config)
        row = restarted.state()["recordings"][0]
        self.assertEqual(row["id"], recording_id)
        self.assertEqual(row["status"], Status.SCHEDULED)
        restarted.cancel(recording_id)
        self.assertEqual(restarted.state()["recordings"][0]["status"], Status.CANCELLED)

    def test_config_directory(self):
        directory = Path(self._temp.name) / "custom" / "TV recordings"
        self._config["storage"]["recordings_directory"] = str(directory)
        recorder = Recorder(self._config)
        self.assertTrue(directory.is_dir())
        self.assertEqual(recorder.state()["recordings_directory"], str(directory))

    def test_version_state(self):
        with patch("tivu.recorder.version", return_value="1.2.3") as version:
            self.assertEqual(self._recorder.state()["version"], "1.2.3")

        version.assert_called_once_with("tivu")

    def test_uptime_state(self):
        with patch("tivu.recorder.time.monotonic", return_value=100) as clock:
            recorder = Recorder(self._config)
            self.assertEqual(recorder.state()["uptime_seconds"], 0)

            clock.return_value += 95.5
            self.assertEqual(recorder.state()["uptime_seconds"], 95)

    def test_config_summary(self):
        self._config["llm"]["api_key"] = "private"
        summary = self._recorder.state()["configuration"]

        self.assertEqual(summary, (_ROOT / "config.toml").read_text())
        self.assertNotIn("private", summary)

    def test_storage_defaults(self):
        config_path = Path(self._temp.name) / "config.toml"
        config_path.write_text(
            (_ROOT / "config.toml").read_text().replace("max_recordings_gb = 100\n", ""),
        )
        self.assertEqual(
            load_config(config_path)["storage"]["max_recordings_gb"], DEFAULT_MAX_GB,
        )
        self.assertEqual(
            self._recorder.state()["storage"], {"used": 0, "maximum": DEFAULT_MAX_GB * BYTES_PER_GB},
        )

    def test_storage_invalid_limits(self):
        config_path = Path(self._temp.name) / "config.toml"

        for value in ("0", "-1", "inf", "nan", "true", '"100"'):
            config_path.write_text(
                (_ROOT / "config.toml").read_text().replace(
                    "max_recordings_gb = 100", f"max_recordings_gb = {value}",
                ),
            )

            with self.subTest(value=value), self.assertRaises(ValueError):
                load_config(config_path)

    def test_cleanup_protects_active(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        active = directory / "active.ts"
        active.write_bytes(b"x" * 60)
        old = directory / "old.ts"
        old.write_bytes(b"x" * 30)
        recording_id = self._schedule()

        with self._store.claim(recording_id, active.name):
            pass

        # Use the running recorder: constructing another would recover its active claim.
        with patch.object(
            self._recorder._scheduler, "_storage", StorageDriver(directory, 100 / BYTES_PER_GB),
        ):
            self._recorder._scheduler._clean_storage()

        self.assertTrue(active.exists())
        self.assertFalse(old.exists())

    def test_categories_persist(self):
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        epg = _EPG.replace(
            b"<title>Available programme</title>",
            b"<title>Available programme</title><category>Film</category>",
        )
        programmes = parse_epg(epg, channels, 0)
        self._store.save_source(Source.CHANNELS, channels, programmes, time.time(), self._padding())
        restarted = Recorder(self._config)
        self.assertEqual(restarted.state()["programmes"][0]["categories"], ["Film"])

    def test_empty_categories_reopen(self):
        self._guide([self._episode()])
        reopened = Store(self._config["storage"]["database"])

        self.assertEqual(reopened.programmes(time.time())[0]["categories"], [])
        self.assertEqual(reopened.programmes(time.time()), self._store.programmes(time.time()))

    def test_library_tracks_disk(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "Untracked recording.ts"
        video.write_bytes(b"video")
        (directory / "capture.ts.log").touch()
        (directory / "folder.mkv").mkdir()
        (directory / "outside.ts").symlink_to(_ROOT / "recorder.py")
        self._schedule()
        self._recorder.cancel(self._recorder.state()["recordings"][0]["id"])

        files = self._recorder.state()["files"]
        self.assertEqual([row["name"] for row in files], [video.name])
        self.assertEqual(files[0]["size"], len(b"video"))
        video.unlink()
        self.assertEqual(self._recorder.state()["files"], [])

    def test_video_path(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "- recording.ts"
        video.touch()
        recorder = Recorder(self._config)

        self.assertEqual(recorder.video_path({"name": video.name}), video.resolve())

    def test_live_playlist_channel(self):
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        self._store.save_source(Source.CHANNELS, channels, [], time.time(), self._padding())

        playlist = self._recorder.playlist(
            {"kind": "live", "name": channels[0]["name"]}, "http://tivu.test/",
        )
        self.assertEqual(
            playlist,
            f"#EXTM3U\n#EXTINF:-1,{channels[0]['name']}\n{channels[0]['url']}\n",
        )

    def test_file_playlist(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "Recorded show.ts"
        video.touch()

        playlist = self._recorder.playlist(
            {"kind": "file", "name": video.name}, "http://127.0.0.1:8080/",
        )
        self.assertEqual(
            playlist,
            "#EXTM3U\n#EXTINF:-1,Recorded show.ts\n"
            "http://127.0.0.1:8080/api/files/Recorded%20show.ts\n",
        )

    def test_unknown_live_channel(self):
        for channel in ("Unknown", "", None, [], _STREAM_URL):
            with (
                self.subTest(channel=channel),
                self.assertRaises(ValueError),
            ):
                self._recorder.playlist(
                    {"kind": "live", "name": channel}, "http://tivu.test/",
                )

    def test_video_rejects_bad_files(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        (directory / "capture.log").touch()
        (directory / "outside.ts").symlink_to(_ROOT / "recorder.py")

        for name in ("../outside.ts", "outside.ts", "missing.ts", "capture.log", "", None):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                self._recorder.video_path({"name": name})

    def test_delete_recorded_file(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "Recorded show.ts"
        log = directory / "Recorded show.ts.log"
        video.write_bytes(b"video")
        log.write_text("log")
        self._recorder.delete_file({"name": video.name})
        self.assertFalse(video.exists())
        self.assertFalse(log.exists())
        self.assertEqual(self._recorder.state()["files"], [])
        self.assertEqual(self._recorder.state()["storage"]["used"], 0)

    def test_delete_protects_active(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "active.ts"
        video.touch()
        (directory / "alias.ts").symlink_to(video)
        recording_id = self._schedule()

        with self._store.claim(recording_id, video.name):
            pass

        for name in (video.name, "alias.ts"):
            with self.subTest(name=name), self.assertRaises((ValueError, PermissionError)):
                self._recorder.delete_file({"name": name})

        self.assertTrue(video.exists())

    def test_delete_protects_stopping(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "downloading/stopping.mkv"
        video.touch()
        recording_id = self._schedule()

        with (
            patch.object(self._recorder._captures, "filename", return_value=video.name),
            patch.object(self._recorder._captures, "start"),
        ):
            self._recorder._scheduler._launch(self._store.recording(recording_id))

        self._recorder.cancel(recording_id)

        with self.assertRaises(ValueError):
            self._recorder.delete_file({"name": video.name})

        self.assertTrue(video.exists())

        capture = self._recorder._scheduler._active[recording_id][1]
        capture.reason = Status.CANCELLED
        capture.poll.return_value = 0
        self._recorder._scheduler._poll_active(time.time())
        self.assertFalse(video.exists())

    def test_stop_capture_disposition(self):
        scheduler = self._recorder._scheduler
        directory = Path(self._config["storage"]["recordings_directory"])

        for action, status in (("keep", Status.COMPLETED), ("discard", Status.CANCELLED)):
            with self.subTest(action=action):
                recording_id = self._schedule()
                process = _FakeProcess()

                with (
                    patch("tivu.capture_driver.subprocess.Popen", return_value=process),
                    patch("tivu.capture_driver.MediaProbe") as probe,
                ):
                    probe.return_value.poll.return_value = {"streams": [
                        {"index": 0, "codec_type": "video", "width": 1280, "height": 720},
                    ]}
                    scheduler._launch(self._store.recording(recording_id))
                    scheduler._poll_active(time.time())

                name = self._store.recording(recording_id)["file"]
                download = directory / "downloading" / name
                queued = directory / "to_verify" / name
                download.write_bytes(b"partial recording")

                self._recorder.stop_recording({"id": recording_id, "action": action})
                self.assertEqual(process.stdin.getvalue(), b"q\n")
                self.assertFalse(queued.exists())
                scheduler._poll_active(time.time())

                self.assertEqual(self._store.recording(recording_id)["status"], status)
                self.assertFalse(download.exists())
                if status == Status.COMPLETED:
                    self.assertEqual(queued.read_bytes(), b"partial recording")
                    self.assertTrue(queued.with_suffix(".mkv.json").exists())
                else:
                    self.assertFalse(queued.exists())

    def test_keep_requires_capture(self):
        recording_id = self._schedule()

        with self.assertRaises(ValueError):
            self._recorder.stop_recording({"id": recording_id, "action": "keep"})

        self.assertEqual(self._store.recording(recording_id)["status"], Status.SCHEDULED)

    def test_stop_requires_action(self):
        recording_id = self._schedule()

        with self.assertRaisesRegex(ValueError, "Choose how to stop"):
            self._recorder.stop_recording({"id": recording_id})

        self.assertEqual(self._store.recording(recording_id)["status"], Status.SCHEDULED)

    def test_cleanup_keeps_stopping(self):
        recording_id = self._schedule()

        with patch.object(self._recorder._captures, "start"):
            self._recorder._scheduler._launch(self._store.recording(recording_id))

        filename = self._store.recording(recording_id)["file"]
        self._recorder.cancel(recording_id)

        with patch.object(self._recorder._storage, "clean") as clean:
            self._recorder._scheduler._clean_storage()

        clean.assert_called_once_with({filename})

    def test_delete_rejects_bad_files(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        log = directory / "capture.log"
        log.touch()
        (directory / "outside.ts").symlink_to(_ROOT / "recorder.py")

        for name in ("../outside.ts", "outside.ts", "missing.ts", "capture.log", "", None):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                self._recorder.delete_file({"name": name})

        self.assertTrue(log.exists())

    def test_config_relative_paths(self):
        config_path = Path(self._temp.name) / "config.toml"
        config_path.write_text((_ROOT / "config.toml").read_text())
        config = load_config(config_path)
        self.assertEqual(
            config["storage"]["recordings_directory"],
            str(config_path.parent / "recordings"),
        )

    def test_schedule_padding(self):
        self._config["recording"]["start_padding_seconds"] = 10
        self._config["recording"]["end_padding_seconds"] = 20
        now = time.time()
        start, end = now + _FUTURE_START_SECONDS, now + _FUTURE_END_SECONDS
        recording_id = self._recorder.schedule({
            "name": "Test", "url": _STREAM_URL, "start": start, "end": end,
        })
        row = self._store.recording(recording_id)
        self.assertEqual((row["start"], row["end"]), (start - 10, end + 20))

    def test_invalid_schedule(self):
        for url, start, end in [
            ("file:///etc/passwd", time.time(), time.time() + _FUTURE_START_SECONDS),
            ("https://example.com", 0, 1),
            ("https://example.com", float("nan"), time.time() + _FUTURE_START_SECONDS),
        ]:
            with self.assertRaises(ValueError):
                self._recorder.schedule({"name": "Test", "url": url, "start": start, "end": end})

    def test_failed_refresh(self):
        with patch.object(self._reader, "fetch", return_value=_PLAYLIST.encode()):
            self._recorder._guide.refresh(Source.CHANNELS)

        with patch.object(self._reader, "fetch", return_value=_EPG):
            self._recorder._guide.refresh(Source.EPG)

        before = self._recorder.state()["programmes"]

        with (
            patch.object(self._reader, "fetch", side_effect=OSError("Offline")),
            self.assertLogs("tivu", level="ERROR"),
        ):
            self._recorder._guide.refresh(Source.EPG)

        self.assertEqual(self._recorder.state()["programmes"], before)
        sources = self._recorder.state()["sources"]
        self.assertTrue(next(row["error"] for row in sources if row["name"] == Source.EPG))

    def test_crash_recovery(self):
        recording_id = self._schedule()

        with self._store.claim(recording_id, "partial.ts") as claimed:
            self.assertTrue(claimed)

        self.assertEqual(Recorder(self._config).state()["recordings"][0]["status"], Status.SCHEDULED)

    def test_http_recording_roundtrip(self):
        server = make_server({"hosts": ["127.0.0.1"], "port": 0}, self._recorder)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        try:
            request = urllib.request.Request(
                base + "/api/recordings", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({
                    "name": "HTTP test", "url": _STREAM_URL,
                    "start": time.time() + _FUTURE_START_SECONDS,
                    "end": time.time() + _FUTURE_END_SECONDS,
                }).encode(),
            )

            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.status, HTTPStatus.CREATED)
                recording_id = json.load(response)["id"]

            with urllib.request.urlopen(base + "/api/state") as response:
                self.assertEqual(json.load(response)["recordings"][0]["id"], recording_id)

            cancel = urllib.request.Request(
                base + f"/api/recordings/{recording_id}/cancel", method="POST",
                headers={"Content-Type": _JSON_TYPE}, data=b"{}",
            )

            with urllib.request.urlopen(cancel) as response:
                self.assertEqual(response.status, HTTPStatus.OK)

            self.assertEqual(self._store.recording(recording_id)["status"], Status.CANCELLED)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_recording_stream(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "Recorded show.ts"
        video.write_bytes(b"0123456789")
        server = make_server({"hosts": ["127.0.0.1"], "port": 0}, self._recorder)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        try:
            with urllib.request.urlopen(base + "/api/files/Recorded%20show.ts") as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(response.headers.get_content_type(), "video/mp2t")
                self.assertEqual(
                    response.headers["Content-Disposition"],
                    "inline; filename*=utf-8''Recorded%20show.ts",
                )
                self.assertEqual(response.headers["Accept-Ranges"], "bytes")
                self.assertEqual(response.read(), b"0123456789")

            request = urllib.request.Request(
                base + "/api/files/Recorded%20show.ts", headers={"Range": "bytes=2-5"},
            )
            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.status, HTTPStatus.PARTIAL_CONTENT)
                self.assertEqual(response.headers["Content-Range"], "bytes 2-5/10")
                self.assertEqual(response.read(), b"2345")

            for path in ("/api/files/missing.ts", "/api/files/..%2Frecorder.py"):
                with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(base + path)

                self.assertIn(error.exception.code, (HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND))
                error.exception.close()

            playlist_request = urllib.request.Request(
                base + "/api/playlist", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({"kind": "file", "name": video.name}).encode(),
            )
            with urllib.request.urlopen(playlist_request) as response:
                self.assertEqual(response.status, HTTPStatus.OK)
                self.assertEqual(response.headers.get_content_type(), "audio/x-mpegurl")
                self.assertEqual(
                    response.headers["Content-Disposition"],
                    "attachment; filename*=utf-8''Recorded%20show.ts.m3u",
                )
                self.assertEqual(
                    response.read().decode(),
                    f"#EXTM3U\n#EXTINF:-1,{video.name}\n"
                    f"{base}/api/files/Recorded%20show.ts\n",
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_parallel_overflow_missed(self):
        self._config["recording"]["max_parallel"] = 1
        now = time.time()
        ids = [
            self._recorder.schedule({
                "name": f"Test {index}", "url": _STREAM_URL,
                "start": now - 1, "end": now + _FUTURE_START_SECONDS,
            }) for index in range(3)
        ]

        def launch(row):
            self._recorder._scheduler._active[row["id"]] = Mock()

        with patch.object(self._recorder._scheduler, "_launch", side_effect=launch) as start:
            self._recorder._scheduler._launch_due(now)
            self.assertEqual(start.call_count, 1)

            for recording_id in ids[1:]:
                self.assertEqual(self._store.recording(recording_id)["status"], Status.MISSED)

            # Freeing capacity must not revive recordings that missed their start.
            self._recorder._scheduler._active.clear()
            self._store.finish(ids[0], Status.COMPLETED)
            self._recorder._scheduler._launch_due(now + 1)
            self.assertEqual(start.call_count, 1)

    def test_parallel_cancellation(self):
        self._config["recording"]["max_parallel"] = 2
        ids = [
            self._recorder.schedule({
                "name": f"Test {index}", "url": _STREAM_URL,
                "start": time.time() - 1, "end": time.time() + _FUTURE_START_SECONDS,
            }) for index in range(3)
        ]
        thread = threading.Thread(target=self._recorder.scheduler_loop)

        with (
            patch("tivu.capture_driver.subprocess.Popen", side_effect=lambda *args, **kwargs: _FakeProcess()),
            patch("tivu.capture_driver.MediaProbe") as probe,
        ):
            probe.return_value.poll.return_value = {"streams": [
                {"index": 0, "codec_type": "video", "width": 1280, "height": 720},
            ]}
            thread.start()

            try:
                self._wait_for(lambda: len(self._running()) == 2)
                self._wait_for(lambda: self._store.recording(ids[2]) is None)
                self._recorder.cancel(ids[0])
                self._wait_for(lambda: self._store.recording(ids[0]) is None)
                self.assertNotIn(ids[2], self._running())
                self.assertIsNone(self._store.recording(ids[0]))
            finally:
                self._recorder.stop()
                thread.join(timeout=_JOIN_TIMEOUT_SECONDS)

        self.assertFalse(thread.is_alive())
        self.assertEqual(self._recorder.state()["recordings"], [])

    def test_cancelled_claim(self):
        recording_id = self._schedule()
        self._recorder.cancel(recording_id)

        with self._store.claim(recording_id, "unused.ts") as claimed:
            self.assertFalse(claimed)

        self.assertEqual(self._store.recording(recording_id)["status"], Status.CANCELLED)

    def _running(self):
        return [
            row["id"] for row in self._recorder.state()["recordings"]
            if row["status"] == Status.RECORDING
        ]

    def _wait_for(self, predicate):
        deadline = time.monotonic() + _WAIT_TIMEOUT_SECONDS

        while time.monotonic() < deadline:
            if predicate():
                return

            time.sleep(_WAIT_POLL_SECONDS)

        self.fail("Timed out waiting for scheduler")


if __name__ == "__main__":
    unittest.main()
