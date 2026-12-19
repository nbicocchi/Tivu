"""SQLite repository; callers use domain operations, not SQL."""

import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .channel_match import match_programmes
from .domain import (
    ChannelState,
    RecordingGroup,
    RecordingOrigin,
    Source,
    Status,
)

_DATABASE_TIMEOUT = 30
_LOG = logging.getLogger(__name__)
_RECOVERY_ERROR = "Daemon restarted; partial recording removed"
_EXPIRED_ERROR = "Recording window expired"
_AI_START_ERROR = "AI recording start elapsed while daemon was stopped"
_AI_QUERY_KEY = "ai_query"
_WRITE_TRANSACTION = "BEGIN IMMEDIATE"
_RESET_TABLES = (
    "recordings", "series_airings", "series", "programmes", "channels",
    "epg_programmes", "epg_channels", "disabled_channels", "preferences",
    "source_status", "ai_exclusions",
)
_RECORDINGS_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS recordings (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL,
        start REAL NOT NULL, end REAL NOT NULL,
        status TEXT NOT NULL DEFAULT '{Status.SCHEDULED.value}',
        file TEXT, error TEXT, created REAL NOT NULL,
        series_id INTEGER, programme_start REAL,
        origin TEXT NOT NULL DEFAULT '{RecordingOrigin.MANUAL.value}', ai_channel TEXT
    )
"""


class _AiQueue:
    """Domain queries bound to the caller's existing transaction."""

    def __init__(self, db):
        self._db = db

    def excluded(self, title, channel, window):
        return self._db.execute(
            "SELECT 1 FROM ai_exclusions WHERE title=? AND channel=? "
            "AND start BETWEEN ? AND ?",
            (" ".join(title.split()).casefold(), channel, *window),
        ).fetchone() is not None

    def channel_enabled(self, channel):
        return self._db.execute(
            "SELECT 1 FROM disabled_channels WHERE name=?", (channel,),
        ).fetchone() is None

    def covered(self, programme):
        return self._db.execute(
            "SELECT 1 FROM recordings WHERE name=? AND status IN (?,?) AND ("
            "(origin=? AND ai_channel=? AND status=? AND start<? AND end>?) OR "
            "(url=? AND start<=? AND end>=? AND origin!=?))",
            (programme["title"], Status.SCHEDULED, Status.RECORDING, RecordingOrigin.AI,
             programme["channel"], Status.RECORDING, programme["end"], programme["start"],
             programme["url"], programme["start"], programme["end"], RecordingOrigin.AI),
        ).fetchone() is not None

    def save(self, programme, start, end, now):
        pending = self._db.execute(
            "SELECT id FROM recordings WHERE origin=? AND ai_channel=? "
            "AND name=? AND status=?",
            (RecordingOrigin.AI, programme["channel"], programme["title"], Status.SCHEDULED),
        ).fetchone()
        values = (programme["url"], start, end, now, programme["start"])

        if pending:
            self._db.execute(
                "UPDATE recordings SET url=?,start=?,end=?,created=?,programme_start=?,"
                "error=NULL WHERE id=?",
                (*values, pending["id"]),
            )
            return

        self._db.execute(
            "INSERT INTO recordings"
            "(url,start,end,created,programme_start,name,origin,ai_channel) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (*values, programme["title"], RecordingOrigin.AI, programme["channel"]),
        )


