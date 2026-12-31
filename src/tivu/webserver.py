"""FastAPI transport: static UI, scoped JSON API and media streaming."""

import logging
from http import HTTPStatus
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from .domain import AiUnavailable, ChannelState, Conflict, Toggle
from .http_driver import bind_app
from .release import release_version

_LOG = logging.getLogger(__name__)
_WEB_ROOT = Path(__file__).resolve().parent / "web"
_ASSETS_ROOT = (_WEB_ROOT / "assets").resolve()
_MAX_BODY_BYTES = 65_536
_JSON_TYPE = "application/json"
_GZIP_MIN_BYTES = 500
_UNCOMPRESSED_PATHS = ("/api/artwork/", "/api/media/")
_UNCOMPRESSED_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".mp4")
_POSTER_CACHE = "private, max-age=31536000, immutable"
_LOGO_CACHE = "private, max-age=3600"
_MUTATING = {"POST", "PUT", "PATCH"}
_BODY_METHODS = _MUTATING | {"DELETE"}
_HTML = "text/html; charset=utf-8"
_MEDIA_TYPES = {
    ".html": _HTML,
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa")
_CSP = (
    "default-src 'self'; img-src 'self' data:; media-src 'self'; "
    "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
_SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"content-security-policy", _CSP.encode()),
)


def _error_payload(code, message):
    return {"error": {"code": code, "message": message}}


def _json_response(status, code, message, headers=()):
    response = JSONResponse(
        _error_payload(code, message), status_code=status,
        headers={key: value for key, value in headers},
    )
    return response


def _parse_host(value):
    if not isinstance(value, str) or not value or len(value) > 255:
        return None
    if any(char.isspace() or ord(char) < 33 for char in value):
        return None
    if any(char in value for char in "/@\\?#\"'"):
        return None
    try:
        parts = urlsplit(f"//{value}")
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts.hostname.lower(), port


def _allowed_hostname(hostname, configured):
    if hostname in configured or hostname == "localhost":
        return True
    try:
        address = ip_address(hostname)
        return (
            address.is_private or address.is_loopback
            or address.is_link_local
        )
    except ValueError:
        pass
    if "." not in hostname:
        return True
    return hostname.endswith(_LOCAL_SUFFIXES)


def _check_headers(scope, configured_hosts):
    headers = {key.lower(): value for key, value in scope.get("headers", [])}
    host_raw = headers.get(b"host", b"").decode("latin-1")
    host = _parse_host(host_raw)
    if host is None:
        return _json_response(HTTPStatus.BAD_REQUEST, "invalid_host", "Invalid Host header")
    if not _allowed_hostname(host[0], configured_hosts):
        return _json_response(HTTPStatus.BAD_REQUEST, "invalid_host", "Host is not allowed")

    method = scope.get("method", "GET").upper()
    if method in _BODY_METHODS:
        origin = headers.get(b"origin")
        if origin is not None:
            origin_text = origin.decode("latin-1").strip()
            try:
                parts = urlsplit(origin_text)
                origin_port = parts.port or (443 if parts.scheme == "https" else 80)
            except ValueError:
                return _json_response(HTTPStatus.FORBIDDEN, "invalid_origin", "Origin is not allowed")
            scheme = scope.get("scheme", "http")
            request_port = host[1] if host[1] is not None else (
                443 if scheme == "https" else 80
            )
            if (
                parts.scheme != scheme
                or (parts.hostname or "").lower() != host[0]
                or origin_port != request_port
                or origin_text == "null"
            ):
                return _json_response(HTTPStatus.FORBIDDEN, "invalid_origin", "Origin is not allowed")

        content_type = headers.get(b"content-type", b"").decode("latin-1").split(";")[0].strip().lower()
        length = headers.get(b"content-length", b"").decode("latin-1").strip()
        if content_type:
            if content_type != _JSON_TYPE:
                return _json_response(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "invalid_content_type",
                    "Content-Type must be application/json",
                )
        elif length not in ("", "0") or b"transfer-encoding" in headers:
            return _json_response(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "invalid_content_type",
                "Content-Type must be application/json",
            )
    return None


