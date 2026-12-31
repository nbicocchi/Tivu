"""Periodic fingerprinting and duplicate recording cleanup."""

import logging
import sqlite3
import time
import uuid
from datetime import date, datetime, time as clock_time, timedelta
from zoneinfo import ZoneInfo

from .domain import (
    DEDUPE_RUN_HOUR,
    Conflict,
    DedupeStage,
    JobKind,
    Status,
)
from .duplicates import VideoHashes, choose_delete, compare_all
from .fingerprint_driver import ExtractionError, iter_frames
from .phash import format_hash, frame_hash
from .phash_store import PhashStore

_LOG = logging.getLogger(__name__)
_META_KEY = "dedupe_next_date"
_JOB_TITLE = "Duplicate cleanup"
_JOB_PREFIX = "d-"
_YIELD_POLL_SECONDS = 1.0


class _Interrupted(Exception):
    pass


def _check_stop(stop):
    if stop is not None and stop.is_set():
        raise _Interrupted()


class DedupeService:
    def __init__(
        self, store, library, files, phash_path, busy=None, zone=None,
    ):
        self._store = store
        self._library = library
        self._files = files
        self._phash_path = phash_path
        self._busy = busy
        self._zone = zone or (lambda: ZoneInfo("UTC"))

    def _yield_encoding(self, stop):
        while self._busy is not None and self._busy():
            _check_stop(stop)
            if stop is not None:
                stop.wait(_YIELD_POLL_SECONDS)
            else:
                time.sleep(_YIELD_POLL_SECONDS)

    def _next_date(self, now):
        local = datetime.fromtimestamp(now, self._zone()).date()
        return (local + timedelta(days=1)).isoformat()

    def _scheduled_at(self, raw):
        try:
            day = date.fromisoformat(raw)
        except (TypeError, ValueError):
            return None
        zone = self._zone()
        return datetime.combine(
            day, clock_time(hour=DEDUPE_RUN_HOUR), tzinfo=zone,
        ).timestamp()

    def due(self, now):
        raw = self._store.meta_get(_META_KEY)
        due_at = self._scheduled_at(raw)
        if due_at is None:
            # Fresh install: first cleanup runs the next day at 06:00 local.
            self._store.meta_set(_META_KEY, self._next_date(now))
            return False
        return now >= due_at

    def tick(self, now=None, stop=None):
        now = time.time() if now is None else now
        if not self.due(now):
            return False
        self.run(now, stop=stop)
        return True

    def forget(self, media_id):
        try:
            with PhashStore(self._phash_path) as hashes:
                hashes.delete(media_id)
        except sqlite3.Error:
            _LOG.exception("Dedupe hash delete failed: media=%s", media_id)

    def run(self, now=None, stop=None):
        now = time.time() if now is None else now
        started = now
        job_id = _JOB_PREFIX + uuid.uuid4().hex[:20]
        snapshot = {
            "total": 0,
            "processed": 0,
            "deleted": [],
            "skipped": 0,
            "failed": 0,
        }
        self._store.create_job({
            "id": job_id,
            "kind": JobKind.DEDUPE.value,
            "title": _JOB_TITLE,
            "channel_id": "",
            "channel_name": "",
            "stream_url": "",
            "start": 0,
            "end": 0,
            "broadcast_start": 0,
            "broadcast_end": 0,
            "stage": DedupeStage.FINGERPRINTING.value,
            "snapshot": snapshot,
            "created": now,
            "updated": now,
            "started": now,
        })
        _LOG.info("Dedupe started: id=%s", job_id)
        try:
            self._fingerprint(job_id, snapshot, stop)
            self._compare_delete(job_id, snapshot, stop)
        except _Interrupted:
            self._fail(job_id, snapshot, "Dedupe interrupted by service stop")
            _LOG.warning("Dedupe interrupted: id=%s", job_id)
            return
        except Exception as error:
            self._fail(job_id, snapshot, f"Dedupe failed: {error}")
            _LOG.exception("Dedupe failed: id=%s", job_id)
            self._store.meta_set(_META_KEY, self._next_date(started))
            return

        finished = time.time()
        self._store.update_job(
            job_id,
            stage=Status.READY.value,
            progress=None,
            snapshot=snapshot,
            error="",
            outcome=finished,
            updated=finished,
        )
        self._store.meta_set(_META_KEY, self._next_date(started))
        _LOG.info(
            "Dedupe finished: id=%s analyzed=%d deleted=%d skipped=%d "
            "failed=%d duration=%.1fs",
            job_id, snapshot["total"], len(snapshot["deleted"]),
            snapshot["skipped"], snapshot["failed"], finished - started,
        )

    def _fail(self, job_id, snapshot, error):
        finished = time.time()
        self._store.update_job(
            job_id,
            stage=Status.FAILED.value,
            progress=None,
            snapshot=snapshot,
            error=str(error)[:500],
            outcome=finished,
            updated=finished,
        )

    def _fingerprint(self, job_id, snapshot, stop):
        rows = self._store.all_media()
        by_id = {row["id"]: row for row in rows}
        with PhashStore(self._phash_path) as hashes:
            known = hashes.media_ids()
            for orphan in sorted(known - set(by_id)):
                hashes.delete(orphan)

            pending = [
                row for row in rows
                if row["id"] not in known and self._file_path(row) is not None
            ]
            pending.sort(key=lambda row: (row["title"].casefold(), row["id"]))
            snapshot["total"] = len(pending)
            snapshot["processed"] = 0
            progress = 0.0 if pending else 100.0
            self._store.update_job(
                job_id,
                progress=progress,
                snapshot=snapshot,
                updated=time.time(),
            )
            _LOG.info(
                "Dedupe fingerprinting: id=%s pending=%d", job_id, len(pending),
            )

            for index, row in enumerate(pending, 1):
                _check_stop(stop)
                self._yield_encoding(stop)
                media_id = row["id"]
                try:
                    path = self._file_path(row)
                    if path is None:
                        raise ExtractionError("Recording file is missing")
                    entries = [
                        (timestamp, format_hash(frame_hash(frame)))
                        for timestamp, frame in iter_frames(path)
                    ]
                    if not entries:
                        raise ExtractionError("No frames extracted")
                    hashes.save(media_id, entries)
                except (ExtractionError, OSError, ValueError) as error:
                    snapshot["failed"] += 1
                    _LOG.warning(
                        "Dedupe fingerprint failed: id=%s media=%s title=%s error=%s",
                        job_id, media_id, row["title"], error,
                    )

                snapshot["processed"] = index
                progress = round(100.0 * index / len(pending), 1)
                self._store.update_job(
                    job_id,
                    progress=progress,
                    snapshot=snapshot,
                    updated=time.time(),
                )
                _LOG.info(
                    "Dedupe fingerprint: id=%s [%d/%d] media=%s title=%s",
                    job_id, index, len(pending), media_id, row["title"],
                )

        _LOG.info(
            "Dedupe fingerprint done: id=%s processed=%d failed=%d",
            job_id, snapshot["processed"], snapshot["failed"],
        )

    def _compare_delete(self, job_id, snapshot, stop):
        _check_stop(stop)
        self._store.update_job(
            job_id,
            stage=DedupeStage.COMPARING.value,
            progress=None,
            snapshot=snapshot,
            updated=time.time(),
        )
        _LOG.info("Dedupe comparing: id=%s", job_id)

        by_id = {row["id"]: row for row in self._store.all_media()}
        grouped = {}
        with PhashStore(self._phash_path) as hashes:
            for row in hashes.rows():
                if row["media_id"] not in by_id:
                    continue
                grouped.setdefault(row["media_id"], []).append({
                    "timestamp_s": row["timestamp_s"],
                    "phash": row["phash"],
                })
            videos = [
                VideoHashes.build(
                    media_id,
                    by_id[media_id]["title"],
                    by_id[media_id]["relative_path"],
                    frames,
                )
                for media_id, frames in sorted(grouped.items())
            ]
            pairs = compare_all(videos)
            _LOG.info(
                "Dedupe comparing: id=%s videos=%d candidates=%d",
                job_id, len(videos), len(pairs),
            )

            for first, second, _block, _offset in pairs:
                _check_stop(stop)
                left = by_id.get(first.media_id)
                right = by_id.get(second.media_id)
                if left is None or right is None:
                    snapshot["skipped"] += 1
                    continue
                if not self._file_exists(left) or not self._file_exists(right):
                    snapshot["skipped"] += 1
                    continue

                loser = choose_delete(left, right)
                if loser is None:
                    snapshot["skipped"] += 1
                    continue
                keep = right if loser["id"] == left["id"] else left
                try:
                    self._library.delete_media(loser["id"], time.time())
                except Conflict:
                    snapshot["skipped"] += 1
                    _LOG.info(
                        "Dedupe skipped playback: id=%s media=%s title=%s",
                        job_id, loser["id"], loser["title"],
                    )
                    continue
                except (KeyError, OSError):
                    snapshot["failed"] += 1
                    _LOG.exception(
                        "Dedupe delete failed: id=%s media=%s",
                        job_id, loser["id"],
                    )
                    continue

                try:
                    hashes.delete(loser["id"])
                except sqlite3.Error:
                    snapshot["failed"] += 1
                    _LOG.exception(
                        "Dedupe hash delete failed: id=%s media=%s",
                        job_id, loser["id"],
                    )

                by_id.pop(loser["id"], None)
                record = {
                    "media_id": loser["id"],
                    "title": loser["title"],
                    "file_name": loser["relative_path"],
                    "width": loser.get("width"),
                    "height": loser.get("height"),
                    "kept_media_id": keep["id"],
                    "kept_title": keep["title"],
                    "kept_file_name": keep["relative_path"],
                    "kept_width": keep.get("width"),
                    "kept_height": keep.get("height"),
                }
                snapshot["deleted"].append(record)
                self._store.update_job(
                    job_id, snapshot=snapshot, updated=time.time(),
                )
                _LOG.info(
                    "Dedupe deleted: id=%s media=%s title=%s file=%s "
                    "resolution=%sx%s kept_media=%s kept_title=%s "
                    "kept_resolution=%sx%s",
                    job_id, loser["id"], loser["title"], loser["relative_path"],
                    loser.get("width"), loser.get("height"),
                    keep["id"], keep["title"],
                    keep.get("width"), keep.get("height"),
                )

        self._store.update_job(
            job_id, snapshot=snapshot, updated=time.time(),
        )
        _LOG.info(
            "Dedupe search done: id=%s deleted=%d skipped=%d failed=%d",
            job_id, len(snapshot["deleted"]), snapshot["skipped"],
            snapshot["failed"],
        )

    def _file_path(self, row):
        try:
            path = self._files.resolve(row["relative_path"])
        except (FileNotFoundError, PermissionError):
            return None
        if not path.is_file() or path.is_symlink():
            return None
        return path

    def _file_exists(self, row):
        return self._file_path(row) is not None