class Store:
    def __init__(self, path):
        self._path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)

        with self._connect() as db:
            db.execute(_RECORDINGS_SCHEMA)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS channels (
                    id INTEGER PRIMARY KEY, name TEXT, epg_id TEXT, alias TEXT, url TEXT,
                    icon TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS disabled_channels (
                    name TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    name TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ai_exclusions (
                    title TEXT NOT NULL, channel TEXT NOT NULL, start REAL NOT NULL,
                    PRIMARY KEY(title,channel,start)
                );
                CREATE TABLE IF NOT EXISTS programmes (
                    id INTEGER PRIMARY KEY, channel TEXT, url TEXT, title TEXT,
                    description TEXT, start REAL, end REAL,
                    categories TEXT NOT NULL DEFAULT '[]',
                    subtitle TEXT NOT NULL DEFAULT '', year TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS epg_channels (
                    epg_id TEXT PRIMARY KEY NOT NULL, names TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS epg_programmes (
                    epg_id TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
                    start REAL NOT NULL, end REAL, categories TEXT NOT NULL,
                    subtitle TEXT NOT NULL, year TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_status (
                    name TEXT PRIMARY KEY, last_success REAL, last_attempt REAL, error TEXT
                );
                CREATE TABLE IF NOT EXISTS series (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL, channel TEXT NOT NULL,
                    UNIQUE(title,channel)
                );
                CREATE TABLE IF NOT EXISTS series_airings (
                    series_id INTEGER NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
                    PRIMARY KEY(series_id,start)
                );
            """)

            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS series_episode "
                "ON recordings(series_id,programme_start)"
            )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self._path, timeout=_DATABASE_TIMEOUT)
        connection.row_factory = sqlite3.Row

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _rows(self, query, parameters=()):
        with self._connect() as db:
            return [dict(row) for row in db.execute(query, parameters)]

    def ai_query(self):
        rows = self._rows("SELECT value FROM preferences WHERE name=?", (_AI_QUERY_KEY,))
        return rows[0]["value"] if rows else ""

    def reset(self):
        # Clear all application data atomically; retain IDs to reject stale actions.
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)

            for table in _RESET_TABLES:
                db.execute(f"DELETE FROM {table}")

    def save_ai_query(self, query):
        # Start each saved query with a fresh AI queue and no exclusions.
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)
            self._clear_ai(db)
            db.execute(
                "INSERT INTO preferences(name,value) VALUES(?,?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (_AI_QUERY_KEY, query),
            )

    def reset_ai(self):
        # Reset preferences, scheduled picks and exclusions atomically.
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)
            self._clear_ai(db)
            db.execute("DELETE FROM preferences WHERE name=?", (_AI_QUERY_KEY,))

    def _clear_ai(self, db):
        db.execute(
            "UPDATE recordings SET status=? WHERE origin=? AND status=?",
            (Status.CANCELLED, RecordingOrigin.AI, Status.SCHEDULED),
        )
        db.execute("DELETE FROM ai_exclusions")

    def recover(self, now):
        # The scheduler removes partial files before rescheduling interrupted captures.
        with self._connect() as db:
            db.execute(
                "UPDATE recordings SET status=?,error=? WHERE status=?",
                (Status.SCHEDULED, _RECOVERY_ERROR, Status.RECORDING),
            )
            # Do not launch overdue AI picks or resume their partial captures at startup.
            db.execute(
                "UPDATE recordings SET status=?,error=? "
                "WHERE origin=? AND status=? AND start<=?",
                (Status.MISSED, _AI_START_ERROR, RecordingOrigin.AI, Status.SCHEDULED, now),
            )

    def add_recording(self, name, url, start, end, created):
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO recordings(name,url,start,end,created) VALUES(?,?,?,?,?)",
                (name, url, start, end, created),
            )
            return cursor.lastrowid

    def cancel(self, recording_id):
        with self._connect() as db:
            result = db.execute(
                "UPDATE recordings SET status=? WHERE id=? AND status IN (?,?)",
                (Status.CANCELLED, recording_id, Status.SCHEDULED, Status.RECORDING),
            )

            if not result.rowcount:
                raise ValueError("Recording not found or no longer cancellable")

            self._save_ai_exclusions(db, db.execute(
                "SELECT * FROM recordings WHERE id=?", (recording_id,),
            ).fetchall())

    def _save_ai_exclusions(self, db, rows):
        # Keep broadcast identities after cancelled queue entries are pruned.
        for row in rows:
            if row["origin"] != RecordingOrigin.AI:
                continue

            title = " ".join(row["name"].split()).casefold()
            db.execute(
                "INSERT OR IGNORE INTO ai_exclusions(title,channel,start) VALUES(?,?,?)",
                (title, row["ai_channel"], row["programme_start"]),
            )

    @contextmanager
    def ai_queue(self):
        # Reconcile the entire queue in one write transaction.
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)
            yield _AiQueue(db)

    def series(self):
        return self._rows("SELECT * FROM series ORDER BY title,channel")

    def clear_recordings(self, group):
        # Clear one queue atomically; active captures and retained files are untouched.
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)

            if group == RecordingGroup.AI:
                self._save_ai_exclusions(db, db.execute(
                    "SELECT * FROM recordings WHERE origin=? AND status=?",
                    (RecordingOrigin.AI, Status.SCHEDULED),
                ).fetchall())

            if group in (RecordingGroup.RECURRING, RecordingGroup.MANUAL):
                db.execute(
                    "UPDATE recordings SET status=? WHERE series_id IN "
                    "(SELECT id FROM series) AND status=?",
                    (Status.CANCELLED, Status.SCHEDULED),
                )
                db.execute("DELETE FROM series")

            if group == RecordingGroup.RECURRING:
                return

            origin = RecordingOrigin.AI if group == RecordingGroup.AI else RecordingOrigin.MANUAL
            db.execute(
                "UPDATE recordings SET status=? WHERE status=? AND origin=? AND series_id IS NULL",
                (Status.CANCELLED, Status.SCHEDULED, origin),
            )

    def add_series(self, title, channel, padding, now):
        with self._connect() as db:
            match = db.execute(
                "SELECT 1 FROM programmes WHERE title=? AND channel=? AND end>? "
                "AND channel NOT IN (SELECT name FROM disabled_channels)",
                (title, channel, now),
            ).fetchone()

            if not match:
                raise ValueError("Programme not found on this channel")

            db.execute(
                "INSERT INTO series(title,channel) VALUES(?,?) "
                "ON CONFLICT(title,channel) DO NOTHING",
                (title, channel),
            )
            self._schedule_series(db, now, padding)
            return db.execute(
                "SELECT id FROM series WHERE title=? AND channel=?", (title, channel),
            ).fetchone()["id"]

    def delete_series(self, series_id):
        # Stop future episodes; leave running captures and recorded files intact.
        with self._connect() as db:
            result = db.execute("DELETE FROM series WHERE id=?", (series_id,))

            if not result.rowcount:
                raise ValueError("Recurring recording not found")

            db.execute("DELETE FROM series_airings WHERE series_id=?", (series_id,))
            db.execute(
                "UPDATE recordings SET status=? WHERE series_id=? AND status=?",
                (Status.CANCELLED, series_id, Status.SCHEDULED),
            )

    def _revise_series(self, db, programmes, now, padding):
        # Match pending episodes by rule and broadcast start before adding new airings.
        pending = db.execute(
            "SELECT r.*, s.channel FROM recordings r "
            "JOIN series s ON s.id=r.series_id WHERE r.status=? AND r.programme_start>?",
            (Status.SCHEDULED, now),
        ).fetchall()
        if not pending:
            return 0, 0

        guide = {
            (p["title"], p["channel"], p["start"]): p for p in programmes
            if p["end"] is not None and p["end"] > p["start"]
        }
        updated = removed = 0
        for row in pending:
            start = row["programme_start"]
            programme = guide.get((row["name"], row["channel"], start))
            if programme is None:
                # Forget the airing too: a later EPG may restore it.
                db.execute("DELETE FROM recordings WHERE id=?", (row["id"],))
                db.execute(
                    "DELETE FROM series_airings WHERE series_id=? AND start=?",
                    (row["series_id"], start),
                )
                removed += 1
                continue

            start = programme["start"] - padding["start"]
            end = programme["end"] + padding["end"]
            if (row["url"], row["start"], row["end"]) != (programme["url"], start, end):
                db.execute(
                    "UPDATE recordings SET url=?,start=?,end=? WHERE id=?",
                    (programme["url"], start, end, row["id"]),
                )
                db.execute(
                    "UPDATE series_airings SET end=? WHERE series_id=? AND start=?",
                    (end, row["series_id"], start),
                )
                updated += 1

        return updated, removed

    def _schedule_series(self, db, now, padding):
        # Retain airing identities after pruning history, until their window expires.
        db.execute(
            "DELETE FROM series_airings WHERE end<=? OR series_id NOT IN (SELECT id FROM series)",
            (now,),
        )
        added = db.execute(
            "INSERT OR IGNORE INTO recordings"
            "(name,url,start,end,created,series_id,programme_start) "
            "SELECT p.title,p.url,p.start-?,p.end+?,?,s.id,p.start "
            "FROM programmes p JOIN series s ON p.title=s.title AND p.channel=s.channel "
            "WHERE p.end>? AND p.end>p.start "
            "AND p.channel NOT IN (SELECT name FROM disabled_channels) AND NOT EXISTS ("
            "SELECT 1 FROM series_airings a WHERE a.series_id=s.id AND a.start=p.start) "
            "AND NOT EXISTS ("
            "SELECT 1 FROM recordings r WHERE r.name=p.title AND r.url=p.url "
            "AND r.start<=p.start AND r.end>=p.end "
            "AND (r.series_id IS NULL OR r.programme_start=p.start))",
            (padding["start"], padding["end"], now, now),
        ).rowcount
        db.execute(
            "INSERT OR IGNORE INTO series_airings "
            "SELECT series_id,programme_start,end FROM recordings "
            "WHERE series_id IN (SELECT id FROM series) AND programme_start IS NOT NULL AND end>?",
            (now,),
        )
        return added

    def recording(self, recording_id):
        rows = self._rows("SELECT * FROM recordings WHERE id=?", (recording_id,))
        return rows[0] if rows else None

    def recordings(self):
        return self._rows("SELECT * FROM recordings ORDER BY start DESC")

    def prune_recordings(self, active_ids=()):
        # Keep cancelled captures until their process exits; never remove video files.
        parameters = [Status.SCHEDULED, Status.RECORDING, *active_ids]
        query = "DELETE FROM recordings WHERE status NOT IN (?,?)"

        if active_ids:
            placeholders = ",".join("?" for _ in active_ids)
            query += f" AND id NOT IN ({placeholders})"

        with self._connect() as db:
            return [row["id"] for row in db.execute(query + " RETURNING id", parameters)]

    def due(self, now):
        return self._rows(
            "SELECT * FROM recordings WHERE status=? AND start<=? AND end>? ORDER BY start,id",
            (Status.SCHEDULED, now, now),
        )

    def expire(self, now):
        with self._connect() as db:
            db.execute(
                "UPDATE recordings SET status=?,error=? WHERE status=? AND end<=?",
                (Status.MISSED, _EXPIRED_ERROR, Status.SCHEDULED, now),
            )

    @contextmanager
    def claim(self, recording_id, filename):
        # Hold the claim through process creation to serialize cancellation.
        with self._connect() as db:
            result = db.execute(
                "UPDATE recordings SET status=?,file=?,error=NULL WHERE id=? AND status=? RETURNING *",
                (Status.RECORDING, filename, recording_id, Status.SCHEDULED),
            )
            row = result.fetchone()
            yield dict(row) if row else None

    def finish(self, recording_id, status, error=None):
        with self._connect() as db:
            db.execute(
                "UPDATE recordings SET status=?,error=? WHERE id=? AND status!=?",
                (status, error, recording_id, Status.CANCELLED),
            )

    def channels(self):
        return self._rows(
            "SELECT c.*, CASE WHEN d.name IS NULL THEN ? ELSE ? END AS state "
            "FROM channels c LEFT JOIN disabled_channels d ON c.name=d.name ORDER BY c.name",
            (ChannelState.ENABLED, ChannelState.DISABLED),
        )

    def set_channel_state(self, name, state, now, padding):
        # Store preferences separately so playlist replacement preserves them.
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM channels WHERE name=?", (name,)).fetchone():
                raise ValueError("Channel unavailable")

            if state == ChannelState.DISABLED:
                db.execute("INSERT OR IGNORE INTO disabled_channels(name) VALUES(?)", (name,))
                return

            db.execute("DELETE FROM disabled_channels WHERE name=?", (name,))
            self._schedule_series(db, now, padding)

    def programmes(self, now):
        rows = self._rows(
            "SELECT * FROM programmes WHERE COALESCE(end,start)>? "
            "AND channel NOT IN (SELECT name FROM disabled_channels) ORDER BY start,channel",
            (now,),
        )

        for row in rows:
            row["categories"] = json.loads(row["categories"])

        return rows

    def source_status(self):
        return self._rows("SELECT * FROM source_status")

    def _matched_guide(self, db, now):
        channels = db.execute("SELECT name,epg_id,alias,url FROM channels")
        definitions = {
            row["epg_id"]: json.loads(row["names"])
            for row in db.execute("SELECT epg_id,names FROM epg_channels")
        }
        entries = (
            {**row, "categories": json.loads(row["categories"])}
            for row in db.execute(
                "SELECT * FROM epg_programmes WHERE COALESCE(end,start)>?", (now,),
            )
        )
        return match_programmes(definitions, channels, entries)

    def save_channels(self, channels, attempted, padding):
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)
            db.execute("DELETE FROM channels")
            db.executemany(
                "INSERT INTO channels(name,epg_id,alias,url,icon) "
                "VALUES(:name,:epg_id,:alias,:url,:icon)",
                ({**row, "icon": row.get("icon", "")} for row in channels),
            )

            # Apply configured patterns through the same preferences as the GUI.
            db.executemany(
                "INSERT OR IGNORE INTO disabled_channels(name) VALUES(?)",
                ((row["name"],) for row in channels if row.get("state") == ChannelState.DISABLED),
            )
            changes = self._publish_guide(db, Source.CHANNELS, attempted, padding)

        self._log_series(*changes)

    def save_epg(self, definitions, programmes, attempted, padding):
        with self._connect() as db:
            db.execute(_WRITE_TRANSACTION)
            db.execute("DELETE FROM epg_programmes")
            db.execute("DELETE FROM epg_channels")
            db.executemany(
                "INSERT INTO epg_channels(epg_id,names) VALUES(?,?)",
                ((epg_id, json.dumps(names)) for epg_id, names in definitions.items()),
            )
            db.executemany(
                "INSERT INTO epg_programmes(epg_id,title,description,start,end,categories,subtitle,year) "
                "VALUES(:epg_id,:title,:description,:start,:end,:categories,:subtitle,:year)",
                ({**row, "categories": json.dumps(row["categories"])} for row in programmes),
            )
            changes = self._publish_guide(db, Source.EPG, attempted, padding)

        self._log_series(*changes)

    def _publish_guide(self, db, source, attempted, padding):
        # Publish the matched guide in the same transaction as its source.
        programmes = self._matched_guide(db, attempted)
        db.execute("DELETE FROM programmes")
        db.executemany(
            "INSERT INTO programmes(channel,url,title,description,start,end,categories,subtitle,year) "
            "VALUES(:channel,:url,:title,:description,:start,:end,:categories,:subtitle,:year)",
            ({**row, "categories": json.dumps(row["categories"])} for row in programmes),
        )
        db.execute(
            "INSERT INTO source_status VALUES(?,?,?,NULL) ON CONFLICT(name) "
            "DO UPDATE SET last_success=excluded.last_success,"
            "last_attempt=excluded.last_attempt,error=NULL",
            (source, attempted, attempted),
        )
        updated = removed = 0
        if source == Source.EPG:
            updated, removed = self._revise_series(db, programmes, attempted, padding)

        added = self._schedule_series(db, attempted, padding)
        return added, updated, removed

    def _log_series(self, added, updated, removed):
        if added or updated or removed:
            _LOG.info(
                "Recurring schedules refreshed: added=%d updated=%d removed=%d", added, updated, removed,
            )

    def fail_source(self, source, attempted, error):
        with self._connect() as db:
            db.execute(
                "INSERT INTO source_status(name,last_attempt,error) VALUES(?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET last_attempt=excluded.last_attempt,"
                "error=excluded.error",
                (source, attempted, error),
            )
