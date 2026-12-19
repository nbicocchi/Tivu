"""FastAPI transport for Recorder."""

import logging
from http import HTTPStatus
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, WithJsonSchema
from starlette.exceptions import HTTPException

from .domain import (
    DEFAULT_SERVER_HOST,
    FILES_ENDPOINT,
    LOCALHOST,
    LOOPBACK_HOSTS,
    ChannelState,
    PlaylistKind,
    RecordingGroup,
    RecordingMode,
    StopAction,
)
from .http_driver import bind_app
from .release import release_version

_LOG = logging.getLogger(__name__)
_WEB_ROOT = Path(__file__).resolve().parent / "web"
_JSON_TYPE = "application/json"
_PLAYLIST_TYPE = "audio/x-mpegurl"
_PLAYLIST_EXTENSION = ".m3u"
_PLAYLIST_ATTACHMENT = "attachment"
_INLINE = "inline"
_TS_SUFFIX = ".ts"
_TS_MEDIA_TYPE = "video/mp2t"
_CACHE_CONTROL = "Cache-Control"
_NO_STORE = "no-store"
_NO_CACHE = "no-cache"
_MAX_REQUEST_BYTES = 65_536
_ASSETS = ("app.js", "api.js", "service.js", "theme.js", "view.js", "style.css", "icon.svg")
_DOCS_PATH = "/docs"
_SWAGGER_JS = "swagger-ui-bundle.js"
_SWAGGER_CSS = "swagger-ui.css"


class _Ok(BaseModel):
    ok: bool


class _Error(BaseModel):
    error: str


class _RecordingId(BaseModel):
    id: int


def _object_schema(required=(), **properties):
    return WithJsonSchema({
        "type": "object", "properties": properties, "required": list(required),
    })


def _choice(values):
    return {"type": "string", "enum": [value.value for value in values]}


# Document fields without coercing payloads before Recorder validates them.
_Text = {"type": "string"}
_Epoch = {"type": "number", "description": "Unix timestamp in seconds"}
_Empty = Annotated[dict, _object_schema()]
_Query = Annotated[dict, _object_schema(("query",), query=_Text)]
_Video = Annotated[dict, _object_schema(("name",), name=_Text)]
_Playlist = Annotated[dict, _object_schema(
    ("kind", "name"), kind=_choice(PlaylistKind), name=_Text,
)]
_ChannelChange = Annotated[dict, _object_schema(
    ("channel", "state"), channel=_Text, state=_choice(ChannelState),
)]
_Group = Annotated[dict, _object_schema(("group",), group=_choice(RecordingGroup))]
_Stop = Annotated[dict, _object_schema(
    ("action",),
    id={"type": "integer", "minimum": 1}, source=_Text,
    action=_choice(StopAction),
)]
_Schedule = Annotated[dict, _object_schema(
    ("name", "url", "start", "end"), name=_Text, url={"type": "string", "format": "uri"},
    start=_Epoch, end=_Epoch, channel=_Text, mode=_choice(RecordingMode),
)]


def _error(status, detail, headers=None):
    return JSONResponse({"error": detail}, status_code=status, headers=headers)


def _playlist_response(name, playlist):
    filename = f"{name}{_PLAYLIST_EXTENSION}"
    encoded = quote(filename, safe="")
    disposition = (
        f"{_PLAYLIST_ATTACHMENT}; filename*=utf-8''{encoded}"
        if encoded != filename
        else f'{_PLAYLIST_ATTACHMENT}; filename="{filename}"'
    )
    return Response(
        playlist, media_type=_PLAYLIST_TYPE,
        headers={
            "Content-Disposition": disposition,
            _CACHE_CONTROL: _NO_STORE,
        },
    )


