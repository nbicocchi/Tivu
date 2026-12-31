"""Bounded HTTP fetches with explicit private-network and redirect policy."""

import gzip
import io
import json
import socket
import urllib.error
import urllib.request
from http.client import HTTPException
from ipaddress import ip_address
from urllib.parse import urlsplit

from .domain import HTTP_SCHEMES, Toggle
from .release import release_version

MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 20
_ERROR_BYTES = 4096
_ERROR_CHARS = 300
_USER_AGENT = f"Tivu/{release_version()}"
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class FetchError(RuntimeError):
    """Upstream request failed or was rejected."""


def _origin(parts):
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, (parts.hostname or "").lower(), port


def _trusted_origins(trusted):
    origins = set()
    for url in trusted or ():
        if not url:
            continue
        try:
            parts = urlsplit(str(url))
            _ = parts.port
        except ValueError:
            continue
        if parts.scheme in HTTP_SCHEMES and parts.hostname:
            origins.add(_origin(parts))
    return origins


def _host_allowed(parts, trusted_origins, private_access):
    if _origin(parts) in trusted_origins:
        return True
    if _is_private(parts.hostname):
        return private_access is Toggle.ON
    return True


def _is_private(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return True
    for info in infos:
        address = ip_address(info[4][0])
        if (
            address.is_private or address.is_loopback
            or address.is_link_local or address.is_reserved
            or address.is_multicast or address.is_unspecified
        ):
            return True
    return False


class _PolicyRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, trusted_origins, private_access):
        super().__init__()
        self._trusted = trusted_origins
        self._private_access = private_access

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code not in _REDIRECT_CODES:
            return None
        # Credentials must never follow a redirect to a different origin.
        _validate_url(
            newurl, self._trusted, self._private_access,
            require_trusted=Toggle.ON if self._trusted else Toggle.OFF,
        )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _validate_url(
    url, trusted_origins, private_access, require_trusted=Toggle.OFF,
):
    if not isinstance(url, str) or any(c.isspace() for c in url):
        raise FetchError("Invalid URL")
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise FetchError("Invalid URL") from None
    if parts.scheme not in HTTP_SCHEMES or not parts.hostname:
        raise FetchError("Only HTTP and HTTPS URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise FetchError("URL credentials are not allowed")
    if require_trusted is Toggle.ON and _origin(parts) not in trusted_origins:
        raise FetchError("Redirect target is not allowed")
    if not _host_allowed(parts, trusted_origins, private_access):
        raise FetchError("Upstream address is not allowed")
    return parts


def _read_limited(response, max_bytes):
    length = response.headers.get("Content-Length")
    if length and length.isdecimal() and int(length) > max_bytes:
        raise FetchError("Upstream response is too large")
    data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise FetchError("Upstream response is too large")
    encoding = (response.headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(max_bytes + 1)
        except (OSError, EOFError):
            raise FetchError("Invalid compressed response") from None
        if len(data) > max_bytes:
            raise FetchError("Upstream response is too large")
    return data


def fetch_url(
    url,
    *,
    max_bytes=MAX_TEXT_BYTES,
    timeout=DEFAULT_TIMEOUT,
    trusted_urls=(),
    private_access=Toggle.OFF,
    headers=None,
    data=None,
    method=None,
):
    """Fetch a bounded response, validating redirects against SSRF policy."""
    trusted = _trusted_origins(trusted_urls)
    _validate_url(url, trusted, private_access)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PolicyRedirect(trusted, private_access),
    )
    request = urllib.request.Request(
        url, data=data, headers={"User-Agent": _USER_AGENT, **(headers or {})},
        method=method,
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            final = response.geturl()
            _validate_url(final, trusted, private_access)
            return response, _read_limited(response, max_bytes)
    except FetchError:
        raise
    except urllib.error.HTTPError as error:
        # Provider errors often explain rejected settings, e.g. an unknown model.
        try:
            detail = _error_detail(error)
        finally:
            error.close()
        suffix = f": {detail}" if detail else ""
        raise FetchError(f"Upstream request failed (HTTP {error.code}){suffix}") from None
    except (OSError, urllib.error.URLError, ValueError, HTTPException):
        raise FetchError("Upstream request failed or timed out") from None


def _error_detail(error):
    try:
        data = error.read(_ERROR_BYTES)
    except (OSError, HTTPException):
        return ""
    text = data.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except ValueError:
        if text.startswith("<"):
            return ""
        detail = text
    else:
        detail = ""
        if isinstance(payload, dict):
            value = payload.get("error")
            if isinstance(value, dict):
                detail = value.get("message", "")
            elif isinstance(value, str):
                detail = value
            if not detail:
                for key in ("message", "detail"):
                    if isinstance(payload.get(key), str):
                        detail = payload[key]
                        break
    detail = " ".join(str(detail or "").split())
    return detail[:_ERROR_CHARS]


def fetch_text(url, **kwargs):
    response, data = fetch_url(url, **kwargs)
    charset = response.headers.get_content_charset() or "utf-8"
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def fetch_json(url, **kwargs):
    text = fetch_text(url, **kwargs)
    try:
        return json.loads(text)
    except ValueError:
        raise FetchError("Upstream returned invalid JSON") from None


def fetch_image(url, *, trusted_urls=(), private_access=Toggle.OFF, timeout=DEFAULT_TIMEOUT):
    """Return validated bytes and extension for a raster image."""
    response, data = fetch_url(
        url, max_bytes=MAX_IMAGE_BYTES, timeout=timeout,
        trusted_urls=trusted_urls, private_access=private_access,
        headers={"Accept": "image/webp,image/png,image/jpeg,*/*;q=0.1"},
    )
    declared = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    extension = _image_extension(data)
    if extension is None or (declared and not declared.startswith("image/")):
        raise FetchError("Upstream response is not a supported image")
    return data, extension


def _image_extension(data):
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None
