"""Library catalog, playback state, favorites and rolling storage policy."""

import logging
import math
import queue
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import quote

from .domain import (
    BYTES_PER_GB,
    FAVORITE_SECONDS,
    MAX_QUERY_LENGTH,
    STORAGE_HIGH_WATER,
    STORAGE_LOW_WATER,
    Conflict,
    Toggle,
)
from .genres import GENRES, normalize_word

_LOG = logging.getLogger(__name__)
_MEDIA_COMPLETED_RATIO = 0.95
_HOME_LIMIT = 12
_MAX_PAGE_SIZE = 100
_PLAYBACK_GRACE_SECONDS = 15


class LibraryFiles:
    """Safe access to the managed media directory."""

    def __init__(self, directory):
        self._root = Path(directory).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self):
        return self._root

    def resolve(self, relative):
        if not isinstance(relative, str) or not relative:
            raise FileNotFoundError("Media file not found")
        path = self._root / relative
        if path.parent != self._root or path.is_symlink() or Path(relative).name != relative:
            raise PermissionError("Media path is outside the library")
        return path

    def path(self, relative):
        path = self.resolve(relative)
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError("Media file not found")
        return path

    def delete(self, relative):
        path = self.resolve(relative)
        if path.is_symlink():
            raise PermissionError("Cannot delete symbolic links")
        path.unlink(missing_ok=True)

def _clean(value):
    return " ".join(str(value or "").split())