class SecurityMiddleware:
    """Host/Origin checks, JSON-only mutations and bounded request bodies."""

    def __init__(self, app, configured_hosts):
        self._app = app
        self._hosts = configured_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        failure = _check_headers(scope, self._hosts)
        if failure is not None:
            await self._send(failure, scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        length = headers.get(b"content-length", b"").decode("latin-1").strip()
        if length:
            try:
                if int(length) > _MAX_BODY_BYTES:
                    failure = _json_response(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large",
                        "Request body is too large",
                    )
            except ValueError:
                failure = _json_response(HTTPStatus.BAD_REQUEST, "invalid_request", "Invalid Content-Length")
            if failure is not None:
                await self._send(failure, scope, receive, send)
                return
        body = b""
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            if len(body) > _MAX_BODY_BYTES:
                failure = _json_response(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large",
                    "Request body is too large",
                )
                await self._send(failure, scope, receive, send)
                return
            more = message.get("more_body", False)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self._app(scope, replay, send)

    @staticmethod
    async def _send(response, scope, receive, send):
        await response(scope, receive, send)


class _CompressionMiddleware:
    """Gzip text/JSON responses while leaving media files untouched."""

    def __init__(self, app):
        self._app = app
        self._gzip = GZipMiddleware(app, minimum_size=_GZIP_MIN_BYTES)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if path.startswith(_UNCOMPRESSED_PATHS) or path.lower().endswith(_UNCOMPRESSED_SUFFIXES):
            await self._app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)


class _HeadersMiddleware:
    """Adds baseline browser security headers to every response."""

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                raw = list(message.get("headers", []))
                present = {key.lower() for key, _ in raw}
                for key, value in _SECURITY_HEADERS:
                    if key not in present:
                        raw.append((key, value))
                message = {**message, "headers": raw}
            await send(message)

        await self._app(scope, receive, send_with_headers)


def _configured_hosts(hosts):
    result = set()
    for host in hosts or ():
        name = str(host).lower()
        if name in ("0.0.0.0", "::", ""):
            continue
        result.add(name)
    return result


def _asset_file(relative):
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        raise KeyError("File not found")
    path = (_WEB_ROOT / "assets" / relative).resolve()
    if _ASSETS_ROOT not in path.parents or not path.is_file() or path.is_symlink():
        raise KeyError("File not found")
    return path


def _static_response(path, cache="no-cache"):
    media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path, media_type=media_type,
        headers={"Cache-Control": cache},
    )


def _json_object(payload):
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    return payload


def _m3u_response(content, filename, fallback="playlist.m3u"):
    ascii_name = "".join(
        char if char.isascii() and (char.isalnum() or char in "-._") else "-"
        for char in filename
    ) or fallback
    return Response(
        content=content.encode("utf-8"), media_type="audio/x-mpegurl",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": (
                f'attachment; filename="{ascii_name}"; '
                f"filename*=UTF-8''{quote(filename)}"
            ),
        },
    )


class _VideoResponse(FileResponse):
    def __init__(self, path, release):
        super().__init__(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})
        self._release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self._release)