def _check_request(request, allowed, wildcard_versions):
    headers = request.headers
    host = headers.get("host", "")
    version = None
    try:
        authority = urlparse("//" + host)
        name = authority.hostname
        if name != LOCALHOST:
            address = ip_address(name)
            name, version = str(address), address.version
    except ValueError:
        name = None

    if name not in allowed and version not in wildcard_versions:
        return _error(HTTPStatus.FORBIDDEN, "Use a configured server address")

    if request.method != "POST":
        return None

    # Keep writes same-origin and bounded before FastAPI reads the body.
    origin = headers.get("origin")
    if origin:
        try:
            address = urlparse(origin)
        except ValueError:
            return _error(HTTPStatus.FORBIDDEN, "Cross-origin requests are not allowed")

        if address.scheme != "http" or address.netloc != host:
            return _error(HTTPStatus.FORBIDDEN, "Cross-origin requests are not allowed")

    media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != _JSON_TYPE:
        return _error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Use application/json")

    length = headers.get("content-length", "").lstrip("0")
    if (
        not length.isascii() or not length.isdecimal() or len(length) > len(str(_MAX_REQUEST_BYTES))
        or not 0 < int(length) <= _MAX_REQUEST_BYTES or "transfer-encoding" in headers
    ):
        return _error(HTTPStatus.BAD_REQUEST, "Invalid request size")

    return None


