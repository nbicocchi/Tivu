"""Dedicated SQLite store for recording frame hashes."""

import sqlite3
from pathlib import Path

_DATABASE_TIMEOUT = 30
_SCHEMA = """
CREATE TABLE IF NOT EXISTS hashes (
    media_id TEXT NOT NULL,
    timestamp_s INTEGER NOT NULL,
    phash TEXT NOT NULL,
    PRIMARY KEY (media_id, timestamp_s)
) WITHOUT ROWID;
"""


class PhashStore:
    def __init__(self, path):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self._path, timeout=_DATABASE_TIMEOUT)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def close(self):
        self._db.close()

    def media_ids(self):
        rows = self._db.execute("SELECT DISTINCT media_id FROM hashes").fetchall()
        return {row["media_id"] for row in rows}

    def rows(self):
        rows = self._db.execute(
            "SELECT media_id,timestamp_s,phash FROM hashes "
            "ORDER BY media_id,timestamp_s"
        ).fetchall()
        return [dict(row) for row in rows]

    def save(self, media_id, hashes):
        with self._db:
            self._db.execute("DELETE FROM hashes WHERE media_id=?", (media_id,))
            self._db.executemany(
                "INSERT INTO hashes(media_id,timestamp_s,phash) VALUES(?,?,?)",
                ((media_id, timestamp, value) for timestamp, value in hashes),
            )

    def delete(self, media_id):
        with self._db:
            self._db.execute("DELETE FROM hashes WHERE media_id=?", (media_id,))
