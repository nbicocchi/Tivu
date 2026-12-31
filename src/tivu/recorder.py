"""Application facade: settings, sources, curation, jobs and activity."""

import logging
import math
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from .artwork import Artwork
from .capture_driver import CaptureDriver
from .countries import COUNTRIES
from .curation import Curator
from .dedupe import DedupeService
from .domain import (
    ACTIVE_STAGES,
    ACTIVITY_RETENTION_SECONDS,
    BYTES_PER_GB,
    HTTP_SCHEMES,
    MAX_QUERY_LENGTH,
    STAGE_LABELS,
    STOPPABLE_STAGES,
    AiUnavailable,
    ChannelState,
    Conflict,
    DedupeStage,
    EncoderVariant,
    JobKind,
    RecordingMode,
    RecordingOrigin,
    Source,
    Status,
    StoppedReason,
    Toggle,
)
from .encoding_driver import EncodingRun
from .genres import normalize_genre, normalize_word
from .library import LibraryFiles, LibraryService
from .llm import LlmClient, LlmError
from .probe_driver import (
    InvalidVideo,
    check_output,
    is_faststart,
    media_duration,
    probe_once,
    verify_video,
)
from .release import release_version
from .source_service import SourceService
from .storage import RevisionConflict, Store

_LOG = logging.getLogger(__name__)
_STAGE_BY_STATUS = {status.value: label for status, label in STAGE_LABELS.items()}
_ENCODER_LABELS = {
    EncoderVariant.CPU.value: "CPU",
    EncoderVariant.VAAPI.value: "VAAPI",
    EncoderVariant.NVIDIA.value: "NVIDIA",
}
_SCHEDULER_POLL = 0.1
_LAUNCH_GRACE_SECONDS = 5.0
_WORKER_POLL = 0.15
_MAINTENANCE_SECONDS = 20
_REFRESH_EVENT_TIMEOUT = 0.5
_GUIDE_POLL_SECONDS = 300
_EXCLUSION_GRACE = 6 * 60 * 60
_AIRING_SHIFT = 15 * 60
_STOP_POLL = 0.1
_MAX_PADDING = 3600
_MAX_PARALLEL_LIMIT = 16
_MEDIA_FILENAME_SUFFIX = ".mp4"
_SCHEDULED = Status.SCHEDULED.value
_RECORDING = Status.RECORDING.value
_VERIFYING = Status.VERIFYING.value
_ENCODING = Status.ENCODING.value
_ENRICHING = Status.ENRICHING.value
_READY = Status.READY.value
_FAILED = Status.FAILED.value
_PAUSED_STOP_REASON = "Recording stopped by pause"
_PAUSED_MISSED_REASON = "Recording missed: recording paused"
_KIND_RECORDING = JobKind.RECORDING.value
_KIND_DEDUPE = JobKind.DEDUPE.value
_FINGERPRINTING = DedupeStage.FINGERPRINTING.value
_COMPARING = DedupeStage.COMPARING.value
_DEDUPE_LABELS = {
    _FINGERPRINTING: "Fingerprinting",
    _COMPARING: "Comparing duplicates",
    _READY: "Finished",
    _FAILED: "Failed",
}
_DEDUPE_POLL_SECONDS = 60