class LibraryService:
    """Catalog facade over Store, LibraryFiles and Artwork."""

    def __init__(self, store, files, artwork):
        self._store = store
        self._files = files
        self._artwork = artwork
        self._playback = {}
        self._played_until = {}
        self._playback_lock = threading.RLock()
        self._reclaiming = False
        self._logo_queue = queue.Queue()
        self._logo_lock = threading.Lock()
        self._logo_seen = set()
        self._logo_worker = None
        self._poster_lock = threading.Lock()

    # ---- decoration ---------------------------------------------------------

    def _poster_url(self, row):
        path = self._artwork.resolve(row.get("poster_path") or "")
        version = ""
        if path is not None:
            try:
                version = f"?v={path.stat().st_mtime_ns}"
            except OSError:
                version = ""
        return f"/api/artwork/{quote(row['id'], safe='')}{version}"

    def decorate(self, row, now):
        duration = float(row.get("duration") or 0)
        resume = float(row.get("resume_position") or 0)
        completed = bool(row.get("playback_completed"))
        favorite_until = row.get("favorite_until")
        favorite = bool(favorite_until and favorite_until > now)
        progress = 0.0
        if duration > 0 and resume > 0 and not completed:
            progress = round(min(100.0, 100.0 * resume / duration), 1)
        return {
            "id": row["id"],
            "title": row["title"],
            "original_title": row.get("original_title") or "",
            "release_year": row.get("release_year"),
            "year": row.get("release_year"),
            "duration": duration,
            "duration_seconds": duration,
            "width": row.get("width"),
            "height": row.get("height"),
            "video_codec": row.get("video_codec") or "h264",
            "audio_codec": row.get("audio_codec") or "",
            "pixel_format": row.get("pixel_format") or "yuv420p",
            "size": row.get("size") or 0,
            "title_clean": _clean(row.get("title")),
            "synopsis": row.get("synopsis") or "",
            "description": row.get("synopsis") or "",
            "genres": list(row.get("genres") or ["Other"]),
            "language": row.get("language") or "",
            "channel_id": row.get("channel_id") or "",
            "channel_name": row.get("channel_name") or "",
            "country": row.get("country") or "",
            "recorded_at": row.get("recorded_at"),
            "added_at": row.get("added_at"),
            "broadcast_start": row.get("broadcast_start"),
            "broadcast_end": row.get("broadcast_end"),
            "origin": row.get("origin") or "manual",
            "resume_position": resume,
            "progress_updated_at": float(row.get("progress_updated_at") or 0),
            "playback_completed": completed,
            "progress": progress,
            "unfinished": bool(resume > 0 and not completed),
            "favorite": favorite,
            "favorite_until": favorite_until if favorite else None,
            "series_key": row.get("series_key") or "",
            "series_title": row.get("series_title") or "",
            "season": row.get("season"),
            "episode": row.get("episode"),
            "poster_url": self._poster_url(row),
            "video_url": f"/api/media/{quote(row['id'], safe='')}/video",
        }

    def _ready(self):
        return self._store.all_media()

    def _decorated(self, now):
        return [self.decorate(row, now) for row in self._ready()]

    # ---- home / listing -----------------------------------------------------

    def _channel_item(self, channel):
        guide = bool(channel.get("guide_site")) or self._store.channel_has_programmes(channel["id"])
        streams = channel.get("streams") or []
        return {
            "id": channel["id"],
            "name": channel["name"],
            "country": channel.get("country") or "",
            "logo_url": f"/api/artwork/{quote(channel['id'], safe='')}",
            "has_guide": guide,
            "stream_count": len(streams),
            "stream_available": bool(streams),
        }

    def _series_groups(self, items):
        groups = {}
        for item in items:
            key = item["series_key"]
            if not key:
                continue
            group = groups.setdefault(key, {
                "kind": "series",
                "id": key,
                "series_key": key,
                "title": item["series_title"] or item["title"],
                "episode_count": 0,
                "latest_added": 0,
                "poster_url": item["poster_url"],
            })
            group["episode_count"] += 1
            group["latest_added"] = max(group["latest_added"], item["added_at"] or 0)
        return sorted(
            groups.values(),
            key=lambda row: (-(row["latest_added"] or 0), normalize_word(row["title"]), row["id"]),
        )

    def home(self, now):
        items = self._decorated(now)
        by_added = sorted(
            items, key=lambda row: (-(row["added_at"] or 0), row["id"]),
        )
        favorites = [row for row in by_added if row["favorite"]]
        series = self._series_groups(items)
        continue_rows = sorted(
            (row for row in items if row["unfinished"]),
            key=lambda row: (-(row["progress_updated_at"] or 0), row["id"]),
        )
        discover = [row for row in by_added if row["origin"] == "explore"]

        rows = []

        def add_media_row(key, title, values):
            if not values:
                return
            rows.append({
                "key": key, "title": title, "kind": "media",
                "items": values[:_HOME_LIMIT], "count": len(values),
            })

        add_media_row("favorites", "Favorites", favorites)
        if series:
            rows.append({
                "key": "series", "title": "TV Series", "kind": "series",
                "items": series[:_HOME_LIMIT], "count": len(series),
            })
        add_media_row("continue", "Continue Watching", continue_rows)
        add_media_row("discover", "Discover", discover)
        genre_rows = {}
        for genre in GENRES:
            matching = [row for row in by_added if genre in row["genres"]]
            if not matching:
                continue
            key = f"genre:{genre}"
            genre_rows[genre] = matching
            rows.append({
                "key": key, "title": genre, "kind": "media",
                "genre": genre, "items": matching[:_HOME_LIMIT], "count": len(matching),
            })
        channels = [c for c in self._store.channels() if c.get("state") == "enabled"]
        live_items = []
        if channels:
            live_items = [self._channel_item(channel) for channel in channels]
            rows.append({
                "key": "live", "title": "Live TV", "kind": "channel",
                "items": live_items[:_HOME_LIMIT], "count": len(live_items),
            })
        return {
            "rows": rows,
            "counts": {
                "media": len(items),
                "favorites": len(favorites),
                "series": len(series),
                "continue": len(continue_rows),
                "discover": len(discover),
                "channels": len(channels),
            },
            "collections": {
                "favorites": favorites[:_HOME_LIMIT],
                "series": series[:_HOME_LIMIT],
                "continue": continue_rows[:_HOME_LIMIT],
                "discover": discover[:_HOME_LIMIT],
                "genres": {genre: values[:_HOME_LIMIT] for genre, values in genre_rows.items()},
                "live": live_items[:_HOME_LIMIT],
            },
        }

    def list_media(self, *, collection=None, genre=None, q=None, page=1, page_size=24, now=None):
        now = time.time() if now is None else now
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ValueError("Invalid page")
        if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= _MAX_PAGE_SIZE:
            raise ValueError("Invalid page size")
        if q is not None and (not isinstance(q, str) or len(q) > MAX_QUERY_LENGTH):
            raise ValueError("Search text is too long")
        if genre is not None and genre not in GENRES:
            raise ValueError("Unknown genre")
        if collection not in (None, "", "favorites", "continue", "discover"):
            raise ValueError("Unknown collection")
        start = (page - 1) * page_size
        rows, total = self._store.media_page(
            collection, genre, normalize_word(q), now, page_size, min(start, 2**63 - 1),
        )
        return {
            "items": [self.decorate(row, now) for row in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_more": start + page_size < total,
        }

    def get_media(self, media_id, now):
        row = self._media(media_id)
        return self.decorate(row, now)

    def _media(self, media_id):
        if not isinstance(media_id, str) or not media_id or len(media_id) > 100:
            raise KeyError("Media not found")
        row = self._store.media(media_id)
        if row is None or row.get("state") != "ready":
            raise KeyError("Media not found")
        return row

    def series_list(self, now):
        groups = self._series_groups(self._decorated(now))
        return {"items": groups, "total": len(groups)}

    def series(self, key, now):
        if not isinstance(key, str) or not key or len(key) > 200:
            raise ValueError("Invalid series key")
        rows = [
            self.decorate(row, now)
            for row in self._ready() if (row.get("series_key") or "") == key
        ]
        if not rows:
            raise KeyError("Series not found")

        def sort_key(row):
            if row["season"] is not None and row["episode"] is not None:
                return (0, row["season"], row["episode"], row["recorded_at"] or 0, row["id"])
            return (1, row["recorded_at"] or 0, 0, row["id"])

        rows.sort(key=sort_key)
        return {
            "key": key,
            "title": rows[0]["series_title"] or rows[0]["title"],
            "episode_count": len(rows),
            "items": rows,
        }

    # ---- playback state -----------------------------------------------------

    def _playback_path(self, media_id):
        row = self._media(media_id)
        return self._files.path(row["relative_path"])

    def begin_playback(self, media_id):
        with self._playback_lock:
            path = self._playback_path(media_id)
            self._playback[media_id] = self._playback.get(media_id, 0) + 1
            self._played_until[media_id] = time.monotonic() + _PLAYBACK_GRACE_SECONDS
            return path

    def end_playback(self, media_id):
        with self._playback_lock:
            current = self._playback.get(media_id, 0) - 1
            if current <= 0:
                self._playback.pop(media_id, None)
            else:
                self._playback[media_id] = current
            self._played_until[media_id] = time.monotonic() + _PLAYBACK_GRACE_SECONDS

    def playing_ids(self):
        with self._playback_lock:
            return set(self._playback)

    def update_progress(self, media_id, position, now):
        row = self._media(media_id)
        if isinstance(position, bool) or not isinstance(position, (int, float)):
            raise ValueError("Invalid playback position")
        position = float(position)
        if not math.isfinite(position) or position < 0:
            raise ValueError("Invalid playback position")
        duration = float(row.get("duration") or 0)
        if duration > 0 and position > duration:
            position = duration
        if position <= 0:
            resume, completed = 0.0, False
        elif duration > 0 and position >= duration * _MEDIA_COMPLETED_RATIO:
            resume, completed = 0.0, True
        else:
            resume, completed = position, False
        with self._playback_lock:
            updated = self._store.update_media(
                media_id, resume_position=resume, playback_completed=completed,
                progress_updated_at=now, updated_at=now,
            )
            if updated is None:
                raise KeyError("Media not found")
            self._played_until[media_id] = time.monotonic() + _PLAYBACK_GRACE_SECONDS
        return self.decorate(updated, now)

    def set_favorite(self, media_id, state, now):
        if not isinstance(state, Toggle):
            raise ValueError("Invalid favorite state")
        until = now + FAVORITE_SECONDS if state is Toggle.ON else None
        with self._playback_lock:
            self._media(media_id)
            updated = self._store.update_media(
                media_id, favorite_until=until, updated_at=now,
            )
        return self.decorate(updated, now)

    def delete_media(self, media_id, now):
        with self._playback_lock:
            row = self._media(media_id)
            if media_id in self._playback:
                raise Conflict("Recording is currently playing")
            try:
                self._files.delete(row["relative_path"])
            except FileNotFoundError:
                pass
            self._store.delete_media(media_id)
            self._played_until.pop(media_id, None)
        self.cleanup_artwork()
        return {"ok": True, "id": media_id}

    # ---- artwork ------------------------------------------------------------

    def artwork_path(self, identifier, now):
        if not isinstance(identifier, str) or not identifier or len(identifier) > 200:
            raise KeyError("Artwork not found")
        media = self._store.media(identifier)
        if media is not None:
            path = self._artwork.resolve(media.get("poster_path") or "")
            if path is None:
                relative = self._artwork.fallback_poster(identifier, media["title"])
                self._store.update_media(identifier, poster_path=relative, updated_at=now)
                path = self._artwork.resolve(relative)
            return path
        channel = self._store.channel(identifier)
        if channel is not None:
            path = self._artwork.resolve(channel.get("logo_path") or "")
            if path is None:
                relative = self._artwork.channel_logo(identifier, channel["name"])
                self._store.save_channel_logo(identifier, relative)
                path = self._artwork.resolve(relative)
            source = channel.get("logo_source") or ""
            if source and channel.get("state") == "enabled" and path.suffix.lower() == ".svg":
                self._schedule_logo(identifier, source)
            return path
        raise KeyError("Artwork not found")

    def _schedule_logo(self, channel_id, source):
        with self._logo_lock:
            if channel_id in self._logo_seen:
                return
            self._logo_seen.add(channel_id)
            if self._logo_worker is None:
                self._logo_worker = threading.Thread(
                    target=self._logo_worker_loop, name="artwork-logos", daemon=True,
                )
                self._logo_worker.start()
            self._logo_queue.put((channel_id, source))

    def _logo_worker_loop(self):
        while True:
            channel_id, source = self._logo_queue.get()
            try:
                relative = self._artwork.fetch_logo(source)
                if relative is None:
                    continue
                channel = self._store.channel(channel_id)
                if channel is not None and channel.get("logo_source") == source:
                    self._store.save_channel_logo(channel_id, relative)
            except Exception:
                _LOG.exception("Channel logo fetch failed: %s", channel_id)

    def cleanup_artwork(self):
        referenced = set()
        for row in self._ready():
            if row.get("poster_path"):
                referenced.add(row["poster_path"])
        for channel in self._store.channels():
            if channel.get("logo_path"):
                referenced.add(channel["logo_path"])
        return self._artwork.cleanup_orphans(referenced)

    # ---- playlists ----------------------------------------------------------

    def regenerate_poster(self, media_id, now):
        with self._poster_lock:
            row = self._media(media_id)
            video = self._files.path(row["relative_path"])
            relative = self._artwork.random_frame(video, media_id, row.get("duration"))
            if relative is None:
                raise RuntimeError("Could not generate poster")
            old = row.get("poster_path") or ""
            if old != relative:
                updated = self._store.update_media(
                    media_id, poster_path=relative, updated_at=now,
                )
                old_path = self._artwork.resolve(old)
                if old_path is not None:
                    try:
                        old_path.unlink()
                    except OSError:
                        _LOG.warning("Could not remove previous poster %s", old)
                self.cleanup_artwork()
            else:
                updated = row
            return self.decorate(updated, now)

    def media_playlist(self, media_id, base_url):
        row = self._media(media_id)
        title = _clean(row.get("title")).replace('"', "'")[:200] or "Recording"
        duration = float(row.get("duration") or 0)
        duration_value = int(round(duration)) if duration > 0 else -1
        base = base_url.rstrip("/")
        video = f"{base}/api/media/{quote(row['id'], safe='')}/video"
        logo = f"{base}/api/artwork/{quote(row['id'], safe='')}"
        content = (
            "#EXTM3U\n"
            f'#EXTINF:{duration_value} tvg-logo="{logo}",{title}\n'
            f"{video}\n"
        )
        filename = "".join(
            char if char.isalnum() or char in "-._" else "-" for char in row["title"]
        ).strip("-")[:60] or "recording"
        return content, f"{filename}.m3u"

    def channel_playlist(self, channel_id, base_url, now):
        if not isinstance(channel_id, str) or not channel_id or len(channel_id) > 200:
            raise KeyError("Channel not found")
        channel = self._store.channel(channel_id)
        if channel is None or channel.get("state") != "enabled":
            raise KeyError("Channel not found")
        streams = [
            url for url in (channel.get("streams") or [])
            if isinstance(url, str) and url.startswith(("http://", "https://"))
            and not any(char.isspace() or ord(char) < 32 for char in url)
        ]
        if not streams:
            raise ValueError("Channel has no accessible stream")
        streams.sort(key=lambda url: (not url.startswith("https://"), url))
        url = streams[0]
        name = _clean(channel["name"]).replace('"', "'")[:200] or "Channel"
        guide_id = _clean(channel.get("guide_id") or channel.get("upstream_id") or "").replace('"', "")
        logo = f"{base_url.rstrip('/')}/api/artwork/{quote(channel['id'], safe='')}"
        content = (
            "#EXTM3U\n"
            f'#EXTINF:-1 tvg-id="{guide_id}" tvg-logo="{logo}",{name}\n'
            f"{url}\n"
        )
        filename = "".join(
            char if char.isalnum() or char in "-._" else "-" for char in channel["name"]
        ).strip("-")[:60] or "channel"
        return content, f"{filename}.m3u"

    # ---- storage / reconciliation -------------------------------------------

    def reconcile(self, now):
        """Reconcile recordings already tracked by Tivu Next."""
        changed = 0
        for row in self._store.all_media():
            try:
                path = self._files.resolve(row["relative_path"])
                exists = path.is_file() and not path.is_symlink()
            except (PermissionError, FileNotFoundError):
                exists = False
            if not exists:
                _LOG.warning("Removing catalog row with missing file: %s", row["id"])
                self._store.delete_media(row["id"])
                changed += 1
                continue
            size = path.stat().st_size
            fields = {}
            if size != row.get("size"):
                fields["size"] = size
            if row.get("poster_path") and self._artwork.resolve(row["poster_path"]) is None:
                fields["poster_path"] = ""
                fields["updated_at"] = now
            if fields:
                self._store.update_media(row["id"], **fields)
        self.cleanup_artwork()
        return changed

    def storage_usage(self, cap_bytes, now):
        rows = self._ready()
        used = sum(int(row.get("size") or 0) for row in rows)
        try:
            disk = shutil.disk_usage(self._files.root)
            total, free = disk.total, disk.free
        except OSError:
            total, free = 0, 0
        return {
            "used_bytes": used,
            "cap_bytes": cap_bytes,
            "remaining_bytes": max(0, cap_bytes - used),
            "used_gb": round(used / BYTES_PER_GB, 2),
            "cap_gb": round(cap_bytes / BYTES_PER_GB, 2),
            "percent": round(min(100.0, 100.0 * used / cap_bytes), 1) if cap_bytes > 0 else 100.0,
            "over_limit": used > cap_bytes,
            "filesystem_total_bytes": total,
            "filesystem_free_bytes": free,
            "media_count": len(rows),
        }

    def storage_suspended(self, cap_bytes, reserve_bytes):
        usage = self.storage_usage(cap_bytes, time.time())
        if usage["filesystem_free_bytes"] < reserve_bytes:
            return "Free disk space is below the reserved margin"
        if usage["used_bytes"] >= cap_bytes * STORAGE_HIGH_WATER:
            return "Storage limit reached; waiting for space to be reclaimed"
        return None

    def clean_storage(self, cap_bytes, reserve_bytes, now, protected=()):
        """Rolling 90/80 cleanup by recorded_at with favorites protected."""
        with self._playback_lock:
            clock = time.monotonic()
            self._played_until = {
                key: until for key, until in self._played_until.items() if until > clock
            }
            in_use = set(protected) | self.playing_ids() | self._played_until.keys()
            return self._clean_storage(cap_bytes, reserve_bytes, now, in_use)

    def _clean_storage(self, cap_bytes, reserve_bytes, now, protected):
        rows = self._store.all_media()
        used = sum(int(row.get("size") or 0) for row in rows)
        removed = []
        bytes_removed = 0
        protected = set(protected)
        high = cap_bytes * STORAGE_HIGH_WATER
        low = cap_bytes * STORAGE_LOW_WATER
        reclaiming = cap_bytes > 0 and (used >= high or self._reclaiming)
        if reclaiming:
            ordered = sorted(rows, key=lambda row: (row.get("recorded_at") or 0, row["id"]))
            for row in ordered:
                if used < low:
                    break
                if row["id"] in protected:
                    continue
                favorite_until = row.get("favorite_until")
                if favorite_until and favorite_until > now:
                    continue
                try:
                    self._files.delete(row["relative_path"])
                except FileNotFoundError:
                    pass
                except OSError:
                    _LOG.warning("Could not delete recording file %s", row["relative_path"])
                    continue
                self._store.delete_media(row["id"])
                size = int(row.get("size") or 0)
                used -= size
                bytes_removed += size
                removed.append(row["id"])
            self.cleanup_artwork()
        suspended = None
        try:
            free = shutil.disk_usage(self._files.root).free
        except OSError:
            free = 0
        if free < reserve_bytes:
            suspended = "Free disk space is below the reserved margin"
        self._reclaiming = reclaiming and used >= low
        if suspended is None and self._reclaiming:
            suspended = "Storage limit reached; no eligible recordings can be removed"
        return {
            "removed_ids": removed,
            "removed": len(removed),
            "bytes_removed": bytes_removed,
            "used_bytes": used,
            "suspended_reason": suspended,
        }
