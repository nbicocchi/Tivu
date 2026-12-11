"""Loopback OAuth, verified identity tokens, and protected credential storage."""

import base64
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

_ISSUER = "https://auth.openai.com"
_AUTHORIZE_URL = _ISSUER + "/api/accounts/authorize"
_TOKEN_URL = _ISSUER + "/api/accounts/oauth/token"
_DISCOVERY_URL = _ISSUER + "/.well-known/openid-configuration"
_JWKS_URL = _ISSUER + "/.well-known/jwks.json"
_RESOURCE = "https://api.openai.com/v1"
_DYNAMIC_CLIENT = "dynamic_agent_client"
_PLAN_SCOPE = "chatgpt.tokens.use.direct"
_SCOPES = "openid profile email offline_access resource.invoke " + _PLAN_SCOPE
_CALLBACK_PATH = "/auth/callback"
_LOOPBACK = "127.0.0.1"
_LOGIN_TIMEOUT = 180
_NETWORK_TIMEOUT = 30
_CALLBACK_POLL = 0.5
_CLIENT_TIMEOUT = 2
_RANDOM_BYTES = 32
_PRIVATE_MODE = 0o600
_DIRECTORY_MODE = 0o700
_FORM_TYPE = "application/x-www-form-urlencoded"
_JWT_ALGORITHM = "RS256"
_EXPIRED_CODES = {
    "invalid_grant", "invalid_refresh_token", "token_expired",
    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused",
}


class SessionExpired(RuntimeError):
    pass


class CredentialStore:
    def __init__(self, path=None):
        home = Path.home() / ".config"
        directory = Path(os.environ.get("XDG_CONFIG_HOME") or home).expanduser()

        if not directory.is_absolute():
            directory = home

        self._path = Path(path) if path is not None else directory / "tivu/chatgpt.json"

    def snapshot(self):
        # Atomic replacements allow status reads without waiting for browser login.
        return self._load()

    @contextmanager
    def locked(self):
        self._path.parent.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        descriptor = os.open(str(self._path) + ".lock", flags, _PRIVATE_MODE)

        with os.fdopen(descriptor, "a+") as lock:
            info = os.fstat(lock.fileno())

            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise RuntimeError("ChatGPT lock must be an owner-controlled regular file")

            os.fchmod(lock.fileno(), _PRIVATE_MODE)
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield self._load()

    def _load(self):
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {"host_id": "urn:uuid:" + str(uuid.uuid4()), "accounts": {}, "active": None}

        with os.fdopen(descriptor) as stream:
            info = os.fstat(stream.fileno())

            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise RuntimeError("ChatGPT credentials must be an owner-controlled regular file")

            if stat.S_IMODE(info.st_mode) != _PRIVATE_MODE:
                raise RuntimeError("Protect ChatGPT credentials with chmod 600 before continuing")

            try:
                data = json.load(stream)
            except ValueError:
                raise RuntimeError("ChatGPT credential file is invalid") from None

        if (
            not isinstance(data, dict) or not isinstance(data.get("accounts"), dict)
            or not isinstance(data.get("host_id"), str)
        ):
            raise RuntimeError("ChatGPT credential file is invalid")

        return data

    def save(self, data):
        # Replace the complete rotating token set atomically, never in the repository.
        descriptor, temporary = tempfile.mkstemp(dir=self._path.parent, prefix=".chatgpt-")

        try:
            with os.fdopen(descriptor, "w") as stream:
                os.fchmod(stream.fileno(), _PRIVATE_MODE)
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())

            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _callback(query, state, client_id):
    values = parse_qs(query)
    returned_state = values.get("state", [])

    if len(returned_state) != 1 or not returned_state[0].isascii():
        raise ValueError("Invalid OAuth state")

    if not hmac.compare_digest(returned_state[0], state):
        raise ValueError("Invalid OAuth state")

    if "error" in values:
        raise RuntimeError("ChatGPT sign-in was declined; no account was changed")

    codes = values.get("code", [])
    clients = values.get("client_id", [client_id] if client_id else [])

    if len(codes) != 1 or len(clients) != 1 or not clients[0] or clients[0] == _DYNAMIC_CLIENT:
        raise RuntimeError("ChatGPT registration did not return a code and issued client ID")

    if client_id is not None and clients[0] != client_id:
        raise RuntimeError("ChatGPT callback changed the selected client ID")

    return {"code": codes[0], "client_id": clients[0]}


def _handler(result, state, client_id):
    class CallbackHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(_CLIENT_TIMEOUT)

        def log_message(self, format, *args):
            # Callback URLs contain authorization codes; never log requests.
            pass

        def do_GET(self):
            address = urlparse(self.path)

            if address.path != _CALLBACK_PATH:
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            try:
                result["value"] = _callback(address.query, state, client_id)
            except ValueError:
                self.send_error(HTTPStatus.BAD_REQUEST, "Invalid OAuth state")
                return
            except RuntimeError as error:
                result["error"] = error

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Return to Tivu to complete sign-in. You may close this tab.")

    return CallbackHandler