def _finite_number(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _validate_url(value):
    if not isinstance(value, str) or not value or len(value) > 500:
        raise ValueError("Invalid endpoint URL")
    if any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("Invalid endpoint URL")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValueError("Invalid endpoint URL") from None
    if parts.scheme not in HTTP_SCHEMES or not parts.hostname:
        raise ValueError("Endpoint must be an HTTP or HTTPS URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Endpoint URL must not contain credentials")
    return value


class Recorder:
    """Single application service used by the HTTP layer and workers."""

    def __init__(self, config, store=None):
        self._config = config
        self._store = store if store is not None else Store(config["storage"]["database"])
        self._pause_lock = threading.RLock()
        self._recording_paused = self._store.meta_get("recording_paused") == "1"
        storage = config["storage"]
        self._artwork = Artwork(storage["artwork_directory"])
        self._files = LibraryFiles(storage["recordings_directory"])
        self._library = LibraryService(self._store, self._files, self._artwork)
        self._active_encoding = None
        phash_path = Path(storage["database"]).with_name("phash.sqlite")
        self._dedupe = DedupeService(
            self._store, self._library, self._files, phash_path,
            busy=self._encoding_active, zone=self._zone,
        )
        self._staging = Path(storage["staging_directory"]).resolve()
        self._staging.mkdir(parents=True, exist_ok=True)
        self._captures = CaptureDriver(self._staging)
        self._stop_event = threading.Event()
        self._sources = SourceService(config, self._store, self._stop_event)
        self._refresh_event = threading.Event()
        self._curation_event = threading.Event()
        self._curation_running = False
        self._refresh_lock = threading.RLock()
        self._curation_error = self._store.meta_get("curation_error", "")
        last_success = self._store.meta_get("curation_last_success", "")
        try:
            self._curation_last_success = float(last_success) if last_success else None
        except ValueError:
            self._curation_last_success = None
        self._active_captures = {}
        self._suspended_reason = None
        self._variant = EncoderVariant(config["encoding"]["variant"])
        self._workers = []
        now = time.time()
        self._store.init_settings(now)
        self._recover(now)

    # ---- configuration helpers ---------------------------------------------

    def _secret(self, key):
        stored = self._store.credential(key)
        if stored:
            return stored
        return os.environ.get("TIVU_AI_API_KEY", "") if key == "ai_api_key" else ""

    def _settings(self):
        settings = self._store.settings()
        if settings is None:
            self._store.init_settings(time.time())
            settings = self._store.settings()
        return settings

    def _zone(self, settings=None):
        settings = settings or self._settings()
        try:
            return ZoneInfo(settings["timezone"])
        except (ZoneInfoNotFoundError, KeyError):
            return ZoneInfo("UTC")

    def _llm(self, settings=None):
        settings = settings or self._settings()
        return LlmClient(
            settings["ai_endpoint"], settings["ai_model"], self._secret("ai_api_key"),
            timeout=self._config["llm"]["timeout_seconds"],
            provider=settings.get("ai_provider") or "openai-compatible",
        )

    def _cap_bytes(self, settings=None):
        settings = settings or self._settings()
        return int(settings["storage_cap_bytes"])

    def _reserve_bytes(self):
        return int(float(self._config["storage"].get("reserve_free_gb", 1)) * BYTES_PER_GB)

    def _padding(self, settings=None):
        settings = settings or self._settings()
        return {
            "start": float(settings["start_padding_seconds"]),
            "end": float(settings["end_padding_seconds"]),
        }

    def _staging_path(self, name):
        if not name or Path(name).name != name:
            raise PermissionError("Temporary file is outside staging")
        path = self._staging / name
        if path.parent != self._staging or path.is_symlink():
            raise PermissionError("Temporary file is outside staging")
        return path

    # ---- startup recovery ---------------------------------------------------

    def _cleanup_staging(self, extra_keep=()):
        keep = set(extra_keep)
        for job in self._store.jobs():
            if job["stage"] in (_VERIFYING, _ENCODING, _ENRICHING, _RECORDING):
                for name in (job.get("temp_path"), f"{job['id']}.capture.mkv", f"{job['id']}.mp4"):
                    if name:
                        keep.add(name)
                        keep.add(name + ".log")
        for path in self._staging.iterdir():
            try:
                if path.is_file() and path.name not in keep:
                    path.unlink(missing_ok=True)
                elif path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass

    def _cleanup_job_files(self, job):
        job_id = job["id"]
        temp = job.get("temp_path") or ""
        names = {temp, f"{job_id}.capture.mkv", f"{job_id}.capture.mkv.log",
                 f"{job_id}.mp4", f"{job_id}.mp4.encoding", f"{job_id}.mp4.encoding.log"}
        for name in names:
            if not name:
                continue
            try:
                self._staging_path(name).unlink(missing_ok=True)
            except (OSError, PermissionError):
                pass

    def _fail_job(self, job_id, reason, now):
        updated = self._store.update_job_if(
            job_id,
            (_SCHEDULED, _RECORDING, _VERIFYING, _ENCODING, _ENRICHING),
            stage=_FAILED, error=str(reason)[:500], outcome=now, updated=now, progress=None,
        )
        if updated is not None:
            _LOG.warning("Failed: id=%s reason=%s", job_id, reason)

    def _recover(self, now):
        self._store.purge_expired_programmes(now)
        for row in self._store.prune_activity(now):
            self._cleanup_job_files(row)
        self._store.prune_exclusions(now)
        for job in self._store.jobs():
            if job.get("kind") == _KIND_DEDUPE:
                self._recover_dedupe(job, now)
                continue
            stage = job["stage"]
            if stage == _SCHEDULED:
                if float(job["start"]) <= now:
                    self._fail_job(
                        job["id"], "Recording missed: start passed before service was ready", now,
                    )
                continue
            if stage in (_READY, _FAILED):
                self._cleanup_job_files(job)
                continue
            job_id = job["id"]
            media = self._store.media_by_job(job_id)
            if media is not None and job.get("media_id") != media["id"]:
                self._store.update_job(
                    job_id, stage=_READY, media_id=media["id"], outcome=job.get("outcome") or now,
                    error="", progress=None, temp_path="", updated=now,
                )
                self._cleanup_job_files(job)
                continue
            if stage == _RECORDING:
                self._fail_job(job_id, "Recording interrupted by service restart", now)
                self._cleanup_job_files(job)
                continue
            temp = job.get("temp_path") or ""
            if stage in (_VERIFYING, _ENCODING):
                if stage == _ENCODING:
                    if self._recover_encoded(job, now):
                        continue
                    for suffix in (".encoding", ".encoding.log"):
                        self._staging_path(f"{job_id}.mp4{suffix}").unlink(missing_ok=True)
                expected = temp or f"{job_id}.capture.mkv"
                if not self._staging_path(expected).is_file():
                    self._fail_job(job_id, "Temporary recording is missing", now)
                    self._cleanup_job_files(job)
                continue
            if stage == _ENRICHING:
                expected = temp or f"{job_id}{_MEDIA_FILENAME_SUFFIX}"
                staging_file = self._staging_path(expected)
                if not staging_file.is_file():
                    library_path = self._files.root / f"{job_id}{_MEDIA_FILENAME_SUFFIX}"
                    if library_path.is_file() and not library_path.is_symlink():
                        library_path.replace(staging_file)
                    else:
                        self._fail_job(job_id, "Encoded recording is missing", now)
                        self._cleanup_job_files(job)
        self._library.reconcile(now)
        self._cleanup_staging()

    def _recover_dedupe(self, job, now):
        if job["stage"] in (_FINGERPRINTING, _COMPARING):
            updated = self._store.update_job_if(
                job["id"],
                (_FINGERPRINTING, _COMPARING),
                stage=_FAILED,
                error="Dedupe interrupted by service restart",
                outcome=now,
                updated=now,
                progress=None,
            )
            if updated is not None:
                _LOG.warning(
                    "Failed: id=%s reason=Dedupe interrupted by service restart",
                    job["id"],
                )
        self._cleanup_job_files(job)

    def _recover_encoded(self, job, now):
        """Promote a validated encoded file left behind by an interrupted worker."""
        job_id = job["id"]
        output = self._staging_path(f"{job_id}{_MEDIA_FILENAME_SUFFIX}")
        if not output.is_file():
            return False
        try:
            check_output(probe_once(output))
            if not is_faststart(output):
                raise ValueError("not fast-start")
        except Exception:
            output.unlink(missing_ok=True)
            return False
        try:
            self._staging_path(f"{job_id}.capture.mkv").unlink(missing_ok=True)
            self._staging_path(f"{job_id}.capture.mkv.log").unlink(missing_ok=True)
        except (OSError, PermissionError):
            pass
        updated = self._store.update_job_if(
            job_id, (_ENCODING,), stage=_ENRICHING, temp_path=output.name,
            progress=None, updated=now,
        )
        if updated is not None:
            _LOG.info("Finalizing: recovered encoded output id=%s", job_id)
        return updated is not None

    # ---- settings -----------------------------------------------------------

    def _settings_payload(self, settings, now):
        cap_bytes = self._cap_bytes(settings)
        usage = self._library.storage_usage(cap_bytes, now)
        reserve = self._reserve_bytes()
        capacity_gb = (
            int((usage["filesystem_total_bytes"] - reserve) / BYTES_PER_GB)
            if usage["filesystem_total_bytes"] else 0
        )
        cap_gb = math.ceil(cap_bytes / BYTES_PER_GB)
        max_gb = max(1, capacity_gb, cap_gb)
        ai_key = self._secret("ai_api_key")
        options = {
            "countries": [
                {"code": code, "name": name}
                for code, name in sorted(COUNTRIES.items(), key=lambda item: item[1].casefold())
            ],
            "timezones": sorted(available_timezones()),
            "themes": ["light", "dark", "system"],
            "storage_slider_max_gb": max_gb,
            "storage_min_gb": 1,
            "encoder": self._variant.value,
            "output_format": "H.264 / AAC / MP4",
            "max_parallel_limit": _MAX_PARALLEL_LIMIT,
            "padding_max_seconds": _MAX_PADDING,
        }
        payload = {key: value for key, value in settings.items() if key not in ("created",)}
        payload["revision"] = settings["revision"]
        payload["ai_api_key_set"] = bool(ai_key)
        payload["storage"] = usage
        payload["storage"]["slider_max_gb"] = max_gb
        payload["storage"]["reserve_free_gb"] = round(reserve / BYTES_PER_GB, 2)
        payload["guide_refresh_pending"] = bool(settings.get("guide_refresh_pending"))
        payload["encoder"] = self._variant.value
        payload["output_format"] = "H.264 / AAC / MP4"
        payload["options"] = options
        payload["timezone"] = payload.get("timezone") or "UTC"
        return payload

    def get_settings(self, now=None):
        now = time.time() if now is None else now
        return self._settings_payload(self._settings(), now)

    def save_settings(self, payload, now=None):
        now = time.time() if now is None else now
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        old = self._settings()
        revision = payload.get("revision")
        if type(revision) is not int:
            raise ValueError("revision is required")
        if revision != int(old["revision"]):
            raise Conflict("Settings changed; reload before saving")

        allowed = {
            "revision", "countries", "timezone", "auto_record", "query",
            "storage_cap_bytes", "start_padding_seconds",
            "end_padding_seconds", "max_parallel", "theme", "ai_provider", "ai_model",
            "ai_endpoint", "ai_api_key", "confirm_storage_reduction",
        }
        unknown = set(payload) - allowed
        if unknown:
            raise ValueError(f"Unknown setting: {sorted(unknown)[0]}")

        updates = {}
        if "countries" in payload:
            updates["countries"] = self._validate_countries(payload["countries"])
        if "timezone" in payload:
            updates["timezone"] = self._validate_timezone(payload["timezone"])
        if "auto_record" in payload:
            if type(payload["auto_record"]) is not bool:
                raise ValueError("auto_record must be true or false")
            updates["auto_record"] = payload["auto_record"]
        if "query" in payload:
            query = payload["query"]
            if not isinstance(query, str) or len(query) > MAX_QUERY_LENGTH:
                raise ValueError(f"query must be at most {MAX_QUERY_LENGTH} characters")
            updates["query"] = query.strip()
        if "storage_cap_bytes" in payload:
            cap = payload["storage_cap_bytes"]
            if type(cap) is not int or cap <= 0 or cap > 10**16:
                raise ValueError("storage_cap_bytes must be a positive integer")
            previous = int(old["storage_cap_bytes"])
            usage = self._library.storage_usage(previous, now)
            maximum = max(previous, usage["filesystem_total_bytes"] - self._reserve_bytes())
            if cap > maximum:
                raise ValueError("Storage limit exceeds recording filesystem capacity")
            if cap < previous and cap < usage["used_bytes"]:
                if payload.get("confirm_storage_reduction") is not True:
                    raise ValueError("Confirm lowering the storage limit below current usage")
            updates["storage_cap_bytes"] = cap
        for key in ("start_padding_seconds", "end_padding_seconds"):
            if key in payload:
                value = payload[key]
                if not _finite_number(value) or not 0 <= value <= _MAX_PADDING:
                    raise ValueError(f"{key} must be from 0 to {_MAX_PADDING}")
                updates[key] = float(value)
        if "max_parallel" in payload:
            value = payload["max_parallel"]
            if type(value) is not int or not 1 <= value <= _MAX_PARALLEL_LIMIT:
                raise ValueError(f"max_parallel must be from 1 to {_MAX_PARALLEL_LIMIT}")
            updates["max_parallel"] = value
        if "theme" in payload:
            if payload["theme"] not in ("light", "dark", "system"):
                raise ValueError("Invalid theme")
            updates["theme"] = payload["theme"]
        if "ai_provider" in payload:
            provider = payload["ai_provider"]
            if not isinstance(provider, str) or not 1 <= len(provider) <= 40 or not all(c.isalnum() or c in "-_" for c in provider):
                raise ValueError("Invalid AI provider")
            updates["ai_provider"] = provider
        if "ai_model" in payload:
            model = payload["ai_model"]
            if not isinstance(model, str) or len(model) > 120:
                raise ValueError("Invalid AI model")
            updates["ai_model"] = model.strip()
        if "ai_endpoint" in payload:
            endpoint = payload["ai_endpoint"]
            if endpoint in ("", None):
                updates["ai_endpoint"] = ""
            else:
                updates["ai_endpoint"] = _validate_url(endpoint)

        secrets = {}
        if "ai_api_key" in payload:
            value = payload["ai_api_key"]
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError("Invalid ai_api_key")
            if value.strip():
                secrets["ai_api_key"] = value.strip()

        pending = {**old, **updates}
        if pending.get("auto_record"):
            key = secrets.get("ai_api_key") or self._secret("ai_api_key")
            error = self._curation_setup_error(pending, key)
            if error:
                raise ValueError(error)

        try:
            updated = self._store.save_settings(updates, revision, now)
        except RevisionConflict:
            raise Conflict("Settings changed; reload before saving") from None
        if secrets:
            self._store.set_credential("ai_api_key", secrets["ai_api_key"])

        countries_changed = updated["countries"] != old["countries"]
        if countries_changed:
            self._store.save_settings_fields({"guide_refresh_pending": True}, now)
            self._refresh_event.set()
        auto_off = old.get("auto_record") and not updated.get("auto_record")
        query_cleared = bool(str(old.get("query") or "").strip()) and not str(
            updated.get("query") or ""
        ).strip()
        if auto_off or query_cleared:
            self._cancel_future_auto(now, exclude=Toggle.OFF)
        curation_changed = (
            updated.get("query") != old.get("query")
            or (bool(updated.get("auto_record")) and not old.get("auto_record"))
        )
        ai_changed = bool(secrets.get("ai_api_key")) or any(
            updated.get(key) != old.get(key) for key in ("ai_endpoint", "ai_model", "ai_provider")
        )
        if auto_off or query_cleared or curation_changed or ai_changed:
            self._reset_curation_outcome()
        if curation_changed or ai_changed:
            self._curation_event.set()
        if "storage_cap_bytes" in updates and "confirm_storage_reduction" in payload:
            self.maintain(now)
        return self.get_settings(now)

    @staticmethod
    def _validate_countries(value):
        if not isinstance(value, list) or len(value) > len(COUNTRIES):
            raise ValueError("countries must be an array")
        result = []
        for code in value:
            if not isinstance(code, str) or code.upper() not in COUNTRIES:
                raise ValueError("Unknown country code")
            normalized = code.upper()
            if normalized not in result:
                result.append(normalized)
        return result

    @staticmethod
    def _validate_timezone(value):
        if not isinstance(value, str) or not 1 <= len(value) <= 64 or "\x00" in value:
            raise ValueError("Invalid timezone")
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Invalid timezone") from None
        return value

    # ---- sources / curation -------------------------------------------------

    def _curation_setup_error(self, settings, key):
        if not str(settings.get("query") or "").strip():
            return "Enter a persistent preference for automatic curation"
        llm = LlmClient(
            settings.get("ai_endpoint") or "", settings.get("ai_model") or "", key,
            provider=settings.get("ai_provider") or "openai-compatible",
        )
        labels = {
            "model": "AI model", "endpoint": "AI endpoint", "credential": "AI credential",
        }
        missing = llm.missing_settings()
        return f"Automatic curation requires {labels[missing[0]]}" if missing else ""

    def _set_curation_error(self, message):
        self._curation_error = message
        self._store.meta_set("curation_error", message)

    def _set_curation_success(self, now):
        self._curation_last_success = now
        self._store.meta_set("curation_last_success", now)
        self._set_curation_error("")

    def _reset_curation_outcome(self):
        self._curation_last_success = None
        self._store.meta_set("curation_last_success", "")
        self._set_curation_error("")

    def run_curation(self, now=None):
        now = time.time() if now is None else now
        with self._refresh_lock:
            settings = self._settings()
            if not settings.get("auto_record"):
                self._set_curation_error("")
                return self._cancel_future_auto(now, exclude=Toggle.OFF)
            query = str(settings.get("query") or "").strip()
            if not query:
                self._set_curation_error("")
                return self._cancel_future_auto(now, exclude=Toggle.OFF)
            llm = self._llm(settings)
            if not llm.available():
                message = "AI settings are incomplete"
                self._set_curation_error(message)
                return {"skipped": True, "reason": message}
            candidates = self._upcoming_programmes(now)
            curator = Curator(llm)
            self._set_curation_error("")
            self._curation_running = True
            try:
                interest = curator.select(
                    query, candidates, now=now,
                    max_candidates=int(self._config["llm"]["max_programmes"]),
                )
            except Exception as error:
                _LOG.warning("Curation selection failed; keeping existing schedules: %s", error)
                if self._settings()["revision"] == settings["revision"]:
                    self._set_curation_error(str(error))
                return {"error": str(error), "skipped": True}
            finally:
                self._curation_running = False
            if self._settings()["revision"] != settings["revision"] or self._stop_event.is_set():
                return {"skipped": True, "reason": "Settings changed or service stopped"}
            selected = []
            seen = set()
            for row in interest:
                identifier = row["id"]
                if identifier in seen:
                    continue
                programme = self._store.programme(identifier)
                if programme is None or programme["start"] <= now:
                    continue
                if self._is_excluded(programme, now):
                    continue
                channel = self._store.channel(programme["channel_id"])
                if channel is None or channel.get("state") != "enabled" or not channel.get("streams"):
                    continue
                seen.add(identifier)
                selected.append((programme, normalize_genre(row.get("genre"))))
            if self._stop_event.is_set() or self._settings()["revision"] != settings["revision"]:
                return {"skipped": True, "reason": "Settings changed or service stopped"}
            self._remove_future_auto(now)
            scheduled = 0
            for programme, genre in selected:
                if self._stop_event.is_set() or self._settings()["revision"] != settings["revision"]:
                    self._remove_future_auto(now)
                    return {"skipped": True, "reason": "Settings changed or service stopped"}
                if self._active_job_for_programme(programme) is not None:
                    continue
                if self._create_job(
                    programme, RecordingOrigin.INTEREST.value, RecordingMode.ONCE, "", now,
                    ai_genre=genre,
                ) is not None:
                    scheduled += 1
            self._set_curation_success(now)
            return {"interest": len(interest), "scheduled": scheduled}

    def _upcoming_programmes(self, now):
        rows = self._store.guide_rows(now=now, start_min=now)
        enabled = {
            channel["id"] for channel in self._store.channels()
            if channel.get("state") == "enabled" and channel.get("streams")
        }
        result = []
        for row in rows:
            if row["start"] <= now or row["channel_id"] not in enabled:
                continue
            if self._is_excluded(row, now):
                continue
            result.append(row)
        return result

    def _is_excluded(self, programme, now):
        return self._store.excluded(
            programme["title"], programme["channel_id"], programme["start"], _AIRING_SHIFT, now,
        )

    def _remove_future_auto(self, now):
        removed = 0
        for job in self._store.jobs_by_stage(_SCHEDULED):
            if job.get("origin") == RecordingOrigin.INTEREST.value:
                removed += bool(self._store.cancel_job(job["id"]))
        return removed

    def _cancel_future_auto(self, now, exclude=Toggle.ON):
        removed = 0
        for job in self._store.jobs_by_stage(_SCHEDULED):
            if job.get("origin") != RecordingOrigin.INTEREST.value:
                continue
            if not self._store.cancel_job(job["id"]):
                continue
            if exclude is Toggle.ON:
                self._store.add_exclusion(
                    job["title"], job["channel_id"], job["broadcast_start"],
                    job["end"] + _EXCLUSION_GRACE,
                )
            removed += 1
        return {"cancelled": removed}

    def discover(self, query, now=None):
        now = time.time() if now is None else now
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_LENGTH:
            raise ValueError("Enter a discovery query")
        llm = self._llm()
        if not llm.available():
            raise AiUnavailable("AI settings are incomplete")
        candidates = self._upcoming_programmes(now)
        curator = Curator(llm)
        try:
            rows = curator.discover(
                query, candidates, now=now,
                max_candidates=int(self._config["llm"]["max_programmes"]),
            )
        except (LlmError, RuntimeError) as error:
            raise AiUnavailable(str(error)) from None
        items = []
        for row in rows:
            programme = self._store.programme(row["id"])
            if programme is not None:
                items.append(self._guide_item(programme, self._scheduled_map(), Toggle.OFF))
        return {"items": items}

    # ---- guide / scheduling -------------------------------------------------

    def _active_job_for(self, programme_id, broadcast_start):
        programme = self._store.programme(programme_id)
        if programme is None:
            return None
        return self._active_job_for_programme(programme, broadcast_start)

    def _active_job_for_programme(self, programme, broadcast_start=None):
        start = float(programme["start"] if broadcast_start is None else broadcast_start)
        title = normalize_word(programme.get("title"))
        for job in self._active_jobs():
            if job.get("programme_id") == programme["id"]:
                return job
            if (
                job.get("channel_id") == programme["channel_id"]
                and abs(float(job["broadcast_start"]) - start) < 1
                and normalize_word(job.get("title")) == title
            ):
                return job
        return None

    def _active_jobs(self):
        stages = (_SCHEDULED, *[stage.value for stage in ACTIVE_STAGES])
        return [job for job in self._store.jobs() if job["stage"] in stages]

    def _scheduled_map(self):
        by_programme = {}
        by_airing = {}
        for job in self._active_jobs():
            if job.get("programme_id"):
                by_programme[job["programme_id"]] = job
            by_airing[(job["channel_id"], round(float(job["broadcast_start"])))] = job
        return (by_programme, by_airing)

    def _scheduled_for(self, programme, scheduled_map):
        by_programme, by_airing = scheduled_map
        job = by_programme.get(programme["id"])
        if job is None:
            job = by_airing.get((programme["channel_id"], round(float(programme["start"]))))
        if job is not None and normalize_word(job.get("title")) != normalize_word(programme.get("title")):
            job = None
        return job

    def _guide_item(self, programme, scheduled_map, include_scheduled=Toggle.ON):
        channel = self._store.channel(programme["channel_id"]) or {}
        job = (
            self._scheduled_for(programme, scheduled_map)
            if include_scheduled is Toggle.ON else None
        )
        item = {
            "id": programme["id"],
            "channel_id": programme["channel_id"],
            "channel_name": programme.get("channel_name") or channel.get("name", ""),
            "country": programme.get("country") or channel.get("country", ""),
            "channel_logo_url": f"/api/artwork/{quote(programme['channel_id'], safe='')}",
            "start": programme["start"],
            "end": programme["end"],
            "title": programme["title"],
            "original_title": programme.get("original_title", ""),
            "subtitle": programme.get("subtitle", ""),
            "description": programme.get("description", ""),
            "year": programme.get("year", ""),
            "categories": list(programme.get("categories") or []),
            "language": programme.get("language", ""),
            "season": programme.get("season"),
            "episode": programme.get("episode"),
            "episode_num": programme.get("episode_num", ""),
            "scheduled": job is not None,
            "job_id": job["id"] if job else "",
            "job_stage": job["stage"] if job else "",
            "job_origin": job["origin"] if job else "",
            "series_rule_id": job.get("series_rule_id", "") if job else "",
            "stream_available": bool(channel.get("streams")),
        }
        return item

    def _parse_day(self, date_text, settings):
        try:
            year, month, day = (int(part) for part in date_text.split("-"))
            start = datetime(year, month, day, tzinfo=self._zone(settings))
            end = start + timedelta(days=1)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid day filter; use YYYY-MM-DD") from None
        return start.timestamp(), end.timestamp()

    @staticmethod
    def _parse_bool(value):
        if isinstance(value, Toggle):
            return value
        if isinstance(value, bool):
            return Toggle.ON if value else Toggle.OFF
        if value in ("true", "1", "yes"):
            return Toggle.ON
        if value in ("false", "0", "no", ""):
            return Toggle.OFF
        raise ValueError("Invalid boolean flag")

    def guide(self, *, date=None, country=None, channel=None, genre=None, q=None,
              scheduled_only=Toggle.OFF, page=1, page_size=30, now=None):
        now = time.time() if now is None else now
        settings = self._settings()
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ValueError("Invalid page")
        if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= 100:
            raise ValueError("Invalid page size")
        if q is not None and (not isinstance(q, str) or len(q) > MAX_QUERY_LENGTH):
            raise ValueError("Search text is too long")
        for label, value, limit in (
            ("country", country, 2), ("channel", channel, 200), ("genre", genre, 100),
        ):
            if value and (not isinstance(value, str) or len(value) > limit):
                raise ValueError(f"Invalid {label} filter")
        start_min = start_max = None
        live_only = Toggle.OFF
        if date:
            if not isinstance(date, str):
                raise ValueError("Invalid day filter")
            if date == "live":
                live_only = Toggle.ON
            else:
                start_min, start_max = self._parse_day(date, settings)
        scheduled_flag = self._parse_bool(scheduled_only)
        start = (page - 1) * page_size
        rows, total = self._store.guide_rows(
            now=now, start_min=start_min, start_max=start_max,
            country=(country or "").upper(), channel=channel or "",
            search=(q or "").strip(), category=genre or "",
            scheduled_only=scheduled_flag, live_only=live_only,
            pagination=(page_size, min(start, 2**63 - 1)),
        )
        scheduled_map = self._scheduled_map()
        items = [
            self._guide_item(row, scheduled_map)
            for row in rows
        ]
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_more": start + page_size < total,
            "categories": self._store.categories_in_use(now),
            "now": now,
            "timezone": settings["timezone"],
        }

    def _programme_for_schedule(self, programme_id, now):
        if not isinstance(programme_id, str) or not programme_id or len(programme_id) > 200:
            raise ValueError("Invalid programme ID")
        programme = self._store.programme(programme_id)
        if programme is None:
            raise KeyError("Programme not found")
        if float(programme["end"]) <= now:
            raise ValueError("Programme has already ended")
        return programme

    def schedule(self, programme_id, mode="once", now=None):
        now = time.time() if now is None else now
        if mode not in (RecordingMode.ONCE.value, RecordingMode.SERIES.value):
            raise ValueError("mode must be once or series")
        programme = self._programme_for_schedule(programme_id, now)
        settings = self._settings()
        channel = self._store.channel(programme["channel_id"])
        if channel is None or channel.get("state") != "enabled" or not channel.get("streams"):
            raise ValueError("Channel has no accessible stream")
        if mode == RecordingMode.SERIES.value:
            rule_id = "r-" + uuid.uuid4().hex[:20]
            self._store.create_rule({
                "id": rule_id, "title": programme["title"],
                "channel_id": programme["channel_id"],
                "channel_name": programme.get("channel_name") or channel["name"],
                "country": programme.get("country") or channel.get("country", ""),
                "created": now, "updated": now,
            })
            job_ids = self._schedule_series_airings(rule_id, programme["channel_id"],
                                                    programme["title"], now, settings)
            if not job_ids:
                self._store.delete_rule(rule_id)
                return {"id": None, "job_ids": [], "message": "No upcoming airings"}
            return {"id": rule_id, "job_ids": job_ids}
        existing = self._active_job_for(programme["id"], programme["start"])
        if existing is not None:
            return {"id": existing["id"], "job_ids": [existing["id"]], "existing": True}
        job_id = self._create_job(programme, RecordingOrigin.MANUAL.value, RecordingMode.ONCE, "", now)
        if job_id is None:
            raise RuntimeError("Could not schedule recording")
        return {"id": job_id, "job_ids": [job_id]}

    def _schedule_series_airings(self, rule_id, channel_id, title, now, settings):
        rows = self._store.guide_rows(now=now, start_min=now, channel=channel_id)
        target = normalize_word(title)
        job_ids = []
        for row in rows:
            if normalize_word(row["title"]) != target or float(row["end"]) <= now:
                continue
            if self._active_job_for_programme(row) is not None:
                continue
            job_id = self._create_job(
                row, RecordingOrigin.MANUAL.value, RecordingMode.SERIES, rule_id, now, settings,
            )
            if job_id is not None:
                job_ids.append(job_id)
        return job_ids

    def _sync_series_rules(self, now):
        settings = self._settings()
        for rule in self._store.rules():
            self._schedule_series_airings(
                rule["id"], rule["channel_id"], rule["title"], now, settings,
            )

    def _move_manual_jobs(self, now):
        """Adjust only uniquely identifiable future airings."""
        for job in self._store.jobs_by_stage(_SCHEDULED):
            if job["origin"] != RecordingOrigin.MANUAL.value or job["broadcast_start"] <= now:
                continue
            if self._store.programme(job["programme_id"]):
                continue
            start = job["broadcast_start"]
            snapshot = job["snapshot"]
            rows = self._store.guide_rows(
                now=now, start_min=max(now, start - _AIRING_SHIFT),
                start_max=start + _AIRING_SHIFT, channel=job["channel_id"],
            )
            matches = [
                row for row in rows
                if normalize_word(row["title"]) == normalize_word(job["title"])
                and all(
                    snapshot.get(key) in (None, "") or snapshot[key] == row.get(key)
                    for key in ("subtitle", "season", "episode")
                )
            ]
            if len(matches) != 1:
                continue
            row = matches[0]
            existing = self._active_job_for_programme(row)
            if existing and existing["id"] != job["id"]:
                continue
            old_end = job["broadcast_end"]
            self._store.update_job_if(
                job["id"], (_SCHEDULED,), programme_id=row["id"],
                start=max(now, row["start"] - (start - job["start"])),
                end=row["end"] + (job["end"] - old_end),
                broadcast_start=row["start"], broadcast_end=row["end"], updated=now,
                snapshot={**snapshot, "programme_id": row["id"],
                          "broadcast_start": row["start"], "broadcast_end": row["end"]},
            )

    def _create_job(self, programme, origin, mode, rule_id, now, settings=None, ai_genre=None):
        settings = settings or self._settings()
        padding = self._padding(settings)
        broadcast_start = float(programme["start"])
        broadcast_end = float(programme["end"])
        if broadcast_end <= now or broadcast_end <= broadcast_start:
            return None
        channel = self._store.channel(programme["channel_id"])
        if channel is None or channel.get("state") != "enabled":
            return None
        streams = [
            url for url in (channel.get("streams") or [])
            if isinstance(url, str) and url.startswith(("http://", "https://"))
            and not any(c.isspace() or ord(c) < 32 for c in url)
        ]
        if not streams:
            return None
        streams.sort(key=lambda url: (not url.startswith("https://"), url))
        start = broadcast_start - padding["start"]
        if start < now:
            start = now
        end = broadcast_end + padding["end"]
        if end <= start:
            return None
        snapshot = {
            "programme_id": programme["id"],
            "title": programme["title"],
            "original_title": programme.get("original_title", ""),
            "subtitle": programme.get("subtitle", ""),
            "description": programme.get("description", ""),
            "year": programme.get("year", ""),
            "categories": list(programme.get("categories") or []),
            "ai_genre": normalize_genre(ai_genre),
            "language": programme.get("language", ""),
            "season": programme.get("season"),
            "episode": programme.get("episode"),
            "episode_num": programme.get("episode_num", ""),
            "channel_id": programme["channel_id"],
            "channel_name": programme.get("channel_name") or channel["name"],
            "country": programme.get("country") or channel.get("country", ""),
            "broadcast_start": broadcast_start,
            "broadcast_end": broadcast_end,
            "stream_url": streams[0],
            "stream_candidates": streams,
        }
        job_id = "j-" + uuid.uuid4().hex[:20]
        job = {
            "id": job_id, "programme_id": programme["id"],
            "title": programme["title"], "channel_id": programme["channel_id"],
            "channel_name": snapshot["channel_name"],
            "country": snapshot["country"],
            "origin": origin, "mode": mode, "series_rule_id": rule_id,
            "stream_url": streams[0], "snapshot": snapshot,
            "start": start, "end": end,
            "broadcast_start": broadcast_start, "broadcast_end": broadcast_end,
            "stage": _SCHEDULED, "progress": None, "encoder": "", "error": "",
            "attempts": 0, "temp_path": "", "media_id": "",
            "created": now, "updated": now, "started": None, "outcome": None,
            "stopped": 0,
        }
        inserted, _row = self._store.create_job(job)
        if not inserted:
            return None
        return job_id

    def delete_recording(self, recording_id, now=None):
        now = time.time() if now is None else now
        if not isinstance(recording_id, str) or not 1 <= len(recording_id) <= 100:
            raise ValueError("Invalid recording ID")
        rule = self._store.rule(recording_id)
        if rule is not None:
            self._store.delete_rule(recording_id)
            return {"ok": True, "id": recording_id, "cancelled_rule": True}
        job = self._store.job(recording_id)
        if job is None:
            raise KeyError("Recording not found")
        if job["stage"] != _SCHEDULED:
            raise Conflict("Only future scheduled recordings can be cancelled here")
        if not self._store.cancel_job(recording_id):
            raise Conflict("Recording is no longer scheduled")
        if job.get("origin") == RecordingOrigin.INTEREST.value:
            self._store.add_exclusion(
                job["title"], job["channel_id"], job["broadcast_start"],
                job["end"] + _EXCLUSION_GRACE,
            )
        return {"ok": True, "id": recording_id}

    # ---- channels -----------------------------------------------------------

    def channels(self, now=None):
        now = time.time() if now is None else now
        settings = self._settings()
        rows = []
        for channel in self._store.channels():
            guide = bool(channel.get("guide_site")) or self._store.channel_has_programmes(channel["id"])
            streams = channel.get("streams") or []
            rows.append({
                "id": channel["id"], "name": channel["name"],
                "country": channel.get("country") or "",
                "country_name": COUNTRIES.get(channel.get("country") or "", channel.get("country") or ""),
                "logo_url": f"/api/artwork/{quote(channel['id'], safe='')}",
                "has_guide": guide,
                "stream_count": len(streams),
                "stream_available": bool(streams),
                "enabled": channel.get("state") == "enabled",
            })
        rows.sort(key=lambda row: (row["name"].casefold(), row["id"]))
        return {"countries": list(settings.get("countries") or []), "available": rows}

    def regenerate_poster(self, media_id, now=None):
        now = time.time() if now is None else now
        return self._library.regenerate_poster(media_id, now)

    def media_playlist(self, media_id, base_url):
        return self._library.media_playlist(media_id, base_url)

    def channel_playlist(self, channel_id, base_url, now=None):
        now = time.time() if now is None else now
        return self._library.channel_playlist(channel_id, base_url, now)

    def set_channel_state(self, channel_id, state, now=None):
        if not isinstance(channel_id, str) or not 1 <= len(channel_id) <= 200:
            raise ValueError("Invalid channel ID")
        if not isinstance(state, ChannelState):
            raise ValueError("Invalid channel state")
        now = time.time() if now is None else now
        channel = self._store.set_channel_state(channel_id, state.value, now)
        if channel is None:
            raise KeyError("Channel not found")
        if state is ChannelState.DISABLED:
            self._cancel_channel_schedules(channel_id)
        self._sources.sync_grabber()
        _LOG.info("Channel %s: %s", channel_id, channel["state"])
        return {"ok": True, "id": channel_id, "enabled": state is ChannelState.ENABLED}

    def _cancel_channel_schedules(self, channel_id):
        for job in self._store.jobs_by_stage(_SCHEDULED):
            if job.get("channel_id") == channel_id:
                self._store.cancel_job(job["id"])

    # ---- activity / stop ----------------------------------------------------

    def activity(self, now=None):
        now = time.time() if now is None else now
        for row in self._store.prune_activity(now):
            self._cleanup_job_files(row)
        jobs = []
        for job in self._store.jobs():
            if job["stage"] == _SCHEDULED:
                continue
            stage = job["stage"]
            if stage in (_READY, _FAILED):
                outcome = job.get("outcome") or job.get("updated") or 0
                if outcome <= now - ACTIVITY_RETENTION_SECONDS:
                    continue
            if job.get("kind") == _KIND_DEDUPE:
                snapshot = job.get("snapshot") or {}
                label = _DEDUPE_LABELS.get(stage, stage.title())
                jobs.append({
                    "id": job["id"],
                    "kind": _KIND_DEDUPE,
                    "title": job["title"],
                    "stage": stage,
                    "status": label,
                    "label": label,
                    "progress": job.get("progress"),
                    "determinate": stage == _FINGERPRINTING,
                    "total": int(snapshot.get("total") or 0),
                    "processed": int(snapshot.get("processed") or 0),
                    "deleted": list(snapshot.get("deleted") or []),
                    "skipped": int(snapshot.get("skipped") or 0),
                    "failed": int(snapshot.get("failed") or 0),
                    "error": job.get("error") or "",
                    "started": job.get("started"),
                    "outcome": job.get("outcome"),
                    "updated_at": job.get("updated") or job.get("created"),
                    "created_at": job.get("created"),
                    "can_stop": False,
                    "can_finish": False,
                })
                continue
            label = _STAGE_BY_STATUS.get(stage, stage.title())
            encoder = ""
            if stage == _ENCODING or (stage in (_ENRICHING, _READY) and job.get("encoder")):
                encoder = _ENCODER_LABELS.get(job.get("encoder") or "", job.get("encoder") or "")
            jobs.append({
                "id": job["id"],
                "kind": _KIND_RECORDING,
                "title": job["title"],
                "channel_id": job["channel_id"],
                "channel_name": job["channel_name"],
                "country": job.get("country") or "",
                "channel_logo_url": f"/api/artwork/{quote(job['channel_id'], safe='')}",
                "stage": stage,
                "status": label,
                "label": label,
                "progress": job.get("progress"),
                "determinate": stage in (_RECORDING, _ENCODING),
                "encoder": encoder if stage == _ENCODING else "",
                "error": job.get("error") or "",
                "start": job["start"],
                "end": job["end"],
                "broadcast_start": job["broadcast_start"],
                "broadcast_end": job["broadcast_end"],
                "started": job.get("started"),
                "outcome": job.get("outcome"),
                "updated_at": job.get("updated") or job.get("created"),
                "created_at": job.get("created"),
                "can_stop": stage in STOPPABLE_STAGES,
                "can_finish": stage == _RECORDING,
                "origin": job.get("origin") or RecordingOrigin.MANUAL.value,
                "mode": job.get("mode") or "once",
                "media_id": job.get("media_id") or "",
            })
        def activity_key(row):
            if row["stage"] not in (_READY, _FAILED):
                when = row.get("started") or row.get("updated_at") or row.get("created_at") or 0
                return (0, -float(when), row["id"])
            when = row.get("outcome") or row.get("updated_at") or row.get("created_at") or 0
            return (1, -float(when), row["id"])

        jobs.sort(key=activity_key)
        counts = {"active": 0, "finished": 0, "failed": 0}
        for row in jobs:
            if row["stage"] == _READY:
                counts["finished"] += 1
            elif row["stage"] == _FAILED:
                counts["failed"] += 1
            else:
                counts["active"] += 1
        return {
            "jobs": jobs,
            "summary": counts,
            "counts": counts,
            "timezone": self._settings()["timezone"],
            "now": now,
        }

    def set_recording_paused(self, paused, now=None):
        if type(paused) is not bool:
            raise ValueError("paused must be true or false")
        now = time.time() if now is None else now
        with self._pause_lock:
            self._recording_paused = paused
            self._store.meta_set("recording_paused", "1" if paused else "0")
            if paused:
                for job in self._store.jobs_by_stage(_RECORDING):
                    self._store.update_job_if(
                        job["id"], (_RECORDING,), stage=_FAILED,
                        error=_PAUSED_STOP_REASON, outcome=now, updated=now,
                        progress=None, stopped=1,
                    )
        _LOG.info("Recordings %s", "paused" if paused else "resumed")
        return {"ok": True, "paused": paused}

    def stop_job(self, job_id, now=None):
        now = time.time() if now is None else now
        if not isinstance(job_id, str) or not 1 <= len(job_id) <= 100:
            raise ValueError("Invalid job ID")
        job = self._store.job(job_id)
        if job is None:
            raise KeyError("Job not found")
        stage = job["stage"]
        if stage not in STOPPABLE_STAGES:
            raise Conflict("Only active Recording or Encoding can be stopped")
        reason = (
            StoppedReason.RECORDING.value if stage == _RECORDING
            else StoppedReason.ENCODING.value
        )
        updated = self._store.update_job_if(
            job_id, (stage,), stage=_FAILED, error=reason, outcome=now,
            updated=now, progress=None, stopped=1,
        )
        if updated is None:
            raise Conflict("Job is no longer stoppable")
        return {"ok": True, "id": job_id, "stage": _FAILED, "error": reason}

    def finish_recording(self, job_id, now=None):
        """Close the active capture cleanly so it enters verification and encoding."""
        if not isinstance(job_id, str) or not 1 <= len(job_id) <= 100:
            raise ValueError("Invalid job ID")
        job = self._store.job(job_id)
        if job is None:
            raise KeyError("Job not found")
        if job["stage"] != _RECORDING:
            raise Conflict("Only an active recording can be finished for encoding")
        active = self._active_captures.get(job_id)
        if active is None:
            raise Conflict("Recording is not active")
        active["capture"].stop("completed")
        return {"ok": True, "id": job_id, "stage": _RECORDING}

    # ---- status -------------------------------------------------------------

    def status(self, now=None):
        now = time.time() if now is None else now
        settings = self._settings()
        cap = self._cap_bytes(settings)
        reserve = self._reserve_bytes()
        usage = self._library.storage_usage(cap, now)
        sources = []
        for row in self._store.sources():
            sources.append(dict(row))
        known = {row["name"] for row in sources}
        for name in (Source.CHANNELS.value, Source.EPG.value):
            if name not in known:
                sources.append({
                    "name": name, "last_success": None, "last_attempt": None, "error": None,
                })
        llm = self._llm(settings)
        query = str(settings.get("query") or "").strip()
        if self._curation_running:
            curation_state, curation_error = "running", ""
        elif not settings.get("auto_record"):
            curation_state, curation_error = "off", ""
        elif not query:
            curation_state, curation_error = "no_preference", ""
        elif self._curation_error:
            curation_state, curation_error = "error", self._curation_error
        elif not llm.available():
            curation_state = "error"
            curation_error = "AI settings are incomplete"
        elif self._curation_last_success:
            curation_state, curation_error = "success", ""
        else:
            curation_state, curation_error = "waiting", ""
        counts = self._store.job_counts()
        suspended = self._suspended_reason or self._library.storage_suspended(cap, reserve, now)
        return {
            "version": release_version(),
            "recording_paused": self._recording_paused,
            "timezone": settings["timezone"],
            "countries": list(settings.get("countries") or []),
            "storage": {
                **usage,
                "suspended_reason": suspended,
                "reserve_bytes": reserve,
            },
            "sources": sources,
            "guide": {
                "last_success": next((r["last_success"] for r in sources if r["name"] == Source.EPG.value), None),
                "error": next((r["error"] for r in sources if r["name"] == Source.EPG.value), None),
                "refresh_pending": bool(settings.get("guide_refresh_pending")),
            },
            "ai": {
                "curation_state": curation_state,
                "curation_error": curation_error,
                "curation_running": self._curation_running,
                "curation_last_success": self._curation_last_success,
            },
            "queue": {
                "scheduled": counts.get(_SCHEDULED, 0),
                "recording": counts.get(_RECORDING, 0),
                "verifying": counts.get(_VERIFYING, 0),
                "encoding": counts.get(_ENCODING, 0),
                "enriching": counts.get(_ENRICHING, 0),
                "active": sum(counts.get(stage, 0) for stage in (_RECORDING, _VERIFYING, _ENCODING, _ENRICHING)),
                "finished": counts.get(_READY, 0),
                "failed": counts.get(_FAILED, 0),
            },
            "encoder": self._variant.value,
            "output_format": "H.264 / AAC / MP4",
            "now": now,
        }

    def library_home(self, now=None):
        now = time.time() if now is None else now
        return self._library.home(now)

    def list_media(self, **kwargs):
        return self._library.list_media(**kwargs)

    def get_media(self, media_id, now=None):
        now = time.time() if now is None else now
        return self._library.get_media(media_id, now)

    def update_progress(self, media_id, position, now=None):
        now = time.time() if now is None else now
        return self._library.update_progress(media_id, position, now)

    def set_favorite(self, media_id, state, now=None):
        now = time.time() if now is None else now
        return self._library.set_favorite(media_id, state, now)

    def delete_media(self, media_id, now=None):
        now = time.time() if now is None else now
        result = self._library.delete_media(media_id, now)
        self._dedupe.forget(media_id)
        return result

    def series_list(self, now=None):
        now = time.time() if now is None else now
        return self._library.series_list(now)

    def series(self, key, now=None):
        now = time.time() if now is None else now
        return self._library.series(key, now)

    def begin_playback(self, media_id):
        return self._library.begin_playback(media_id)

    def end_playback(self, media_id):
        self._library.end_playback(media_id)

    def artwork_path(self, identifier, now=None):
        now = time.time() if now is None else now
        return self._library.artwork_path(identifier, now)

    # ---- workers ------------------------------------------------------------

    def _storage_block(self, now):
        settings = self._settings()
        cap = self._cap_bytes(settings)
        reserve = self._reserve_bytes()
        protected = set(self._library.playing_ids())
        for active in self._store.active_media_paths():
            if active.get("id"):
                protected.add(active["id"])
        for job in self._store.jobs():
            if job["stage"] in ACTIVE_STAGES and job.get("media_id"):
                protected.add(job["media_id"])
        result = self._library.clean_storage(
            cap, reserve, now, protected=protected,
        )
        self._suspended_reason = result["suspended_reason"]
        return self._suspended_reason

    def maintain(self, now=None):
        now = time.time() if now is None else now
        for row in self._store.prune_activity(now):
            self._cleanup_job_files(row)
        self._store.purge_expired_programmes(now)
        self._store.prune_exclusions(now)
        self._storage_block(now)
        self._library.cleanup_artwork()
        return self.status(now)

    def _scheduler_loop(self):
        while not self._stop_event.is_set():
            now = time.time()
            try:
                self._poll_captures(now)
                self._launch_due(now)
            except Exception:
                _LOG.exception("Scheduler loop error")
            self._stop_event.wait(_SCHEDULER_POLL)
        self._drain_captures()

    def _drain_captures(self):
        now = time.time()
        for job_id, active in list(self._active_captures.items()):
            capture = active["capture"]
            capture.stop("shutdown")
            capture.poll()
            job = self._store.job(job_id)
            if job is not None and job["stage"] == _RECORDING:
                self._fail_job(job_id, "Recording interrupted by service stop", now)
                job = self._store.job(job_id)
            self._cleanup_job_files(job or {"id": job_id})
            del self._active_captures[job_id]

    def _poll_captures(self, now):
        for job_id, active in list(self._active_captures.items()):
            capture = active["capture"]
            job = self._store.job(job_id)
            if job is None or job["stage"] != _RECORDING:
                capture.stop("stopped")
                capture.poll()
                self._cleanup_job_files(job or {"id": job_id})
                del self._active_captures[job_id]
                continue
            code = capture.poll()
            if code is None and now >= active["end"] and capture.reason is None:
                capture.stop("completed")
                code = capture.poll()
            if code is None:
                self._update_recording_progress(job, now)
                continue
            del self._active_captures[job_id]
            if capture.reason in ("stopped", "shutdown"):
                self._cleanup_job_files(job)
                continue
            finished_ok = code == 0
            if not finished_ok:
                attempts = int(job.get("attempts") or 0) + 1
                attempts_limit = int(self._config["recording"].get("reconnect_attempts", 3))
                if attempts <= attempts_limit and now < active["end"]:
                    job = self._store.update_job_if(
                        job_id, (_RECORDING,), attempts=attempts, updated=now,
                    )
                    if job is None:
                        self._cleanup_job_files({"id": job_id})
                        continue
                    self._cleanup_job_files(job)
                    self._launch_capture(job, now)
                    continue
                self._fail_job(job_id, f"Capture failed (code {code})", now)
                self._cleanup_job_files(job)
                continue
            try:
                capture.complete()
                temp = job.get("temp_path") or f"{job_id}.capture.mkv"
                verifying = self._store.update_job_if(
                    job_id, (_RECORDING,), stage=_VERIFYING, progress=None,
                    temp_path=temp, updated=now,
                )
                if verifying is not None:
                    _LOG.info("Verifying: id=%s", job_id)
                else:
                    self._cleanup_job_files(job)
            except (OSError, ValueError) as error:
                self._fail_job(job_id, str(error), now)
                self._cleanup_job_files(job)

    def _update_recording_progress(self, job, now):
        start = float(job["start"])
        end = float(job["end"])
        if end <= start:
            return
        percent = round(max(0.0, min(100.0, 100.0 * (now - start) / (end - start))), 1)
        self._store.update_job(job["id"], progress=percent, updated=now)

    def _launch_due(self, now):
        jobs = self._store.jobs_by_stage(_SCHEDULED)
        if not jobs:
            return
        settings = self._settings()
        max_parallel = int(settings["max_parallel"])
        for job in jobs:
            if self._stop_event.is_set():
                return
            channel = self._store.channel(job["channel_id"])
            if channel is None or channel.get("state") != "enabled":
                self._store.cancel_job(job["id"])
                continue
            start = float(job["start"])
            if start > now:
                continue
            with self._pause_lock:
                if self._recording_paused:
                    self._fail_job(job["id"], _PAUSED_MISSED_REASON, now)
                    continue
            if float(job["end"]) <= now or float(job["broadcast_end"]) <= now:
                self._fail_job(job["id"], "Recording missed: capture window ended", now)
                continue
            if now - start > _LAUNCH_GRACE_SECONDS:
                self._fail_job(job["id"], "Recording missed: start time passed", now)
                continue
            if len(self._active_captures) >= max_parallel:
                self._fail_job(job["id"], "Recording missed: no recorder available", now)
                continue
            blocked = self._storage_block(now)
            if blocked:
                self._fail_job(job["id"], f"Recording missed: {blocked}", now)
                continue
            with self._pause_lock:
                if self._recording_paused:
                    self._fail_job(job["id"], _PAUSED_MISSED_REASON, now)
                    continue
                self._launch_capture(job, now)

    def _launch_capture(self, job, now):
        job_id = job["id"]
        filename = f"{job_id}.capture.mkv"
        try:
            candidates = job["snapshot"].get("stream_candidates") or [job["stream_url"]]
            stream_url = candidates[int(job.get("attempts") or 0) % len(candidates)]
            capture = self._captures.start(
                filename, stream_url,
                {"id": job_id, "title": job["title"], "end": float(job["end"])},
            )
        except OSError as error:
            self._fail_job(job_id, str(error), now)
            return
        updated = self._store.update_job_if(
            job_id, (_SCHEDULED, _RECORDING),
            stage=_RECORDING, progress=0.0, temp_path=filename,
            encoder="", error="", started=job.get("started") or now, updated=now,
        )
        if updated is None:
            capture.stop("stopped")
            return
        self._active_captures[job_id] = {
            "capture": capture, "end": float(job["end"]),
        }
        _LOG.info("Recording: started id=%s title=%s channel=%s", job_id, job["title"], job["channel_name"])

    def _verify_loop(self):
        while not self._stop_event.is_set():
            job = next(iter(self._store.jobs_by_stage(_VERIFYING)), None)
            if job is None:
                self._stop_event.wait(_WORKER_POLL)
                continue
            try:
                self._verify_job(job)
            except Exception:
                _LOG.exception("Verification worker error")
                self._fail_job(job["id"], "Verification failed", time.time())
                self._cleanup_job_files(job)

    def _verify_job(self, job):
        job_id = job["id"]
        temp = job.get("temp_path") or f"{job_id}.capture.mkv"
        try:
            path = self._staging_path(temp)
        except PermissionError:
            self._fail_job(job_id, "Verification failed: invalid temporary path", time.time())
            return
        if not path.is_file():
            self._fail_job(job_id, "Verification failed: temporary recording missing", time.time())
            self._cleanup_job_files(job)
            return
        try:
            valid = verify_video(path, self._stop_event)
        except InvalidVideo as error:
            self._fail_job(job_id, f"Verification failed: {error}", time.time())
            self._cleanup_job_files(job)
            return
        except (OSError, RuntimeError) as error:
            self._fail_job(job_id, f"Verification failed: {error}", time.time())
            self._cleanup_job_files(job)
            return
        if not valid:
            return
        now = time.time()
        updated = self._store.update_job_if(
            job_id, (_VERIFYING,), stage=_ENCODING, progress=0.0, updated=now,
        )
        if updated is None:
            self._cleanup_job_files(job)
            return
        _LOG.info("Encoding: started id=%s", job_id)

    def _encode_loop(self):
        while not self._stop_event.is_set():
            job = next(iter(self._store.jobs_by_stage(_ENCODING)), None)
            if job is None:
                self._stop_event.wait(_WORKER_POLL)
                continue
            try:
                self._encode_job(job)
            except Exception as error:
                _LOG.exception("Encoding worker error")
                self._fail_job(job["id"], f"Encoding failed: {error}", time.time())
                self._cleanup_job_files(job)
            finally:
                self._active_encoding = None

    def _encode_job(self, job):
        job_id = job["id"]
        temp = job.get("temp_path") or f"{job_id}.capture.mkv"
        try:
            source = self._staging_path(temp)
        except PermissionError:
            self._fail_job(job_id, "Encoding failed: invalid temporary path", time.time())
            return
        output = self._staging_path(f"{job_id}{_MEDIA_FILENAME_SUFFIX}")
        if not source.is_file():
            self._fail_job(job_id, "Encoding failed: source recording missing", time.time())
            self._cleanup_job_files(job)
            return
        run = EncodingRun(
            source, output, max(1.0, float(job["end"]) - float(job["start"])), self._variant,
        )
        updated = self._store.update_job_if(
            job_id, (_ENCODING,), encoder=self._variant.value,
            error="", updated=time.time(),
        )
        if updated is None:
            return
        run.start()
        self._active_encoding = (job_id, run)
        last_progress = 0.0
        try:
            while not self._stop_event.is_set():
                job_now = self._store.job(job_id)
                if job_now is None or job_now["stage"] != _ENCODING:
                    run.stop()
                    run.cleanup()
                    self._cleanup_job_files(job)
                    return
                try:
                    result = run.poll()
                except (OSError, RuntimeError, ValueError) as error:
                    run.stop()
                    run.cleanup()
                    self._fail_job(job_id, f"Encoding failed: {error}", time.time())
                    self._cleanup_job_files(job)
                    return
                if result is True:
                    break
                if result is False:
                    reason = run.validation_error()
                    run.cleanup()
                    self._fail_job(job_id, f"Encoding failed: {reason}", time.time())
                    self._cleanup_job_files(job)
                    return
                progress = run.progress()
                if progress is not None and progress - last_progress >= 1:
                    last_progress = progress
                    self._store.update_job_if(job_id, (_ENCODING,), progress=progress, updated=time.time())
                self._stop_event.wait(_STOP_POLL)
            if self._stop_event.is_set():
                run.stop()
                run.cleanup()
                return
            try:
                run.finish()
                check_output(probe_once(output))
                if not is_faststart(output):
                    raise ValueError("Output is not fast-start MP4")
            except Exception as error:
                run.cleanup()
                self._fail_job(job_id, f"Encoding failed: {error}", time.time())
                self._cleanup_job_files(job)
                return
            for suffix in ("", ".log"):
                try:
                    self._staging_path(f"{job_id}.capture.mkv{suffix}").unlink(missing_ok=True)
                except (OSError, PermissionError):
                    pass
            finalizing = self._store.update_job_if(
                job_id, (_ENCODING,), stage=_ENRICHING,
                temp_path=f"{job_id}{_MEDIA_FILENAME_SUFFIX}", progress=None, updated=time.time(),
            )
            if finalizing is None:
                self._cleanup_job_files({"id": job_id})
            else:
                _LOG.info("Finalizing: id=%s", job_id)
        finally:
            self._active_encoding = None

    def _enrich_loop(self):
        while not self._stop_event.is_set():
            job = next(iter(self._store.jobs_by_stage(_ENRICHING)), None)
            if job is None:
                self._stop_event.wait(_WORKER_POLL)
                continue
            try:
                self._enrich_job(job)
            except Exception:
                _LOG.exception("Finalization worker error")
                latest = self._store.job(job["id"])
                if latest is None or latest["stage"] != _ENRICHING:
                    continue
                try:
                    self._enrich_job(latest)
                except Exception as error:
                    self._fail_job(job["id"], f"Finalization failed: {error}", time.time())
                    self._cleanup_job_files(latest)

    def _enrich_job(self, job):
        job_id = job["id"]
        now = time.time()
        media = self._store.media_by_job(job_id)
        if media is not None:
            self._store.update_job(
                job_id, stage=_READY, media_id=media["id"], outcome=job.get("outcome") or now,
                error="", progress=None, temp_path="", updated=now,
            )
            self._cleanup_job_files(job)
            return
        temp = job.get("temp_path") or f"{job_id}{_MEDIA_FILENAME_SUFFIX}"
        try:
            staging_file = self._staging_path(temp)
        except PermissionError:
            self._fail_job(job_id, "Finalization failed: invalid staging path", now)
            return
        target = self._files.resolve(f"{job_id}{_MEDIA_FILENAME_SUFFIX}")
        if not staging_file.is_file():
            # A previous attempt may have moved the file before its DB transaction.
            if target.is_file() and not target.is_symlink():
                staging_file = target
            else:
                self._fail_job(job_id, "Finalization failed: encoded file missing", now)
                self._cleanup_job_files(job)
                return
        snapshot = job.get("snapshot") or {}
        try:
            info = probe_once(staging_file)
            check_output(info)
            if not is_faststart(staging_file):
                raise ValueError("Encoded file is not fast-start MP4")
        except Exception as error:
            self._fail_job(job_id, f"Finalization failed: {error}", now)
            self._cleanup_job_files(job)
            return

        video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
        duration = media_duration(info)
        title = snapshot.get("title") or job["title"] or "Untitled"
        original_title = snapshot.get("original_title") or ""
        release_year = _year_number(str(snapshot.get("year") or ""))
        synopsis = snapshot.get("description", "")
        genres = [normalize_genre(snapshot.get("ai_genre"))]
        media_id = "m-" + job_id[2:] if job_id.startswith("j-") else "m-" + uuid.uuid4().hex[:20]
        season = snapshot.get("season")
        episode = snapshot.get("episode")
        channel_id = snapshot.get("channel_id") or job["channel_id"]
        language = snapshot.get("language") or ""

        try:
            poster = self._artwork.frame(staging_file, media_id, duration) if duration > 0 else None
            poster = poster or self._artwork.fallback_poster(media_id, title)
        except Exception:
            _LOG.warning("Fallback artwork generation failed for %s", media_id)
            poster = ""

        series_key, series_title = "", ""
        if (season is not None or episode is not None) and normalize_word(title):
            identity = f"{channel_id}|{language}|{normalize_word(title)}"
            series_key = "epg:" + "".join(
                char if char.isalnum() else "-" for char in identity.lower()
            )[:120]
            series_title = title

        library_name = f"{job_id}{_MEDIA_FILENAME_SUFFIX}"
        target = self._files.resolve(library_name)
        if staging_file != target and not target.exists():
            try:
                staging_file.replace(target)
            except OSError:
                shutil.move(str(staging_file), str(target))
        size = target.stat().st_size
        media = {
            "id": media_id, "origin_job_id": job_id, "relative_path": library_name,
            "size": size, "duration": duration,
            "width": video.get("width"), "height": video.get("height"),
            "video_codec": "h264", "audio_codec": "aac" if audio else "",
            "pixel_format": "yuv420p",
            "title": title, "original_title": original_title,
            "release_year": release_year,
            "synopsis": synopsis, "genres": genres, "language": language,
            "channel_id": channel_id,
            "channel_name": snapshot.get("channel_name") or job["channel_name"],
            "country": snapshot.get("country") or job.get("country") or "",
            "recorded_at": snapshot.get("broadcast_start") or job["broadcast_start"],
            "added_at": now,
            "broadcast_start": snapshot.get("broadcast_start") or job["broadcast_start"],
            "broadcast_end": snapshot.get("broadcast_end") or job["broadcast_end"],
            "poster_path": poster, "origin": job.get("origin") or RecordingOrigin.MANUAL.value,
            "resume_position": 0, "playback_completed": 0, "favorite": 0,
            "series_key": series_key, "series_title": series_title,
            "season": season, "episode": episode,
            "state": _READY,
            "epg_snapshot": {
                key: value for key, value in snapshot.items()
                if key not in ("stream_url", "stream_candidates")
            },
            "updated_at": now,
        }
        self._store.publish_media(media, job_id, now)
        self._cleanup_job_files(job)
        self._cleanup_orphan_temp(job_id)
        self._storage_block(now)
        _LOG.info("Finished: job=%s media=%s", job_id, media_id)

    def _cleanup_orphan_temp(self, job_id):
        for name in (f"{job_id}.capture.mkv", f"{job_id}.capture.mkv.log"):
            try:
                self._staging_path(name).unlink(missing_ok=True)
            except (OSError, PermissionError):
                pass

    def _refresh_loop(self):
        interval = float(self._config["sources"]["refresh_minutes"]) * 60
        next_channels = next_guide = 0.0
        channels_synced = False
        while not self._stop_event.is_set():
            now = time.time()
            if now >= next_channels or self._refresh_event.is_set():
                self._refresh_event.clear()
                try:
                    settings = self._settings()
                    if settings.get("countries") or self._store.channels() or settings.get("guide_refresh_pending"):
                        channels_synced = self._sources.refresh_channels(now)
                    else:
                        channels_synced = True
                except Exception:
                    channels_synced = False
                    _LOG.exception("Scheduled channel refresh failed")
                next_channels = time.time() + interval
                next_guide = 0.0
            if now >= next_guide:
                try:
                    if self._store.channels() and self._sources.refresh_epg(now):
                        if (
                            channels_synced
                            and not self._refresh_event.is_set()
                            and self._settings().get("guide_refresh_pending")
                        ):
                            self._store.save_settings_fields({"guide_refresh_pending": False}, now)
                        self._move_manual_jobs(now)
                        self._sync_series_rules(now)
                        self._curation_event.set()
                except Exception:
                    _LOG.exception("Scheduled guide refresh failed")
                next_guide = time.time() + _GUIDE_POLL_SECONDS
            if self._curation_event.is_set():
                self._curation_event.clear()
                try:
                    self.run_curation()
                except Exception:
                    _LOG.exception("Automatic curation failed")
            self._stop_event.wait(_REFRESH_EVENT_TIMEOUT)

    def _maintenance_loop(self):
        while not self._stop_event.is_set():
            try:
                self.maintain()
            except Exception:
                _LOG.exception("Maintenance failed")
            self._stop_event.wait(_MAINTENANCE_SECONDS)

    def _encoding_active(self):
        return self._active_encoding is not None

    def _dedupe_loop(self):
        while not self._stop_event.is_set():
            try:
                self._dedupe.tick(time.time(), stop=self._stop_event)
            except Exception:
                _LOG.exception("Dedupe worker failed")
            self._stop_event.wait(_DEDUPE_POLL_SECONDS)

    def start_workers(self):
        targets = (
            ("scheduler", self._scheduler_loop), ("verify", self._verify_loop),
            ("encode", self._encode_loop), ("enrich", self._enrich_loop),
            ("sources", self._refresh_loop), ("maintenance", self._maintenance_loop),
            ("dedupe", self._dedupe_loop),
        )
        self._workers = [
            threading.Thread(target=target, name=name, daemon=True)
            for name, target in targets
        ]
        for worker in self._workers:
            worker.start()
        return self._workers

    def stop(self):
        self._stop_event.set()
        self._refresh_event.set()

    def wait(self):
        self._stop_event.wait()

    def join(self, timeout=None):
        for worker in self._workers:
            worker.join(timeout)


def _year_number(value):
    try:
        number = int(str(value).strip()[:4])
        return number if 1800 <= number < 2200 else None
    except (TypeError, ValueError):
        return None
