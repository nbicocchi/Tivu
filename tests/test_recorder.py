import io
import json
import os
import signal
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from tivu import recorder
from tivu.configuration import load_config
from tivu.domain import (
    BYTES_PER_GB,
    DEFAULT_MAX_GB,
    ChannelState,
    RefreshMode,
    Source,
    Status,
)
from tivu.drivers import SourceReader, StorageDriver
from tivu.guide import GuideService
from tivu.recorder import Recorder
from tivu.sources import parse_channels, parse_epg
from tivu.storage import Store
from tivu.webserver import handler_for

_ROOT = Path(recorder.__file__).resolve().parent
_FUTURE_START_SECONDS = 60
_FUTURE_END_SECONDS = 120
_WAIT_TIMEOUT_SECONDS = 5
_WAIT_POLL_SECONDS = 0.02
_JOIN_TIMEOUT_SECONDS = 15
_STREAM_URL = "https://example.com/live"
_JSON_TYPE = "application/json"
_PLAYLIST = """#EXTM3U
#EXTINF:-1 tvg-id="one",Channel One HD
https://example.com/one
#EXTINF:-1 tvg-id="sky",Sky Cinema
https://example.com/sky
"""
_EPG = b"""<tv>
<channel id="one"><display-name>Channel One</display-name></channel>
<channel id="two"><display-name>Channel Two</display-name></channel>
<programme channel="one" start="20991210200000 +0000" stop="20991210210000 +0000">
<title>Available programme</title></programme>
<programme channel="two" start="20991210200000 +0000" stop="20991210210000 +0000">
<title>Unavailable programme</title></programme></tv>"""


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


class RefreshLoopTests(unittest.TestCase):
    def test_manual_refresh(self):
        reader = Mock()
        reader.fetch.side_effect = [_PLAYLIST.encode(), _EPG]
        reader.cached.return_value = None
        store = Mock()
        store.channels.return_value = parse_channels(_PLAYLIST)
        llm = Mock()
        llm.available.return_value = False
        instance = GuideService(
            {"sources": {"disable_channels": []}, "llm": {}},
            store, reader, llm, threading.Lock(), threading.Event(),
        )
        instance.refresh_sources()
        self.assertEqual(
            [call.args for call in reader.fetch.call_args_list],
            [(Source.CHANNELS,), (Source.EPG,)],
        )

    def _run_loop(self, *args):
        clock = [0]
        stop = Mock()
        stop.is_set.side_effect = lambda: clock[0] > 60

        def advance(seconds):
            clock[0] += seconds

        stop.wait.side_effect = advance
        instance = GuideService(
            {"sources": {"refresh_minutes": 1}, "llm": {}},
            Mock(), Mock(), Mock(), threading.Lock(), stop,
        )
        downloads = []
        instance.refresh = lambda source: downloads.append((source, clock[0]))

        with patch("tivu.guide.time.monotonic", side_effect=lambda: clock[0]):
            instance.refresh_loop(*args)

        return downloads

    def test_delayed_first_refresh(self):
        self.assertEqual(self._run_loop(), [(source, 60) for source in Source])

    def test_forced_then_periodic(self):
        self.assertEqual(
            self._run_loop(RefreshMode.IMMEDIATE),
            [(source, tick) for tick in (0, 60) for source in Source],
        )


class SourceTests(unittest.TestCase):
    def test_invalid_programme_window(self):
        channels = parse_channels(_PLAYLIST)

        for stop in (b"20991210190000", b"20991210200000"):
            epg = _EPG.replace(b"20991210210000", stop)

            with self.subTest(stop=stop):
                self.assertEqual(parse_epg(epg, channels, 0), [])

    def test_playlist_icons(self):
        icon = "https://example.com/logo.png"
        playlist = _PLAYLIST.replace('tvg-id="one"', f'tvg-id="one" tvg-logo="{icon}"')
        channels = parse_channels(playlist)
        self.assertEqual(channels[0]["icon"], icon)
        self.assertEqual(channels[1]["icon"], "")

    def test_invalid_icons(self):
        for icon in ("", "file:///logo.png", "javascript:alert(1)", "/logo.png", "http://["):
            with self.subTest(icon=icon):
                playlist = _PLAYLIST.replace(
                    'tvg-id="one"', f'tvg-id="one" tvg-logo="{icon}"',
                )
                self.assertEqual(parse_channels(playlist)[0]["icon"], "")

    def test_programme_categories(self):
        epg = _EPG.replace(
            b"<title>Available programme</title>",
            b"<title>Available programme</title>"
            b"<category> Film </category><category>Commedia</category>"
            b"<category>Film</category><category> </category><category/>",
        )
        programmes = parse_epg(epg, parse_channels(_PLAYLIST, ["*Sky*"]), 0)
        self.assertEqual(programmes[0]["categories"], ["Film", "Commedia"])

    def test_missing_categories(self):
        programmes = parse_epg(_EPG, parse_channels(_PLAYLIST, ["*Sky*"]), 0)
        self.assertEqual(programmes[0]["categories"], [])

    def test_available_channels(self):
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels[1]["state"], ChannelState.DISABLED)
        programmes = parse_epg(_EPG, channels, time.time())
        self.assertEqual([row["title"] for row in programmes], ["Available programme"])

    def test_bad_sources(self):
        with self.assertRaises(ValueError):
            parse_channels("<html>Error</html>")

        with self.assertRaises(ValueError):
            parse_epg(b"<html/>", [], 0)

    def test_quality_selection(self):
        channels = parse_channels(
            _PLAYLIST + '#EXTINF:-1 tvg-id="one",Channel One (1080p)\nhttps://example.com/better\n'
        )
        self.assertEqual(channels[0]["url"], "https://example.com/better")

    def test_ambiguous_names(self):
        epg = _EPG.replace(b"Channel Two", b"Channel One")
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        channels[0]["epg_id"] = ""
        self.assertEqual(parse_epg(epg, channels, 0), [])