def _create_app(recorder, hosts):
    allowed = set(hosts)
    addresses = (ip_address(host) for host in hosts)
    wildcard_versions = {address.version for address in addresses if address.is_unspecified}
    # Wildcard listeners accept IP literals, never arbitrary hostnames.
    if wildcard_versions or allowed.intersection(LOOPBACK_HOSTS):
        allowed.add(LOCALHOST)

    app = FastAPI(
        title="Tivu API", version=release_version(), redirect_slashes=False,
        docs_url=None, redoc_url=None,
        responses={
            "4XX": {"model": _Error, "description": "Invalid request or access denied"},
            HTTPStatus.SERVICE_UNAVAILABLE: {"model": _Error, "description": "Operation unavailable"},
        },
    )

    @app.middleware("http")
    async def check_requests(request, call_next):
        response = _check_request(request, allowed, wildcard_versions)
        if response is None:
            response = await call_next(request)

        if response.headers.get("content-type", "").startswith(_JSON_TYPE):
            response.headers[_CACHE_CONTROL] = _NO_STORE
        response.headers["X-Content-Type-Options"] = "nosniff"

        status = response.status_code
        level = logging.WARNING if status >= HTTPStatus.BAD_REQUEST and status != HTTPStatus.NOT_FOUND else logging.DEBUG
        _LOG.log(level, '"%s %s HTTP/%s" %s', request.method, request.url.path, request.scope["http_version"], status)
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_request, failure):
        return _error(failure.status_code, failure.detail, failure.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_body(_request, _failure):
        return _error(HTTPStatus.BAD_REQUEST, "Expected a JSON object")

    async def command_error(_request, failure):
        status = HTTPStatus.BAD_REQUEST
        if isinstance(failure, PermissionError):
            status = HTTPStatus.FORBIDDEN
        elif isinstance(failure, RuntimeError):
            status = HTTPStatus.SERVICE_UNAVAILABLE

        return _error(status, str(failure))

    for failure in (ValueError, TypeError, OSError, RuntimeError):
        app.add_exception_handler(failure, command_error)

    _routes(app, recorder)
    _docs(app)
    return app


def _routes(app, recorder):
    @app.get("/health", tags=["System"])
    def health() -> _Ok:
        """Check liveness without reading storage."""
        return {"ok": True}

    @app.get("/api/state", tags=["System"])
    def state() -> dict:
        """Read the guide, schedules, activity, archive and configuration."""
        return recorder.state()

    @app.post("/api/refresh", tags=["Guide"])
    def refresh(_payload: _Empty) -> _Ok:
        """Refresh channels and guide data."""
        recorder.refresh_sources()
        return {"ok": True}

    @app.post("/api/reset", tags=["Guide"])
    def reset(_payload: _Empty) -> _Ok:
        """Clear guide data, schedules, series and AI preferences."""
        recorder.reset_guide()
        return {"ok": True}

    @app.post("/api/channels/state", tags=["Guide"])
    def channel_state(payload: _ChannelChange) -> _Ok:
        """Enable or disable a channel."""
        recorder.set_channel_state(payload)
        return {"ok": True}

    @app.post("/api/recordings", status_code=HTTPStatus.CREATED, tags=["Recordings"])
    def schedule(payload: _Schedule) -> _RecordingId:
        """Schedule one recording or a recurring series."""
        return {"id": recorder.schedule(payload)}

    @app.post("/api/recordings/clear", tags=["Recordings"])
    def clear(payload: _Group) -> _Ok:
        """Clear the selected group of schedules."""
        recorder.clear_recordings(payload)
        return {"ok": True}

    @app.post("/api/recordings/stop", tags=["Recordings"])
    def stop(payload: _Stop) -> _Ok:
        """Stop by ID or source filename. Keep verifies captures or publishes encoder inputs."""
        recorder.stop_recording(payload)
        return {"ok": True}

    @app.post("/api/recordings/{recording_id:int}/cancel", tags=["Recordings"])
    def cancel(recording_id: int, _payload: _Empty) -> _Ok:
        """Cancel a recording by ID."""
        recorder.cancel(recording_id)
        return {"ok": True}

    @app.post("/api/series/{series_id:int}/delete", tags=["Recordings"])
    def delete_series(series_id: int, _payload: _Empty) -> _Ok:
        """Delete a recurring recording rule."""
        recorder.delete_series(series_id)
        return {"ok": True}

    @app.post("/api/ai/query", tags=["AI"])
    def save_query(payload: _Query) -> _Ok:
        """Save AI recording preferences."""
        recorder.save_ai_query(payload)
        return {"ok": True}

    @app.post("/api/ai/run", tags=["AI"])
    def run_ai(_payload: _Empty) -> _Ok:
        """Find and schedule programmes using saved preferences."""
        recorder.run_ai()
        return {"ok": True}

    @app.post("/api/ai/reset", tags=["AI"])
    def reset_ai(_payload: _Empty) -> _Ok:
        """Reset AI preferences, scheduled recordings and exclusions."""
        recorder.reset_ai()
        return {"ok": True}

    @app.post("/api/ai/discover", tags=["AI"])
    def discover(payload: _Query) -> dict[str, list[dict]]:
        """Find programmes without saving preferences or scheduling recordings."""
        return {"programmes": recorder.discover_ai(payload)}

    @app.post("/api/playlist", tags=["Library"], response_class=Response)
    def playlist(payload: _Playlist, request: Request) -> Response:
        """Return a playlist for a live channel or recorded video."""
        content = recorder.playlist(payload, str(request.base_url))
        return _playlist_response(payload["name"], content)

    @app.get(f"{FILES_ENDPOINT}/{{name}}", tags=["Library"], response_class=FileResponse)
    def file(name: str) -> FileResponse:
        """Stream a recorded video with byte-range support."""
        path = recorder.video_path({"name": name})
        media_type = _TS_MEDIA_TYPE if path.suffix.lower() == _TS_SUFFIX else None
        return FileResponse(
            path, media_type=media_type, filename=name,
            content_disposition_type=_INLINE,
        )

    app.add_api_route(f"{FILES_ENDPOINT}/{{name}}", file, methods=["HEAD"], include_in_schema=False)

    @app.post(f"{FILES_ENDPOINT}/delete", tags=["Library"])
    def delete_file(payload: _Video) -> _Ok:
        """Delete a video from the archive."""
        recorder.delete_file(payload)
        return {"ok": True}

    async def asset(request: Request):
        name = request.url.path.lstrip("/") or "index.html"
        return FileResponse(_WEB_ROOT / name, headers={_CACHE_CONTROL: _NO_CACHE})

    for path in ("/", *(f"/{name}" for name in _ASSETS)):
        app.add_api_route(path, asset, methods=["GET"], include_in_schema=False)


def _docs(app):
    # Keep both the UI and schema validation local.
    @app.get(_DOCS_PATH, include_in_schema=False)
    async def docs():
        return get_swagger_ui_html(
            openapi_url=app.openapi_url, title=app.title,
            swagger_js_url=f"{_DOCS_PATH}/{_SWAGGER_JS}",
            swagger_css_url=f"{_DOCS_PATH}/{_SWAGGER_CSS}",
            swagger_favicon_url="/icon.svg", swagger_ui_parameters={"validatorUrl": None},
        )

    async def asset(request: Request):
        name = request.url.path.removeprefix(f"{_DOCS_PATH}/")
        return FileResponse(_WEB_ROOT / "swagger" / name)

    for name in (_SWAGGER_JS, _SWAGGER_CSS):
        app.add_api_route(f"{_DOCS_PATH}/{name}", asset, methods=["GET"], include_in_schema=False)


def make_server(settings, recorder):
    hosts = [
        DEFAULT_SERVER_HOST if host == LOCALHOST else str(ip_address(host))
        for host in settings["hosts"]
    ]
    return bind_app(_create_app(recorder, hosts), hosts, settings["port"])