def create_app(recorder, hosts=()):
    app = FastAPI(
        title="Tivu", version=release_version(), docs_url=None, redoc_url=None, openapi_url=None,
    )
    configured_hosts = _configured_hosts(hosts)
    app.add_middleware(SecurityMiddleware, configured_hosts=configured_hosts)
    app.add_middleware(_HeadersMiddleware)
    app.add_middleware(_CompressionMiddleware)

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_request, _error):
        return JSONResponse(
            _error_payload("invalid_request", "Invalid request"),
            status_code=HTTPStatus.BAD_REQUEST,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request, error):
        code = "not_found" if error.status_code == 404 else "http_error"
        message = "Not found" if error.status_code == 404 else str(error.detail)
        return JSONResponse(
            _error_payload(code, message), status_code=error.status_code,
        )

    def _failure(status, code, message):
        return JSONResponse(_error_payload(code, message), status_code=status)

    @app.exception_handler(KeyError)
    async def _missing(_request, error):
        message = error.args[0] if error.args and isinstance(error.args[0], str) else "Not found"
        return _failure(HTTPStatus.NOT_FOUND, "not_found", message)

    @app.exception_handler(FileNotFoundError)
    async def _no_file(_request, _error):
        return _failure(HTTPStatus.NOT_FOUND, "not_found", "File not found")

    @app.exception_handler(PermissionError)
    async def _forbidden(_request, _error):
        return _failure(HTTPStatus.FORBIDDEN, "forbidden", "Not allowed")

    @app.exception_handler(ValueError)
    async def _invalid(_request, error):
        message = str(error) or "Invalid request"
        return _failure(HTTPStatus.BAD_REQUEST, "invalid_request", message)

    @app.exception_handler(Conflict)
    async def _conflict(_request, error):
        return _failure(HTTPStatus.CONFLICT, "conflict", str(error) or "Conflict")

    @app.exception_handler(AiUnavailable)
    async def _ai_unavailable(_request, error):
        return _failure(HTTPStatus.SERVICE_UNAVAILABLE, "ai_unavailable", str(error) or "AI provider unavailable")

    @app.exception_handler(RuntimeError)
    async def _runtime(_request, error):
        _LOG.exception("Request runtime error: %s", error)
        return _failure(
            HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "Internal server error",
        )

    @app.exception_handler(Exception)
    async def _unexpected(_request, error):
        _LOG.exception("Unhandled request error")
        return _failure(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "Internal server error")

    # ---- static frontend ---------------------------------------------------

    @app.get("/", include_in_schema=False)
    def index():
        return _static_response(_WEB_ROOT / "index.html")

    for _name in ("style.css", "api.js", "service.js", "app.js"):
        def _make(name):
            def _file():
                return _static_response(_WEB_ROOT / name)
            return _file
        app.add_api_route(
            f"/{_name}", _make(_name), methods=["GET"], include_in_schema=False,
        )

    @app.get("/assets/{asset_path:path}", include_in_schema=False)
    def asset(asset_path: str):
        return _static_response(_asset_file(asset_path), cache="public, max-age=3600")

    # ---- library / media ---------------------------------------------------

    @app.get("/api/library")
    def library():
        return recorder.library_home()

    @app.get("/api/media")
    def media_list(
        collection: str | None = None, genre: str | None = None, q: str | None = None,
        page: int = 1, page_size: int = 24,
    ):
        return recorder.list_media(
            collection=collection, genre=genre, q=q, page=page, page_size=page_size,
        )

    @app.get("/api/media/{media_id}")
    def media_item(media_id: str):
        return recorder.get_media(media_id)

    @app.api_route("/api/media/{media_id}/video", methods=["GET", "HEAD"])
    def media_video(media_id: str):
        path = recorder.begin_playback(media_id)
        return _VideoResponse(path, lambda: recorder.end_playback(media_id))

    @app.put("/api/media/{media_id}/progress")
    def media_progress(media_id: str, payload: dict):
        _json_object(payload)
        if "position" not in payload:
            raise ValueError("position is required")
        return recorder.update_progress(media_id, payload["position"])

    @app.post("/api/media/{media_id}/poster")
    def media_poster(media_id: str, payload: dict):
        _json_object(payload)
        return recorder.regenerate_poster(media_id)

    @app.put("/api/media/{media_id}/favorite")
    def media_favorite(media_id: str, payload: dict):
        _json_object(payload)
        active = payload.get("active")
        if type(active) is not bool:
            raise ValueError("active must be true or false")
        state = Toggle.ON if active else Toggle.OFF
        return recorder.set_favorite(media_id, state)

    @app.delete("/api/media/{media_id}")
    def media_delete(media_id: str):
        return recorder.delete_media(media_id)

    @app.get("/api/series")
    def series_list():
        return recorder.series_list()

    @app.get("/api/series/{key:path}")
    def series(key: str):
        return recorder.series(key)

    @app.get("/api/artwork/{identifier}")
    def artwork(identifier: str):
        path = recorder.artwork_path(identifier)
        media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
        cache = _POSTER_CACHE if path.parent.name == "posters" else _LOGO_CACHE
        return FileResponse(
            path, media_type=media_type,
            headers={"Cache-Control": cache},
        )

    # ---- channels ----------------------------------------------------------

    @app.get("/api/channels")
    def channels():
        return recorder.channels()

    @app.put("/api/channels/{channel_id}/state")
    def channel_state(channel_id: str, payload: dict):
        _json_object(payload)
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false")
        state = ChannelState.ENABLED if enabled else ChannelState.DISABLED
        return recorder.set_channel_state(channel_id, state)

    @app.get("/api/media/{media_id}/playlist")
    def media_playlist(media_id: str, request: Request):
        base_url = str(request.base_url).rstrip("/")
        content, filename = recorder.media_playlist(media_id, base_url)
        return _m3u_response(content, filename, "recording.m3u")

    @app.get("/api/channels/{channel_id}/playlist")
    def channel_playlist(channel_id: str, request: Request):
        base_url = str(request.base_url).rstrip("/")
        content, filename = recorder.channel_playlist(channel_id, base_url)
        return _m3u_response(content, filename, "channel.m3u")

    # ---- guide / recordings ------------------------------------------------

    @app.get("/api/guide")
    def guide(
        date: str | None = None, country: str | None = None, channel: str | None = None,
        genre: str | None = None, q: str | None = None, scheduled_only: str = "false",
        page: int = 1, page_size: int = 30,
    ):
        return recorder.guide(
            date=date, country=country, channel=channel, genre=genre, q=q,
            scheduled_only=scheduled_only, page=page, page_size=page_size,
        )

    @app.post("/api/guide/discover")
    def guide_discover(payload: dict):
        _json_object(payload)
        query = payload.get("query")
        if not isinstance(query, str):
            raise ValueError("query is required")
        return recorder.discover(query)

    @app.post("/api/recordings")
    def recording_create(payload: dict):
        _json_object(payload)
        programme_id = payload.get("programme_id")
        mode = payload.get("mode", "once")
        if not isinstance(programme_id, str) or not isinstance(mode, str):
            raise ValueError("programme_id and mode are required")
        return recorder.schedule(programme_id, mode)

    @app.delete("/api/recordings/{recording_id}")
    def recording_delete(recording_id: str):
        return recorder.delete_recording(recording_id)

    # ---- activity ----------------------------------------------------------

    @app.get("/api/activity")
    def activity():
        return recorder.activity()

    @app.post("/api/activity/{job_id}/stop")
    def activity_stop(job_id: str):
        return recorder.stop_job(job_id)

    @app.post("/api/activity/{job_id}/finish")
    def activity_finish(job_id: str):
        return recorder.finish_recording(job_id)

    @app.put("/api/recording/paused")
    def recording_paused(payload: dict):
        _json_object(payload)
        paused = payload.get("paused")
        if type(paused) is not bool:
            raise ValueError("paused must be true or false")
        return recorder.set_recording_paused(paused)

    # ---- settings / status -------------------------------------------------

    @app.get("/api/settings")
    def settings_get():
        return recorder.get_settings()

    @app.put("/api/settings")
    def settings_put(payload: dict):
        return recorder.save_settings(_json_object(payload))

    @app.get("/api/status")
    def status():
        return recorder.status()

    return app


def make_server(server_config, recorder):
    app = create_app(recorder, server_config.get("hosts", ()))
    return bind_app(app, server_config["hosts"], server_config["port"])