class RecorderTests(unittest.TestCase):
    def test_patterns_disable(self):
        self._config["sources"]["disable_channels"] = ["*sKy*"]

        with patch.object(self._reader, "fetch", return_value=_PLAYLIST.encode()):
            self._recorder.refresh(Source.CHANNELS)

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
            self._recorder.refresh(Source.CHANNELS)

        channels = self._recorder.state()["channels"]
        self.assertEqual(len(channels), 2)
        self.assertTrue(all(row["state"] == ChannelState.DISABLED for row in channels))

    def test_log_ai_startup(self):
        for available, status in ((False, "disabled"), (True, "enabled")):
            with self.subTest(status=status), patch("tivu.recorder.LlmDriver") as driver:
                driver.return_value.available.return_value = available

                with self.assertLogs("tv-recorder", level="INFO") as logs:
                    Recorder(self._config, store=self._store)

                self.assertEqual(logs.output, [f"INFO:tv-recorder:AI service: {status}"])

    def test_channel_disable_enable(self):
        channels = parse_channels(_PLAYLIST)
        programmes = parse_epg(_EPG, channels, time.time())
        self._store.save_source(Source.CHANNELS, channels, programmes, time.time())
        name = channels[0]["name"]
        self._recorder.set_channel_state({"channel": name, "state": ChannelState.DISABLED})
        state = self._recorder.state()
        self.assertEqual(state["channels"][0]["state"], ChannelState.DISABLED)
        self.assertEqual(state["channels"][1]["state"], ChannelState.ENABLED)
        self.assertEqual(state["programmes"], [])

        with self.assertRaises(ValueError):
            self._recorder.play_live({"channel": name})

        self._recorder.set_channel_state({"channel": name, "state": ChannelState.ENABLED})
        self.assertEqual(self._recorder.state()["channels"][0]["state"], ChannelState.ENABLED)
        self.assertEqual(len(self._recorder.state()["programmes"]), len(programmes))

    def test_channel_state_persists(self):
        channels = parse_channels(_PLAYLIST)
        name = channels[0]["name"]
        self._store.save_source(Source.CHANNELS, channels, [], time.time())
        self._recorder.set_channel_state({"channel": name, "state": ChannelState.DISABLED})
        self._store.save_source(Source.CHANNELS, [], [], time.time())
        channels[0]["url"] = _STREAM_URL
        self._store.save_source(
            Source.CHANNELS, channels, parse_epg(_EPG, channels, time.time()), time.time(),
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
        self._store.save_source(Source.CHANNELS, [channel], [episode], time.time())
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
        self._store.save_source(Source.CHANNELS, channels, [], time.time())
        self.assertEqual(self._recorder.state()["channels"][0]["icon"], icon)

    def test_channel_icons_reopen(self):
        channels = parse_channels(_PLAYLIST)
        self._store.save_source(Source.CHANNELS, channels, [], time.time())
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

    def test_reset_guide(self):
        self._schedule()
        self._store.save_source(Source.CHANNELS, [{
            "name": "Channel One", "epg_id": "one", "alias": "", "url": _STREAM_URL,
        }], [], time.time())
        self._guide([self._episode()])
        self._store.add_series(
            "Show", "Channel One", {"start": 0, "end": 0}, time.time(),
        )
        self._store.set_channel_state("Channel One", ChannelState.DISABLED, time.time())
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

    def _guide(self, programmes):
        self._store.save_source(Source.EPG, [], programmes, time.time())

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
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            sum(row["status"] == Status.SCHEDULED for row in rows), 2,
        )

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
        self._store.save_source(Source.CHANNELS, channels, programmes, time.time())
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

    def test_play_configured_player(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        video = directory / "- recording.ts"
        video.touch()
        self._config["playback"]["command"] = ["vlc", "--play-and-exit"]
        recorder = Recorder(self._config)

        with patch("tivu.library_driver.subprocess.Popen") as launch:
            recorder.play({"name": video.name})
            self.assertEqual(
                launch.call_args.args[0], ["vlc", "--play-and-exit", str(video)],
            )

    def test_play_live_channel(self):
        channels = parse_channels(_PLAYLIST, ["*Sky*"])
        self._store.save_source(Source.CHANNELS, channels, [], time.time())

        with patch("tivu.library_driver.subprocess.Popen") as launch:
            self._recorder.play_live({"channel": channels[0]["name"]})
            self.assertEqual(launch.call_args.args[0], ["mpv", channels[0]["url"]])

    def test_unknown_live_channel(self):
        for channel in ("Unknown", "", None, [], _STREAM_URL):
            with self.subTest(channel=channel), patch("tivu.library_driver.subprocess.Popen") as launch:
                with self.assertRaises(ValueError):
                    self._recorder.play_live({"channel": channel})

                launch.assert_not_called()

    def test_play_rejects_bad_files(self):
        directory = Path(self._config["storage"]["recordings_directory"])
        (directory / "capture.log").touch()
        (directory / "outside.ts").symlink_to(_ROOT / "recorder.py")

        for name in ("../outside.ts", "outside.ts", "missing.ts", "capture.log", "", None):
            with self.subTest(name=name), patch("tivu.library_driver.subprocess.Popen") as launch:
                with self.assertRaises((ValueError, OSError)):
                    self._recorder.play({"name": name})

                launch.assert_not_called()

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
        video = directory / "stopping.ts"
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
        self._recorder.delete_file({"name": video.name})
        self.assertFalse(video.exists())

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

    def test_default_player(self):
        config_path = Path(self._temp.name) / "config.toml"
        config_path.write_text(
            (_ROOT / "config.toml").read_text().replace('[playback]\ncommand = ["mpv"]\n', "")
        )
        self.assertEqual(load_config(config_path)["playback"]["command"], ["mpv"])

    def test_config_relative_paths(self):
        config_path = Path(self._temp.name) / "config.toml"
        config_path.write_text((_ROOT / "config.toml").read_text())
        config = load_config(config_path)
        self.assertEqual(
            config["storage"]["recordings_directory"],
            str(config_path.parent / "recordings"),
        )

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
            self._recorder.refresh(Source.CHANNELS)

        with patch.object(self._reader, "fetch", return_value=_EPG):
            self._recorder.refresh(Source.EPG)

        before = self._recorder.state()["programmes"]

        with (
            patch.object(self._reader, "fetch", side_effect=OSError("Offline")),
            self.assertLogs("tv-recorder", level="ERROR"),
        ):
            self._recorder.refresh(Source.EPG)

        self.assertEqual(self._recorder.state()["programmes"], before)
        sources = self._recorder.state()["sources"]
        self.assertTrue(next(row["error"] for row in sources if row["name"] == Source.EPG))

    def test_crash_recovery(self):
        recording_id = self._schedule()

        with self._store.claim(recording_id, "partial.ts") as claimed:
            self.assertTrue(claimed)

        self.assertEqual(Recorder(self._config).state()["recordings"][0]["status"], Status.SCHEDULED)

    def test_http_dashboard(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self._recorder))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        try:
            with urllib.request.urlopen(base) as response:
                self.assertIn(b"<title>Tivu</title>", response.read())

            for path in ("/app.js", "/api.js", "/service.js"):
                with urllib.request.urlopen(base + path) as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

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

            episode = self._episode()
            self._guide([episode])
            series_request = urllib.request.Request(
                base + "/api/recordings", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({
                    "mode": "series", "name": episode["title"],
                    "channel": episode["channel"], "url": episode["url"],
                    "start": episode["start"], "end": episode["end"],
                }).encode(),
            )

            with urllib.request.urlopen(series_request) as response:
                self.assertEqual(response.status, HTTPStatus.CREATED)
                series_id = json.load(response)["id"]

            delete_request = urllib.request.Request(
                base + f"/api/series/{series_id}/delete", method="POST",
                headers={"Content-Type": _JSON_TYPE}, data=b"{}",
            )

            with urllib.request.urlopen(delete_request) as response:
                self.assertEqual(response.status, HTTPStatus.OK)

            self.assertEqual(self._recorder.state()["series"], [])

            channels = parse_channels(_PLAYLIST, ["*Sky*"])
            self._store.save_source(Source.CHANNELS, channels, [], time.time())
            live_request = urllib.request.Request(
                base + "/api/live", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({"channel": channels[0]["name"]}).encode(),
            )

            with patch("tivu.library_driver.subprocess.Popen") as launch:
                with urllib.request.urlopen(live_request) as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

                self.assertEqual(launch.call_args.args[0], ["mpv", channels[0]["url"]])

            for state in (ChannelState.DISABLED, ChannelState.ENABLED):
                request = urllib.request.Request(
                    base + "/api/channels/state", method="POST",
                    headers={"Content-Type": _JSON_TYPE},
                    data=json.dumps({"channel": channels[0]["name"], "state": state}).encode(),
                )

                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

                with urllib.request.urlopen(base + "/api/state") as response:
                    self.assertEqual(json.load(response)["channels"][0]["state"], state)

            video = Path(self._config["storage"]["recordings_directory"]) / "HTTP video.ts"
            video.touch()
            play_request = urllib.request.Request(
                base + "/api/play", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({"name": video.name}).encode(),
            )

            with patch("tivu.library_driver.subprocess.Popen") as launch:
                with urllib.request.urlopen(play_request) as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

                self.assertEqual(launch.call_args.args[0], ["mpv", str(video)])

            with patch("tivu.library_driver.subprocess.Popen", side_effect=FileNotFoundError("No player")):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(play_request)

                with error.exception:
                    self.assertEqual(error.exception.code, HTTPStatus.BAD_REQUEST)

            delete_file = urllib.request.Request(
                base + "/api/files/delete", method="POST",
                headers={"Content-Type": _JSON_TYPE},
                data=json.dumps({"name": video.name}).encode(),
            )

            with urllib.request.urlopen(delete_file) as response:
                self.assertEqual(response.status, HTTPStatus.OK)

            self.assertFalse(video.exists())

            request.add_header("Origin", "https://untrusted.example")

            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request)

            with error.exception:
                self.assertEqual(error.exception.code, HTTPStatus.FORBIDDEN)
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

        with patch("tivu.capture_driver.subprocess.Popen", side_effect=lambda *args, **kwargs: _FakeProcess()):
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


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self._directory = Path(self._temp.name)
        self._driver = StorageDriver(self._directory, 100 / BYTES_PER_GB)

    def tearDown(self):
        self._temp.cleanup()

    def _file(self, name, size, modified):
        path = self._directory / name
        path.write_bytes(b"x" * size)
        os.utime(path, (modified, modified))
        return path

    def test_below_trigger(self):
        video = self._file("old.ts", 89, 1)
        self._driver.clean(set())
        self.assertTrue(video.exists())
        self.assertEqual(self._driver.usage(), {"used": 89, "maximum": 100})

    def test_cleanup_oldest_first(self):
        oldest = self._file("z.ts", 10, 1)
        next_oldest = self._file("a.ts", 1, 2)
        newest = self._file("b.ts", 79, 3)
        self._driver.clean(set())
        self.assertFalse(oldest.exists())
        self.assertFalse(next_oldest.exists())
        self.assertTrue(newest.exists())
        self.assertEqual(self._driver.usage()["used"], 79)

    def test_logs_count_and_cleanup(self):
        video = self._file("old.ts", 5, 1)
        log = self._file("old.ts.log", 10, 2)
        self._file("new.ts", 75, 3)
        self._driver.clean(set())
        self.assertFalse(video.exists())
        self.assertFalse(log.exists())
        self.assertEqual(self._driver.usage()["used"], 75)

    def test_preserve_nonrecordings(self):
        other = self._file("keep.txt", 90, 1)
        external = self._directory.parent / (self._directory.name + "-outside.ts")
        external.write_bytes(b"outside")
        self.addCleanup(external.unlink)
        (self._directory / "link.ts").symlink_to(external)
        folder = self._directory / "subfolder"
        folder.mkdir()
        (folder / "keep.ts").write_bytes(b"x")

        with self.assertLogs("tv-recorder", level="WARNING"):
            self._driver.clean(set())

        self.assertTrue(other.exists())
        self.assertTrue(external.exists())
        self.assertTrue((folder / "keep.ts").exists())
        self.assertEqual(self._driver.usage()["used"], 91)

    def test_delete_error_continues(self):
        self._file("old.ts", 10, 1)
        self._file("next.ts", 20, 2)
        self._file("new.ts", 60, 3)
        unlink = Path.unlink

        def fail_old(path, *args, **kwargs):
            if path.name == "old.ts":
                raise PermissionError("locked")

            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_old), self.assertLogs("tv-recorder", level="ERROR"):
            self._driver.clean(set())

        self.assertEqual(self._driver.usage()["used"], 70)


if __name__ == "__main__":
    unittest.main()