class OAuthDriver:
    def authorize(self, account, host_id):
        state = secrets.token_urlsafe(_RANDOM_BYTES)
        nonce = secrets.token_urlsafe(_RANDOM_BYTES)
        verifier = secrets.token_urlsafe(_RANDOM_BYTES)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest(),
        ).rstrip(b"=").decode("ascii")
        client_id = account.get("client_id")
        result = {}

        with HTTPServer((_LOOPBACK, 0), _handler(result, state, client_id)) as server:
            redirect = f"http://{_LOOPBACK}:{server.server_port}{_CALLBACK_PATH}"
            parameters = {
                "client_id": client_id or _DYNAMIC_CLIENT, "ext_agent_host_id": host_id,
                "response_type": "code", "redirect_uri": redirect, "scope": _SCOPES,
                "resource": _RESOURCE, "state": state, "nonce": nonce,
                "code_challenge_method": "S256", "code_challenge": challenge,
            }

            if client_id is None:
                parameters["agent_name_hint"] = "Tivu"
            elif _PLAN_SCOPE not in account.get("scopes", []):
                parameters["prompt"] = "consent"

            # Omit optional token hints so the fallback URL contains no saved credentials.
            url = _AUTHORIZE_URL + "?" + urlencode(parameters)
            print(f"Continue with ChatGPT:\n{url}", flush=True)
            webbrowser.open(url)
            server.timeout = _CALLBACK_POLL
            deadline = time.monotonic() + _LOGIN_TIMEOUT

            while not result and time.monotonic() < deadline:
                server.handle_request()

        if not result:
            raise RuntimeError("ChatGPT sign-in timed out; run --chatgpt-login again")

        if "error" in result:
            raise result["error"]

        return {
            **result["value"], "code_verifier": verifier,
            "redirect_uri": redirect, "nonce": nonce,
        }

    def exchange(self, pending):
        return self._token({
            "grant_type": "authorization_code", "client_id": pending["client_id"],
            "code": pending["code"], "code_verifier": pending["code_verifier"],
            "redirect_uri": pending["redirect_uri"], "resource": _RESOURCE,
        })

    def refresh(self, account):
        return self._token({
            "grant_type": "refresh_token", "client_id": account["client_id"],
            "refresh_token": account["refresh_token"], "resource": _RESOURCE,
        })

    def _token(self, fields):
        request = urllib.request.Request(
            _TOKEN_URL, data=urlencode(fields).encode("ascii"),
            headers={"Content-Type": _FORM_TYPE}, method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=_NETWORK_TIMEOUT) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                try:
                    code = json.load(error).get("error")
                except (ValueError, AttributeError):
                    code = None

            if isinstance(code, str) and code in _EXPIRED_CODES:
                raise SessionExpired("ChatGPT session expired; run --chatgpt-login") from None

            raise RuntimeError(f"ChatGPT token exchange failed (HTTP {error.code})") from None
        except (OSError, urllib.error.URLError, ValueError):
            raise RuntimeError("ChatGPT token exchange failed; credentials were preserved") from None

        if not isinstance(data, dict):
            raise RuntimeError("ChatGPT returned an invalid token response")

        return data

    def verify(self, token, client_id, nonce=None):
        try:
            import jwt
        except ImportError:
            raise RuntimeError("Install Tivu with pipx to verify ChatGPT sign-in") from None

        try:
            key = jwt.PyJWKClient(_JWKS_URL, timeout=_NETWORK_TIMEOUT).get_signing_key_from_jwt(token)
            required = ["exp", "iat", "iss", "aud", "sub"]

            if nonce is not None:
                required.append("nonce")

            claims = jwt.decode(
                token, key.key, algorithms=[_JWT_ALGORITHM], issuer=_ISSUER,
                audience=client_id, options={"require": required},
            )

            if nonce is not None and not hmac.compare_digest(claims["nonce"], nonce):
                raise ValueError("Nonce mismatch")

            if not isinstance(claims["sub"], str) or not claims["sub"]:
                raise ValueError("Missing subject")
        except (jwt.PyJWTError, ValueError, TypeError):
            raise RuntimeError("ChatGPT identity verification failed; account was not changed") from None

        return claims

    def revoke(self, account):
        try:
            with urllib.request.urlopen(_DISCOVERY_URL, timeout=_NETWORK_TIMEOUT) as response:
                metadata = json.load(response)

            endpoint = metadata["revocation_endpoint"]

            if metadata.get("issuer") != _ISSUER or not endpoint.startswith(_ISSUER + "/"):
                raise ValueError("Unexpected revocation endpoint")

            request = urllib.request.Request(
                endpoint, data=urlencode({
                    "token": account["refresh_token"], "token_type_hint": "refresh_token",
                    "client_id": account["client_id"],
                }).encode("ascii"),
                headers={"Content-Type": _FORM_TYPE}, method="POST",
            )

            with urllib.request.urlopen(request, timeout=_NETWORK_TIMEOUT) as response:
                if response.status != HTTPStatus.OK:
                    raise ValueError("Revocation not confirmed")
        except (OSError, urllib.error.URLError, ValueError, KeyError, TypeError):
            raise RuntimeError(
                "Signed out locally; remote revocation was not confirmed. "
                "Disconnect Tivu in ChatGPT settings.",
            ) from None
