import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, datetime, time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch

from tivu.configuration import load_config
from tivu.duplicates import VideoHashes, align_pair, choose_delete, compare_all
from tivu.phash import format_hash, frame_hash, parse_hash
from tivu.phash_store import PhashStore
from tivu.recorder import Recorder
from tivu.storage import Store


def _value(index):
    return (index + 1) * 0x9E3779B97F4A7C15 & ((1 << 64) - 1)


def _item(media_id, *, width=1920, height=1080, duration=100, size=1000, favorite=False):
    return {
        "id": media_id,
        "title": media_id.upper(),
        "width": width,
        "height": height,
        "duration": duration,
        "size": size,
        "favorite": favorite,
    }


class DedupeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root)}))
        self.config = load_config()
        self.store = Store(self.config["storage"]["database"])
        self.assertEqual(self.store.meta_get("schema_version"), "8")
        self.recorder = Recorder(self.config, self.store)
        self.now = time.time()
        self.phash_path = Path(self.config["storage"]["database"]).with_name("phash.sqlite")

    def _media(self, media_id, *, title=None, width=1920, height=1080, favorite=0):
        recordings = Path(self.config["storage"]["recordings_directory"])
        name = f"{media_id}.mp4"
        (recordings / name).write_bytes(b"x")
        self.store.insert_media({
            "id": media_id,
            "origin_job_id": f"job-{media_id}",
            "relative_path": name,
            "title": title or media_id,
            "duration": 100,
            "width": width,
            "height": height,
            "size": 1000,
            "favorite": favorite,
            "recorded_at": self.now,
            "added_at": self.now,
        })
        return self.store.media(media_id)

    def _seed_movie_pair(self):
        first = self._media("m-a", title="Dup A")
        second = self._media("m-b", title="Dup B", width=1280, height=720)
        movie = [_value(index) for index in range(650)]
        with PhashStore(self.phash_path) as hashes:
            for item, prefix in ((first, 4), (second, 9)):
                frames = [
                    (index, format_hash(value))
                    for index, value in enumerate(
                        [_value(100 + i) for i in range(prefix)] + movie,
                    )
                ]
                hashes.save(item["id"], frames)
        return first, second

    def test_frame_hash_is_stable(self):
        frame = bytes(range(256)) * 4
        value = frame_hash(frame)
        self.assertEqual(format_hash(value), format_hash(frame_hash(frame)))
        self.assertEqual(parse_hash(format_hash(value)), value)
        self.assertEqual(len(format_hash(value)), 16)

    def test_compare_finds_longest_block(self):
        def video(media_id, values):
            return VideoHashes.build(
                media_id, media_id, f"{media_id}.mp4",
                [{"timestamp_s": index, "phash": format_hash(value)}
                 for index, value in enumerate(values)],
            )

        movie = [_value(index) for index in range(650)]
        first = video("a", [_value(1000 + i) for i in range(5)] + movie)
        second = video("b", [_value(3000 + i) for i in range(12)] + movie)
        self.assertEqual(align_pair(first, second), (650, 7))
        results = compare_all([first, second])
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0][2], results[0][3]), (650, 7))

        near = video("c", movie[:599])
        near_other = video("d", movie[:599])
        self.assertEqual(align_pair(near, near_other), (0, 0))

        still = video("e", [_value(5000)] * 650)
        still_other = video("f", [_value(5000)] * 650)
        self.assertEqual(align_pair(still, still_other), (0, 0))

    def test_choose_delete_rules(self):
        high = _item("a")
        low = _item("b", width=1280, height=720)
        self.assertIs(choose_delete(high, low), low)
        self.assertIs(choose_delete(low, high), low)

        favorite = _item("c", width=640, height=480, favorite=True)
        self.assertIs(choose_delete(favorite, high), high)
        self.assertIsNone(choose_delete(favorite, _item("d", favorite=True)))
        self.assertIsNone(choose_delete(_item("e", width=None), high))

        self.assertEqual(
            choose_delete(_item("h", duration=90), _item("i", duration=100))["id"],
            "h",
        )
        self.assertEqual(
            choose_delete(_item("j", size=900), _item("k", size=1000))["id"],
            "j",
        )
        self.assertEqual(choose_delete(_item("l"), _item("m"))["id"], "m")

    def test_phash_store_roundtrip(self):
        with PhashStore(self.phash_path) as store:
            store.save("m-a", [(0, "0000000000000001"), (1, "0000000000000002")])
            self.assertEqual(store.media_ids(), {"m-a"})
            self.assertEqual(len(store.rows()), 2)
            store.delete("m-a")
            self.assertEqual(store.media_ids(), set())
            self.assertEqual(store.rows(), [])

    def test_first_run_next_day_at_six(self):
        local = ZoneInfo("Europe/Rome")
        morning = datetime(2026, 1, 15, 5, 0, tzinfo=local).timestamp()
        first = datetime(2026, 1, 16, 6, 0, tzinfo=local).timestamp()

        self.assertIsNone(self.store.meta_get("dedupe_next_date"))
        self.assertFalse(self.recorder._dedupe.due(morning))
        self.assertEqual(self.store.meta_get("dedupe_next_date"), "2026-01-16")
        self.assertFalse(self.recorder._dedupe.due(first - 1))
        self.assertTrue(self.recorder._dedupe.due(first))
        self.assertEqual(
            [job for job in self.store.jobs() if job["kind"] == "dedupe"], [],
        )

    def test_fingerprint_progress_and_schedule(self):
        self._media("m-a", title="Alpha")
        self._media("m-b", title="Beta")
        observed = []

        def fake_frames(_path):
            jobs = [
                row for row in self.store.jobs()
                if row["kind"] == "dedupe" and row["stage"] == "fingerprinting"
            ]
            if jobs:
                job = jobs[0]
                observed.append((
                    job["stage"],
                    job["progress"],
                    job["snapshot"].get("processed"),
                    job["snapshot"].get("total"),
                ))
            return [(0, bytes(1024))]

        with patch("tivu.dedupe.iter_frames", side_effect=fake_frames):
            self.recorder._dedupe.run(now=self.now)

        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[0][0], "fingerprinting")
        self.assertEqual(observed[0][2:], (0, 2))
        self.assertEqual(observed[1][2:], (1, 2))
        jobs = [job for job in self.store.jobs() if job["kind"] == "dedupe"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["stage"], "ready")
        self.assertEqual(jobs[0]["snapshot"]["total"], 2)
        self.assertEqual(jobs[0]["snapshot"]["processed"], 2)
        self.assertEqual(
            len(self.store.job(jobs[0]["id"])["snapshot"]["deleted"]), 0,
        )
        next_date = date.fromisoformat(
            self.store.meta_get("dedupe_next_date"),
        )
        next_run = datetime.combine(
            next_date, clock_time(6), tzinfo=ZoneInfo("Europe/Rome"),
        ).timestamp()
        self.assertFalse(self.recorder._dedupe.due(next_run - 1))
        self.assertTrue(self.recorder._dedupe.due(next_run))

    def test_fingerprint_yields_while_encoding_active(self):
        self._media("m-a", title="Alpha")
        checks = []

        def busy():
            checks.append(True)
            return len(checks) == 1

        self.recorder._dedupe._busy = busy
        with (
            patch("tivu.dedupe.time.sleep") as sleep,
            patch("tivu.dedupe.iter_frames", return_value=[(0, bytes(1024))]),
        ):
            self.recorder._dedupe.run(now=self.now)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(len(checks), 2)

    def test_dedupe_deletes_duplicate_and_records_activity(self):
        first, second = self._seed_movie_pair()
        recordings = Path(self.config["storage"]["recordings_directory"])
        artwork = Path(self.config["storage"]["artwork_directory"]) / "posters"
        artwork.mkdir(parents=True, exist_ok=True)
        (artwork / "m-b.webp").write_bytes(b"poster")
        self.store.update_media(second["id"], poster_path="posters/m-b.webp")

        with self.assertLogs("tivu.dedupe", level="INFO") as logs:
            self.recorder._dedupe.run(now=self.now)

        self.assertTrue((recordings / "m-a.mp4").is_file())
        self.assertFalse((recordings / "m-b.mp4").exists())
        self.assertIsNone(self.store.media("m-b"))
        self.assertFalse((artwork / "m-b.webp").exists())
        with PhashStore(self.phash_path) as hashes:
            self.assertEqual(hashes.media_ids(), {"m-a"})

        job = next(row for row in self.store.jobs() if row["kind"] == "dedupe")
        self.assertEqual(job["stage"], "ready")
        deleted = job["snapshot"]["deleted"]
        self.assertEqual(len(deleted), 1)
        self.assertEqual(deleted[0]["media_id"], "m-b")
        self.assertEqual(deleted[0]["width"], 1280)
        self.assertEqual(deleted[0]["kept_media_id"], "m-a")
        self.assertEqual(deleted[0]["kept_width"], 1920)
        self.assertIn("Dedupe deleted", "\n".join(logs.output))

        activity = self.recorder.activity(now=time.time())
        row = next(row for row in activity["jobs"] if row["id"] == job["id"])
        self.assertEqual(row["kind"], "dedupe")
        self.assertEqual(row["stage"], "ready")
        self.assertEqual(row["deleted"][0]["title"], "Dup B")
        self.assertEqual(row["label"], "Finished")

    def test_playback_skip_and_manual_delete_hash_cleanup(self):
        first, second = self._seed_movie_pair()
        self.recorder.begin_playback(second["id"])
        self.recorder._dedupe.run(now=self.now)
        self.assertIsNotNone(self.store.media(second["id"]))
        job = next(row for row in self.store.jobs() if row["kind"] == "dedupe")
        self.assertEqual(job["snapshot"]["deleted"], [])
        self.assertEqual(job["snapshot"]["skipped"], 1)
        self.recorder.end_playback(second["id"])

        self.recorder.delete_media(first["id"], now=time.time())
        with PhashStore(self.phash_path) as hashes:
            self.assertNotIn(first["id"], hashes.media_ids())

    def test_active_dedupe_recovery_and_schema_version(self):
        self.store.create_job({
            "id": "d-active",
            "kind": "dedupe",
            "title": "Duplicate cleanup",
            "channel_id": "",
            "channel_name": "",
            "stream_url": "",
            "start": 0,
            "end": 0,
            "broadcast_start": 0,
            "broadcast_end": 0,
            "stage": "comparing",
            "created": self.now,
            "updated": self.now,
            "started": self.now,
        })
        self.assertEqual(self.recorder.activity(now=self.now)["jobs"][0]["stage"], "comparing")
        restarted = Recorder(self.config, self.store)
        job = self.store.job("d-active")
        self.assertEqual(job["stage"], "failed")
        self.assertIn("interrupted", job["error"].lower())
        self.assertEqual(restarted.status(now=self.now)["queue"]["failed"], 0)

        database = Path(self.config["storage"]["database"]).with_name("v7.sqlite")
        with closing(sqlite3.connect(database)) as old:
            old.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            old.execute("CREATE TABLE settings(id INTEGER PRIMARY KEY)")
            old.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY)")
            old.execute("CREATE TABLE media(id TEXT PRIMARY KEY)")
            old.execute("INSERT INTO meta VALUES('schema_version','7')")
            old.commit()
        with self.assertRaisesRegex(RuntimeError, "Use a new data directory"):
            Store(database)
