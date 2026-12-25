"""SQLite current-state repository; callers use domain operations, not SQL."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .domain import (
    ACTIVITY_RETENTION_SECONDS,
    BYTES_PER_GB,
    DEFAULT_EXPLORATION,
    DEFAULT_MAX_GB,
    DEFAULT_MAX_PARALLEL,
    DEFAULT_PADDING_SECONDS,
    Toggle,
)
from .genres import normalize_word

_SCHEMA_VERSION = 7
_DATABASE_TIMEOUT = 30
_WRITE = "BEGIN IMMEDIATE"
_RETENTION = ACTIVITY_RETENTION_SECONDS
_SETTINGS_COLUMNS = {
    "countries", "timezone", "auto_record", "query", "exploration",
    "storage_cap_bytes", "start_padding_seconds",
    "end_padding_seconds", "max_parallel", "theme", "ai_provider", "ai_model",
    "ai_endpoint", "guide_refresh_pending", "revision", "created", "updated",
}
_JOB_COLUMNS = {
    "programme_id", "title", "channel_id", "channel_name", "country", "origin",
    "mode", "series_rule_id", "stream_url", "snapshot", "start", "end",
    "broadcast_start", "broadcast_end", "stage", "progress", "encoder", "error",
    "attempts", "temp_path", "media_id", "created", "updated", "started",
    "outcome", "stopped",
}
_MEDIA_COLUMNS = {
    "origin_job_id", "relative_path", "size", "duration", "width", "height",
    "video_codec", "audio_codec", "pixel_format", "title", "original_title",
    "release_year", "synopsis", "genres", "language",
    "channel_id", "channel_name", "country", "recorded_at", "added_at",
    "broadcast_start", "broadcast_end", "poster_path", "origin", "resume_position",
    "playback_completed", "favorite_until", "series_key", "series_title",
    "season", "episode", "state", "search_text", "progress_updated_at", "updated_at",
    "epg_snapshot",
}


class RevisionConflict(RuntimeError):
    pass


def _connect(path):
    connection = sqlite3.connect(path, timeout=_DATABASE_TIMEOUT)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.create_function("fold", 1, normalize_word, deterministic=True)
    return connection


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode_channel(row):
    row = dict(row)
    try:
        row["streams"] = json.loads(row.get("streams") or "[]")
    except ValueError:
        row["streams"] = []
    return row


def _decode_programme(row):
    row = dict(row)
    try:
        row["categories"] = json.loads(row.get("categories") or "[]")
    except ValueError:
        row["categories"] = []
    return row


def _decode_media(row):
    row = dict(row)
    try:
        value = json.loads(row.get("genres") or "[]")
        row["genres"] = value if isinstance(value, list) else []
    except ValueError:
        row["genres"] = []
    try:
        value = json.loads(row.get("epg_snapshot") or "{}")
        row["epg_snapshot"] = value if isinstance(value, dict) else {}
    except ValueError:
        row["epg_snapshot"] = {}
    return row


def _decode_job(row):
    row = dict(row)
    try:
        snapshot = json.loads(row.get("snapshot") or "null")
    except ValueError:
        snapshot = None
    row["snapshot"] = snapshot if isinstance(snapshot, dict) else {}
    return row


class Store:
    def __init__(self, path):
        self._path = str(path)
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._check_database()
        with self._write() as db:
            self._create_schema(db)
            self._upgrade_schema(db)
            db.execute(
                "INSERT INTO meta(key,value) VALUES('schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(_SCHEMA_VERSION),),
            )

    @staticmethod
    def _upgrade_schema(db):
        stored = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if stored and int(stored[0]) > _SCHEMA_VERSION:
            raise RuntimeError("Database was created by a newer version of Tivu")
        columns = {row[1] for row in db.execute("PRAGMA table_info(media)")}
        if "epg_snapshot" not in columns:
            db.execute("ALTER TABLE media ADD COLUMN epg_snapshot TEXT NOT NULL DEFAULT '{}'")
        if "progress_updated_at" not in columns:
            db.execute("ALTER TABLE media ADD COLUMN progress_updated_at REAL NOT NULL DEFAULT 0")
            db.execute("UPDATE media SET progress_updated_at=updated_at WHERE updated_at>0")
        settings_columns = {row[1] for row in db.execute("PRAGMA table_info(settings)")}
        for column in ("metadata_language", "tmdb_enabled"):
            if column in settings_columns:
                try:
                    db.execute(f"ALTER TABLE settings DROP COLUMN {column}")
                except sqlite3.OperationalError:
                    pass
        db.execute("DROP TABLE IF EXISTS metadata_cache")

    def _check_database(self):
        path = Path(self._path).resolve()
        if not path.exists():
            return
        # Reject foreign schemas before opening a writable connection.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                return
            if {"meta", "settings", "jobs", "media"} <= tables:
                version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if version:
                    return
        raise RuntimeError("This database is not from Tivu Next. Use a new data directory.")

    @contextmanager
    def _write(self):
        connection = _connect(self._path)
        try:
            connection.execute(_WRITE)
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextmanager
    def _read(self):
        connection = _connect(self._path)
        try:
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _create_schema(db):
        schema = """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY CHECK(id=1),
                countries TEXT NOT NULL DEFAULT '[]',
                timezone TEXT NOT NULL DEFAULT 'Europe/Rome',
                auto_record INTEGER NOT NULL DEFAULT 1,
                query TEXT NOT NULL DEFAULT '',
                exploration INTEGER NOT NULL DEFAULT 30,
                storage_cap_bytes INTEGER NOT NULL DEFAULT 100000000000,
                start_padding_seconds REAL NOT NULL DEFAULT 120,
                end_padding_seconds REAL NOT NULL DEFAULT 120,
                max_parallel INTEGER NOT NULL DEFAULT 4,
                theme TEXT NOT NULL DEFAULT 'system',
                ai_provider TEXT NOT NULL DEFAULT 'openai-compatible',
                ai_model TEXT NOT NULL DEFAULT '',
                ai_endpoint TEXT NOT NULL DEFAULT '',
                guide_refresh_pending INTEGER NOT NULL DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 1,
                created REAL NOT NULL DEFAULT 0,
                updated REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS channels (
                id TEXT PRIMARY KEY,
                upstream_id TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL,
                country TEXT NOT NULL DEFAULT '',
                streams TEXT NOT NULL DEFAULT '[]',
                logo_path TEXT NOT NULL DEFAULT '',
                logo_source TEXT NOT NULL DEFAULT '',
                guide_id TEXT NOT NULL DEFAULT '',
                guide_site TEXT NOT NULL DEFAULT '',
                guide_site_id TEXT NOT NULL DEFAULT '',
                guide_lang TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'enabled',
                updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS channels_country ON channels(country);
            CREATE INDEX IF NOT EXISTS channels_guide ON channels(guide_id);
            CREATE TABLE IF NOT EXISTS programmes (
                id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                start REAL NOT NULL,
                end REAL NOT NULL,
                title TEXT NOT NULL,
                original_title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                categories TEXT NOT NULL DEFAULT '[]',
                language TEXT NOT NULL DEFAULT '',
                subtitle TEXT NOT NULL DEFAULT '',
                season INTEGER,
                episode INTEGER,
                episode_num TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS programmes_start ON programmes(start);
            CREATE INDEX IF NOT EXISTS programmes_channel ON programmes(channel_id, start);
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                programme_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                channel_name TEXT NOT NULL,
                country TEXT NOT NULL DEFAULT '',
                origin TEXT NOT NULL DEFAULT 'manual',
                mode TEXT NOT NULL DEFAULT 'once',
                series_rule_id TEXT NOT NULL DEFAULT '',
                stream_url TEXT NOT NULL,
                snapshot TEXT NOT NULL DEFAULT '{}',
                start REAL NOT NULL,
                end REAL NOT NULL,
                broadcast_start REAL NOT NULL,
                broadcast_end REAL NOT NULL,
                stage TEXT NOT NULL DEFAULT 'scheduled',
                progress REAL,
                encoder TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0,
                temp_path TEXT NOT NULL DEFAULT '',
                media_id TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL,
                updated REAL NOT NULL,
                started REAL,
                outcome REAL,
                stopped INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS jobs_stage ON jobs(stage);
            CREATE INDEX IF NOT EXISTS jobs_start ON jobs(start);
            CREATE INDEX IF NOT EXISTS jobs_outcome ON jobs(outcome);
            CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_airing
                ON jobs(programme_id, broadcast_start)
                WHERE programme_id != '' AND stage IN
                ('scheduled','recording','verifying','encoding','enriching');
            CREATE TABLE IF NOT EXISTS series_rules (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                channel_name TEXT NOT NULL,
                country TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL,
                updated REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_exclusions (
                title TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                broadcast_start REAL NOT NULL,
                expires_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(title, channel_id, broadcast_start)
            );
            CREATE TABLE IF NOT EXISTS media (
                id TEXT PRIMARY KEY,
                origin_job_id TEXT NOT NULL UNIQUE,
                relative_path TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                duration REAL NOT NULL DEFAULT 0,
                width INTEGER,
                height INTEGER,
                video_codec TEXT NOT NULL DEFAULT 'h264',
                audio_codec TEXT NOT NULL DEFAULT '',
                pixel_format TEXT NOT NULL DEFAULT 'yuv420p',
                title TEXT NOT NULL,
                original_title TEXT NOT NULL DEFAULT '',
                release_year INTEGER,
                synopsis TEXT NOT NULL DEFAULT '',
                genres TEXT NOT NULL DEFAULT '["Other"]',
                language TEXT NOT NULL DEFAULT '',
                channel_id TEXT NOT NULL DEFAULT '',
                channel_name TEXT NOT NULL DEFAULT '',
                country TEXT NOT NULL DEFAULT '',
                recorded_at REAL NOT NULL,
                added_at REAL NOT NULL,
                broadcast_start REAL,
                broadcast_end REAL,
                poster_path TEXT NOT NULL DEFAULT '',
                origin TEXT NOT NULL DEFAULT 'manual',
                resume_position REAL NOT NULL DEFAULT 0,
                playback_completed INTEGER NOT NULL DEFAULT 0,
                favorite_until REAL,
                series_key TEXT NOT NULL DEFAULT '',
                series_title TEXT NOT NULL DEFAULT '',
                season INTEGER,
                episode INTEGER,
                state TEXT NOT NULL DEFAULT 'ready',
                search_text TEXT NOT NULL DEFAULT '',
                epg_snapshot TEXT NOT NULL DEFAULT '{}',
                progress_updated_at REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS media_added ON media(added_at);
            CREATE INDEX IF NOT EXISTS media_recorded ON media(recorded_at);
            CREATE INDEX IF NOT EXISTS media_series ON media(series_key);
            CREATE INDEX IF NOT EXISTS media_ready ON media(state);
            CREATE TABLE IF NOT EXISTS source_status (
                name TEXT PRIMARY KEY,
                last_success REAL,
                last_attempt REAL,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS credentials (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)

    # ---- metadata / settings -------------------------------------------------

    def credential(self, key):
        with self._read() as db:
            row = db.execute(
                "SELECT value FROM credentials WHERE key=?", (key,),
            ).fetchone()
        return row["value"] if row else ""

    def set_credential(self, key, value):
        with self._write() as db:
            db.execute(
                "INSERT INTO credentials(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def meta_get(self, key, default=None):
        with self._read() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key, value):
        with self._write() as db:
            db.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def settings(self):
        with self._read() as db:
            row = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
        if row is None:
            return None
        data = dict(row)
        data.pop("metadata_language", None)
        data.pop("tmdb_enabled", None)
        data["countries"] = json.loads(data.get("countries") or "[]")
        data["auto_record"] = bool(data["auto_record"])
        data["guide_refresh_pending"] = bool(data["guide_refresh_pending"])
        return data

    def init_settings(self, now):
        with self._write() as db:
            db.execute(
                "INSERT INTO settings(id,timezone,exploration,storage_cap_bytes,"
                "start_padding_seconds,end_padding_seconds,max_parallel,created,updated) "
                "VALUES(1,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                (
                    "Europe/Rome", DEFAULT_EXPLORATION, DEFAULT_MAX_GB * BYTES_PER_GB,
                    DEFAULT_PADDING_SECONDS, DEFAULT_PADDING_SECONDS, DEFAULT_MAX_PARALLEL,
                    now, now,
                ),
            )

    def save_settings_fields(self, fields, now):
        clean = {key: value for key, value in fields.items() if key in _SETTINGS_COLUMNS}
        if not clean:
            return
        if "countries" in clean:
            clean["countries"] = _json(clean["countries"])
        if "auto_record" in clean:
            clean["auto_record"] = int(bool(clean["auto_record"]))
        if "guide_refresh_pending" in clean:
            clean["guide_refresh_pending"] = int(bool(clean["guide_refresh_pending"]))
        clean["updated"] = now
        assignments = ", ".join(f"{key}=?" for key in clean)
        with self._write() as db:
            if db.execute("SELECT 1 FROM settings WHERE id=1").fetchone() is None:
                return
            db.execute(
                f"UPDATE settings SET {assignments} WHERE id=1", (*clean.values(),),
            )

    def save_settings(self, fields, expected_revision, now):
        clean = {key: value for key, value in fields.items() if key in _SETTINGS_COLUMNS}
        if "countries" in clean:
            clean["countries"] = _json(clean["countries"])
        if "auto_record" in clean:
            clean["auto_record"] = int(bool(clean["auto_record"]))
        if "guide_refresh_pending" in clean:
            clean["guide_refresh_pending"] = int(bool(clean["guide_refresh_pending"]))
        with self._write() as db:
            row = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if row is None:
                raise RuntimeError("Settings unavailable")
            if int(row["revision"]) != int(expected_revision):
                raise RevisionConflict("Settings changed; reload before saving")
            clean["updated"] = now
            clean["revision"] = int(row["revision"]) + 1
            assignments = ", ".join(f"{key}=?" for key in clean)
            db.execute(
                f"UPDATE settings SET {assignments} WHERE id=1",
                (*clean.values(),),
            )
        return self.settings()

    # ---- channels / programmes ----------------------------------------------

    def save_channels(self, channels, now):
        with self._write() as db:
            logos = {
                (row["id"], row["logo_source"]): row["logo_path"]
                for row in db.execute("SELECT id,logo_source,logo_path FROM channels")
            }
            states = {
                row["id"]: row["state"]
                for row in db.execute("SELECT id,state FROM channels")
            }
            db.execute("DELETE FROM channels")
            db.executemany(
                "INSERT INTO channels(id,upstream_id,name,country,streams,logo_path,"
                "logo_source,guide_id,guide_site,guide_site_id,guide_lang,state,updated_at) "
                "VALUES(:id,:upstream_id,:name,:country,:streams,:logo_path,:logo_source,"
                ":guide_id,:guide_site,:guide_site_id,:guide_lang,:state,:updated_at)",
                (
                    {
                        "id": row["id"], "upstream_id": row.get("upstream_id", ""),
                        "name": row["name"], "country": row.get("country", ""),
                        "streams": _json(row.get("streams", [])),
                        "logo_path": row.get("logo_path") or logos.get((row["id"], row.get("logo_source", "")), ""),
                        "logo_source": row.get("logo_source", ""),
                        "guide_id": row.get("guide_id", ""),
                        "guide_site": row.get("guide_site", ""),
                        "guide_site_id": row.get("guide_site_id", ""),
                        "guide_lang": row.get("guide_lang", ""),
                        "state": states.get(row["id"], row.get("state", "enabled")),
                        "updated_at": now,
                    }
                    for row in channels
                ),
            )
            db.execute(
                "DELETE FROM programmes WHERE channel_id NOT IN (SELECT id FROM channels)"
            )

    def channels(self, country=None):
        with self._read() as db:
            if country:
                rows = db.execute(
                    "SELECT * FROM channels WHERE country=? ORDER BY name COLLATE NOCASE,id",
                    (country,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM channels ORDER BY name COLLATE NOCASE,id"
                ).fetchall()
        return [_decode_channel(row) for row in rows]

    def channel(self, channel_id):
        with self._read() as db:
            row = db.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
        return _decode_channel(row) if row else None

    def set_channel_state(self, channel_id, state, now):
        if state not in ("enabled", "disabled"):
            raise ValueError("Invalid channel state")
        with self._write() as db:
            db.execute(
                "UPDATE channels SET state=?, updated_at=? WHERE id=?",
                (state, now, channel_id),
            )
            row = db.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
        return _decode_channel(row) if row else None

    def replace_programmes(self, programmes, now):
        with self._write() as db:
            db.execute("DELETE FROM programmes")
            db.executemany(
                "INSERT INTO programmes(id,channel_id,start,end,title,original_title,"
                "description,year,categories,language,subtitle,season,episode,"
                "episode_num,updated_at) VALUES(:id,:channel_id,:start,:end,:title,"
                ":original_title,:description,:year,:categories,:language,:subtitle,"
                ":season,:episode,:episode_num,:updated_at)",
                (
                    {
                        "id": row["id"],
                        "channel_id": row["channel_id"],
                        "start": row["start"], "end": row["end"],
                        "title": row["title"],
                        "original_title": row.get("original_title", ""),
                        "description": row.get("description", ""),
                        "year": str(row.get("year") or ""),
                        "categories": _json(row.get("categories", [])),
                        "language": row.get("language", ""),
                        "subtitle": row.get("subtitle", ""),
                        "season": row.get("season"),
                        "episode": row.get("episode"),
                        "episode_num": row.get("episode_num", ""),
                        "updated_at": now,
                    }
                    for row in programmes
                ),
            )

    def purge_expired_programmes(self, now):
        with self._write() as db:
            result = db.execute("DELETE FROM programmes WHERE end<=?", (now,))
            return result.rowcount

    def programme(self, programme_id):
        with self._read() as db:
            row = db.execute(
                "SELECT p.*, c.name AS channel_name, c.country, c.logo_path, "
                "c.guide_id, c.state AS channel_state, c.streams AS channel_streams "
                "FROM programmes p LEFT JOIN channels c ON c.id=p.channel_id WHERE p.id=?",
                (programme_id,),
            ).fetchone()
        if row is None:
            return None
        result = _decode_programme(row)
        result["channel_name"] = result.get("channel_name") or result.get("channel_id")
        result["country"] = result.get("country") or ""
        result["streams"] = json.loads(result.pop("channel_streams") or "[]")
        return result

    def guide_rows(
        self,
        *,
        now,
        start_min=None,
        start_max=None,
        country="",
        channel="",
        search="",
        category="",
        scheduled_only=Toggle.OFF,
        live_only=Toggle.OFF,
        pagination=None,
    ):
        clauses = ["COALESCE(p.end,p.start)>?", "c.id IS NOT NULL", "c.state='enabled'"]
        params = [now]
        if live_only is Toggle.ON:
            clauses.append("p.start<=?")
            params.append(now)
        if start_min is not None:
            clauses.append("p.start>=?")
            params.append(start_min)
        if start_max is not None:
            clauses.append("p.start<?")
            params.append(start_max)
        if country:
            clauses.append("c.country=?")
            params.append(country)
        if channel:
            clauses.append("p.channel_id=?")
            params.append(channel)
        if search:
            clauses.append(
                "(fold(p.title) LIKE ? ESCAPE '\\' OR fold(p.description) LIKE ? ESCAPE '\\' "
                "OR fold(p.subtitle) LIKE ? ESCAPE '\\')"
            )
            like = "%" + _escape_like(normalize_word(search)) + "%"
            params.extend([like, like, like])
        if category:
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(p.categories) WHERE value=?)"
            )
            params.append(category)
        if scheduled_only is Toggle.ON:
            clauses.append(
                "EXISTS (SELECT 1 FROM jobs j WHERE j.stage IN "
                "('scheduled','recording','verifying','encoding','enriching') AND "
                "(j.programme_id=p.id OR (j.channel_id=p.channel_id AND "
                "j.broadcast_start=p.start AND j.title=p.title)))"
            )
        selection = (
            "FROM programmes p JOIN channels c ON c.id=p.channel_id WHERE "
            + " AND ".join(clauses)
        )
        query = (
            "SELECT p.*, c.name AS channel_name, c.country, c.logo_path, c.state AS channel_state "
            + selection
            + " ORDER BY p.start, p.channel_id, p.id"
        )
        with self._read() as db:
            if pagination is not None:
                db.execute("BEGIN")
                total = db.execute("SELECT COUNT(*) " + selection, params).fetchone()[0]
                rows = db.execute(query + " LIMIT ? OFFSET ?", (*params, *pagination)).fetchall()
                return [_decode_programme(row) for row in rows], total
            rows = db.execute(query, params).fetchall()
        return [_decode_programme(row) for row in rows]

    def categories_in_use(self, now):
        with self._read() as db:
            rows = db.execute(
                "SELECT DISTINCT value AS category FROM programmes p "
                "JOIN channels c ON c.id=p.channel_id AND c.state='enabled', "
                "json_each(p.categories) "
                "WHERE p.end>? AND value != '' ORDER BY category",
                (now,),
            ).fetchall()
        return [row["category"] for row in rows]

    # ---- jobs ----------------------------------------------------------------

    def create_job(self, job):
        values = {
            key: job.get(key) for key in _JOB_COLUMNS if key in job
        }
        values["id"] = job["id"]
        values["snapshot"] = _json(job.get("snapshot") or {})
        keys = list(values)
        sql = (
            f"INSERT OR IGNORE INTO jobs({','.join(keys)}) "
            f"VALUES({','.join('?' for _ in keys)})"
        )
        with self._write() as db:
            cursor = db.execute(sql, tuple(values[key] for key in keys))
            inserted = cursor.rowcount > 0
            row = None
            if not inserted and job.get("programme_id"):
                row = db.execute(
                    "SELECT * FROM jobs WHERE programme_id=? AND broadcast_start=? "
                    "AND stage IN ('scheduled','recording','verifying','encoding',"
                    "'enriching') ORDER BY created DESC LIMIT 1",
                    (job["programme_id"], job["broadcast_start"]),
                ).fetchone()
            if not inserted and row is None:
                row = db.execute(
                    "SELECT * FROM jobs WHERE id=?", (job.get("id"),)
                ).fetchone()
        return inserted, (_decode_job(row) if row else None)

    def job(self, job_id):
        with self._read() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode_job(row) if row else None

    def jobs(self):
        with self._read() as db:
            rows = db.execute(
                "SELECT * FROM jobs ORDER BY created DESC, id DESC"
            ).fetchall()
        return [_decode_job(row) for row in rows]

    def jobs_by_stage(self, *stages):
        if not stages:
            return []
        placeholders = ",".join("?" for _ in stages)
        with self._read() as db:
            rows = db.execute(
                f"SELECT * FROM jobs WHERE stage IN ({placeholders}) ORDER BY start,id",
                stages,
            ).fetchall()
        return [_decode_job(row) for row in rows]

    def update_job(self, job_id, **fields):
        clean = {key: value for key, value in fields.items() if key in _JOB_COLUMNS}
        if "snapshot" in clean:
            clean["snapshot"] = _json(clean["snapshot"])
        if "stopped" in clean:
            clean["stopped"] = int(bool(clean["stopped"]))
        if not clean:
            return self.job(job_id)
        assignments = ", ".join(f"{key}=?" for key in clean)
        with self._write() as db:
            db.execute(
                f"UPDATE jobs SET {assignments} WHERE id=?",
                (*clean.values(), job_id),
            )
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode_job(row) if row else None

    def update_job_if(self, job_id, allowed_stages, **fields):
        clean = {key: value for key, value in fields.items() if key in _JOB_COLUMNS}
        if "snapshot" in clean:
            clean["snapshot"] = _json(clean["snapshot"])
        placeholders = ",".join("?" for _ in allowed_stages)
        assignments = ", ".join(f"{key}=?" for key in clean)
        with self._write() as db:
            cursor = db.execute(
                f"UPDATE jobs SET {assignments} WHERE id=? AND stage IN ({placeholders})",
                (*clean.values(), job_id, *allowed_stages),
            )
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return (_decode_job(row) if row and cursor.rowcount else None)

    def cancel_job(self, job_id):
        with self._write() as db:
            row = db.execute(
                "SELECT * FROM jobs WHERE id=? AND stage='scheduled'", (job_id,),
            ).fetchone()
            if row:
                db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        return _decode_job(row) if row else None

    def prune_activity(self, now):
        cutoff = now - _RETENTION
        with self._write() as db:
            rows = db.execute(
                "SELECT id, temp_path FROM jobs WHERE stage IN ('ready','failed') "
                "AND COALESCE(outcome, updated) <= ?",
                (cutoff,),
            ).fetchall()
            if rows:
                db.execute(
                    "DELETE FROM jobs WHERE id IN "
                    "(SELECT id FROM jobs WHERE stage IN ('ready','failed') "
                    "AND COALESCE(outcome, updated) <= ?)",
                    (cutoff,),
                )
        return [dict(row) for row in rows]

    def job_counts(self):
        with self._read() as db:
            rows = db.execute(
                "SELECT stage, COUNT(*) AS count FROM jobs GROUP BY stage"
            ).fetchall()
        return {row["stage"]: row["count"] for row in rows}

    def active_media_paths(self):
        with self._read() as db:
            rows = db.execute(
                "SELECT id, temp_path FROM jobs WHERE stage IN "
                "('recording','verifying','encoding','enriching')"
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- series rules / exclusions ------------------------------------------

    def create_rule(self, rule):
        with self._write() as db:
            db.execute(
                "INSERT INTO series_rules(id,title,channel_id,channel_name,country,"
                "created,updated) VALUES(:id,:title,:channel_id,:channel_name,:country,"
                ":created,:updated)",
                rule,
            )
        return rule

    def rules(self):
        with self._read() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM series_rules ORDER BY created"
            )]

    def rule(self, rule_id):
        with self._read() as db:
            row = db.execute(
                "SELECT * FROM series_rules WHERE id=?", (rule_id,)
            ).fetchone()
        return dict(row) if row else None

    def delete_rule(self, rule_id):
        with self._write() as db:
            existing = db.execute(
                "SELECT 1 FROM series_rules WHERE id=?", (rule_id,)
            ).fetchone()
            if not existing:
                return False
            db.execute("DELETE FROM series_rules WHERE id=?", (rule_id,))
            db.execute(
                "DELETE FROM jobs WHERE series_rule_id=? AND stage='scheduled'",
                (rule_id,),
            )
        return True

    def add_exclusion(self, title, channel_id, broadcast_start, expires_at):
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO ai_exclusions(title,channel_id,broadcast_start,"
                "expires_at) VALUES(?,?,?,?)",
                (" ".join(str(title).split()).casefold(), channel_id, broadcast_start, expires_at),
            )

    def excluded(self, title, channel_id, broadcast_start, window, now=None):
        now = time.time() if now is None else now
        with self._read() as db:
            row = db.execute(
                "SELECT 1 FROM ai_exclusions WHERE title=? AND channel_id=? "
                "AND broadcast_start BETWEEN ? AND ? AND expires_at>?",
                (
                    " ".join(str(title).split()).casefold(), channel_id,
                    broadcast_start - window, broadcast_start + window, now,
                ),
            ).fetchone()
        return row is not None

    def prune_exclusions(self, now):
        with self._write() as db:
            db.execute("DELETE FROM ai_exclusions WHERE expires_at<=?", (now,))

    # ---- media ---------------------------------------------------------------

    def insert_media(self, media):
        values = {key: media.get(key) for key in _MEDIA_COLUMNS if key in media}
        for key in ("genres", "epg_snapshot"):
            if key in values:
                values[key] = _json(values[key])
        keys = list(values)
        with self._write() as db:
            cursor = db.execute(
                f"INSERT OR IGNORE INTO media(id,{','.join(keys)}) "
                f"VALUES(?,{','.join('?' for _ in keys)})",
                (media["id"], *(values[key] for key in keys)),
            )
            row = db.execute("SELECT * FROM media WHERE id=?", (media["id"],)).fetchone()
        return cursor.rowcount > 0, (_decode_media(row) if row else None)

    def media_by_job(self, job_id):
        with self._read() as db:
            row = db.execute(
                "SELECT * FROM media WHERE origin_job_id=?", (job_id,)
            ).fetchone()
        return _decode_media(row) if row else None

    def media(self, media_id):
        with self._read() as db:
            row = db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
        return _decode_media(row) if row else None

    def all_media(self):
        with self._read() as db:
            rows = db.execute(
                "SELECT * FROM media WHERE state='ready' ORDER BY added_at DESC, id DESC"
            ).fetchall()
        return [_decode_media(row) for row in rows]

    def media_page(self, collection, genre, text, now, limit, offset):
        clauses = ["state='ready'"]
        params = []
        order = "added_at DESC,id"
        if collection == "favorites":
            clauses.append("favorite_until>?")
            params.append(now)
        elif collection == "continue":
            clauses.append("resume_position>0 AND playback_completed=0")
            order = "progress_updated_at DESC,id"
        elif collection == "discover":
            clauses.append("origin='explore'")
        if genre:
            clauses.append("EXISTS (SELECT 1 FROM json_each(media.genres) WHERE value=?)")
            params.append(genre)
        if text:
            clauses.append(
                "instr(fold(title || ' ' || original_title || ' ' || genres "
                "|| ' ' || COALESCE(release_year,'') || ' ' || synopsis "
                "|| ' ' || channel_name || ' ' || country), ?) > 0"
            )
            params.append(text)
            if collection != "continue":
                order = "fold(title),title,id"
        selection = " FROM media WHERE " + " AND ".join(clauses)
        with self._read() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*)" + selection, params).fetchone()[0]
            rows = db.execute(
                f"SELECT *{selection} ORDER BY {order} LIMIT ? OFFSET ?", (*params, limit, offset),
            ).fetchall()
        return [_decode_media(row) for row in rows], total

    def update_media(self, media_id, **fields):
        clean = {key: value for key, value in fields.items() if key in _MEDIA_COLUMNS}
        if "genres" in clean:
            clean["genres"] = _json(clean["genres"])
        if "epg_snapshot" in clean:
            clean["epg_snapshot"] = _json(clean["epg_snapshot"])
        if "playback_completed" in clean:
            clean["playback_completed"] = int(bool(clean["playback_completed"]))
        if not clean:
            return self.media(media_id)
        assignments = ", ".join(f"{key}=?" for key in clean)
        with self._write() as db:
            db.execute(
                f"UPDATE media SET {assignments} WHERE id=?",
                (*clean.values(), media_id),
            )
            row = db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
        return _decode_media(row) if row else None

    def delete_media(self, media_id):
        with self._write() as db:
            row = db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
            if row:
                db.execute("DELETE FROM media WHERE id=?", (media_id,))
        return _decode_media(row) if row else None

    # ---- sources -------------------------------------------------------------

    def save_channel_logo(self, channel_id, logo_path):
        with self._write() as db:
            db.execute(
                "UPDATE channels SET logo_path=? WHERE id=?", (logo_path, channel_id),
            )

    def channel_has_programmes(self, channel_id):
        with self._read() as db:
            row = db.execute(
                "SELECT 1 FROM programmes WHERE channel_id=? LIMIT 1", (channel_id,),
            ).fetchone()
        return row is not None

    def publish_media(self, media, job_id, now):
        """Insert media and mark its job ready in one short transaction."""
        values = {key: media.get(key) for key in _MEDIA_COLUMNS if key in media}
        for key in ("genres", "epg_snapshot"):
            if key in values:
                values[key] = _json(values[key])
        keys = list(values)
        with self._write() as db:
            db.execute(
                f"INSERT OR IGNORE INTO media(id,{','.join(keys)}) "
                f"VALUES(?,{','.join('?' for _ in keys)})",
                (media["id"], *(values[key] for key in keys)),
            )
            row = db.execute("SELECT * FROM media WHERE origin_job_id=?", (job_id,)).fetchone()
            if row is None:
                raise RuntimeError("Could not publish media")
            db.execute(
                "UPDATE jobs SET stage='ready', progress=NULL, error='', media_id=?, "
                "temp_path='', outcome=?, updated=?, started=COALESCE(started,?) WHERE id=?",
                (row["id"], now, now, now, job_id),
            )
        return _decode_media(row)

    def source(self, name):
        with self._read() as db:
            row = db.execute(
                "SELECT * FROM source_status WHERE name=?", (name,)
            ).fetchone()
        return dict(row) if row else None

    def sources(self):
        with self._read() as db:
            return [dict(row) for row in db.execute("SELECT * FROM source_status")]

    def mark_source(self, name, attempted, error=None):
        with self._write() as db:
            if error is None:
                db.execute(
                    "INSERT INTO source_status(name,last_success,last_attempt,error) "
                    "VALUES(?,?,?,NULL) ON CONFLICT(name) DO UPDATE SET "
                    "last_success=excluded.last_success,last_attempt=excluded.last_attempt,"
                    "error=NULL",
                    (name, attempted, attempted),
                )
            else:
                db.execute(
                    "INSERT INTO source_status(name,last_success,last_attempt,error) "
                    "VALUES(?,NULL,?,?) ON CONFLICT(name) DO UPDATE SET "
                    "last_attempt=excluded.last_attempt,error=excluded.error",
                    (name, attempted, error),
                )

def _escape_like(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
