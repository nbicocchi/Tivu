import base64
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from importlib.resources import files
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlencode, urlparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from tivu import cli, oauth
from tivu import runtime as recorder
from tivu.auth import PLAN_SCOPE
from tivu.chatgpt import ChatGPTSession
from tivu.configuration import load_config
from tivu.credentials import CredentialStore
from tivu.oauth import OAuthDriver, SessionExpired
from tivu.recorder import Recorder

_CLIENT = "oaiapp_test"
_SUBJECT = "user-test"
_ISSUER = "https://auth.openai.com"
_SCOPES = "openid offline_access resource.invoke chatgpt.tokens.use.direct"
_NOW = 1000
_KEY_BITS = 2048
_RSA_EXPONENT = 65537
_WAIT_SECONDS = 5


def _tokens():
    return {
        "access_token": "private-access", "refresh_token": "private-refresh",
        "id_token": "private-identity", "expires_in": 3600,
        "token_type": "Bearer", "scope": _SCOPES,
    }


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "auth/chatgpt.json"
        self._store = CredentialStore(self._path)
        self._driver = Mock()
        self._driver.authorize.return_value = {
            "code": "private-code", "client_id": _CLIENT, "nonce": "nonce",
        }
        self._driver.exchange.return_value = _tokens()
        self._driver.verify.return_value = {
            "sub": _SUBJECT, "iss": _ISSUER, "email": "user@example.com",
        }
        self._driver.refresh.return_value = _tokens()
        self._session = ChatGPTSession(self._store, self._driver)
        clock = patch("tivu.chatgpt.time.time", return_value=_NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def _read(self):
        return json.loads(self._path.read_text())

    def test_login_availability(self):
        self.assertFalse(self._session.available())
        self._session.login()
        self.assertTrue(self._session.available())
        self._session.logout()
        self.assertFalse(self._session.available())
        self._driver.refresh.assert_not_called()

    def test_renewable_availability(self):
        self._session.login()
        self._expire()
        self.assertTrue(self._session.available())
        self._driver.refresh.assert_not_called()

        with self._store.locked() as data:
            data["accounts"][_CLIENT].pop("refresh_token")
            self._store.save(data)

        self.assertFalse(self._session.available())

    def test_poll_does_not_lock(self):
        self._session.login()

        with patch.object(self._store, "locked", side_effect=AssertionError("Blocking read")):
            self.assertTrue(self._session.available())

    def test_bad_store_unavailable(self):
        self._session.login()
        self._path.write_text("{invalid")
        self.assertFalse(self._session.available())

    def test_missing_refresh_near_end(self):
        self._session.login()

        with self._store.locked() as data:
            account = data["accounts"][_CLIENT]
            account["expires_at"] = _NOW + 1
            account.pop("refresh_token")
            self._store.save(data)

        self.assertFalse(self._session.available())

    def test_login_and_permissions(self):
        self.assertEqual(self._session.login(), "user@example.com")
        data = self._read()
        account = data["accounts"][_CLIENT]
        self.assertEqual(data["active"], _CLIENT)
        self.assertTrue(data["host_id"].startswith("urn:uuid:"))
        self.assertEqual(account["subject"], _SUBJECT)
        self.assertEqual(account["expires_at"], _NOW + 3600)
        self.assertEqual(stat.S_IMODE(self._path.stat().st_mode), 0o600)
        self._driver.verify.assert_called_once_with("private-identity", _CLIENT, "nonce")
        self.assertEqual(self._session.token(), "private-access")
        self._driver.refresh.assert_not_called()
        self.assertNotIn("private-", self._session.status())

    def test_reuses_registration(self):
        self._session.login()
        host_id = self._read()["host_id"]
        self._session.login()
        account, host = self._driver.authorize.call_args.args
        self.assertEqual(account["client_id"], _CLIENT)
        self.assertEqual(host, host_id)

    def test_failed_exchange_keeps_id(self):
        self._driver.exchange.side_effect = SessionExpired("Expired code")

        with self.assertRaises(SessionExpired):
            self._session.login()

        self.assertIsNone(self._read()["active"])
        self.assertEqual(self._read()["pending"], _CLIENT)
        self._driver.exchange.side_effect = None
        self._session.login()
        self.assertEqual(self._driver.authorize.call_args.args[0]["client_id"], _CLIENT)

    def test_identity_change_rejected(self):
        self._session.login()
        previous = self._read()
        self._driver.verify.return_value = {"sub": "different", "iss": _ISSUER}

        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            self._session.login()

        self.assertEqual(self._read(), previous)

    def test_multiple_accounts(self):
        self._session.login()
        self._driver.authorize.return_value = {
            "code": "code", "client_id": "oaiapp_second", "nonce": "nonce",
        }
        self._driver.verify.return_value = {
            "sub": "second", "iss": _ISSUER, "email": "user@example.com",
        }
        self._session.login("new")
        self.assertEqual(self._driver.authorize.call_args.args[0], {})
        self.assertEqual(len(self._read()["accounts"]), 2)
        self.assertEqual(self._read()["active"], "oaiapp_second")
        self.assertIn(_CLIENT, self._session.status())
        self.assertIn("oaiapp_second", self._session.status())

    def test_missing_plan_permission(self):
        self._driver.exchange.return_value["scope"] = "openid email"

        with self.assertRaisesRegex(RuntimeError, "not granted"):
            self._session.login()

        with self.assertRaisesRegex(RuntimeError, "not authorized"):
            self._session.token()

        self.assertFalse(self._session.available())
        self.assertEqual(self._read()["accounts"][_CLIENT]["subject"], _SUBJECT)

    def test_invalid_token_type(self):
        self._driver.exchange.return_value["token_type"] = True

        with self.assertRaisesRegex(RuntimeError, "token expiry or type"):
            self._session.login()

        self.assertIsNone(self._read()["active"])

    def test_no_login(self):
        with self.assertRaisesRegex(RuntimeError, "--chatgpt-login"):
            self._session.token()

        self._driver.refresh.assert_not_called()

    def _expire(self):
        with self._store.locked() as data:
            data["accounts"][_CLIENT]["expires_at"] = _NOW
            self._store.save(data)

    def test_refresh_rotates_tokens(self):
        self._session.login()
        self._expire()
        self._driver.refresh.return_value = {
            **_tokens(), "access_token": "renewed-access", "refresh_token": "renewed-refresh",
        }
        self.assertEqual(self._session.token(), "renewed-access")
        account = self._read()["accounts"][_CLIENT]
        self.assertEqual(account["refresh_token"], "renewed-refresh")
        self.assertEqual(account["expires_at"], _NOW + 3600)

    def test_refresh_serialized(self):
        self._session.login()
        self._expire()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self._session.token) for _ in range(2)]
            self.assertEqual([future.result(_WAIT_SECONDS) for future in futures], [
                "private-access", "private-access",
            ])

        self._driver.refresh.assert_called_once()

    def test_expired_session(self):
        self._session.login()
        self._expire()
        self._driver.refresh.side_effect = SessionExpired("Run --chatgpt-login")

        with self.assertRaises(SessionExpired):
            self._session.token()

        account = self._read()["accounts"][_CLIENT]
        self.assertNotIn("access_token", account)
        self.assertNotIn("refresh_token", account)
        self.assertEqual(account["subject"], _SUBJECT)
        self.assertFalse(self._session.available())

    def test_network_failure_retains(self):
        self._session.login()
        self._expire()
        previous = self._read()
        self._driver.refresh.side_effect = RuntimeError("Network unavailable")

        with self.assertRaises(RuntimeError):
            self._session.token()

        self.assertEqual(self._read(), previous)
        self.assertTrue(self._session.available())

    def test_logout(self):
        self._session.login()
        host_id = self._read()["host_id"]
        self._session.logout()
        self._driver.revoke.assert_called_once()
        account = self._read()["accounts"][_CLIENT]
        self.assertNotIn("access_token", account)
        self.assertNotIn("refresh_token", account)
        self.assertNotIn("id_token", account)
        self.assertEqual(self._read()["host_id"], host_id)
        self._session.login()
        self.assertEqual(self._driver.authorize.call_args.args[0]["client_id"], _CLIENT)

    def test_logout_failed_revocation(self):
        self._session.login()
        self._driver.revoke.side_effect = RuntimeError("Revocation not confirmed")

        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            self._session.logout()

        self.assertNotIn("access_token", self._read()["accounts"][_CLIENT])

    def test_insecure_file_rejected(self):
        self._session.login()
        self._path.chmod(0o644)

        with self.assertRaisesRegex(RuntimeError, "chmod 600"):
            self._session.token()

    def test_symlink_rejected(self):
        target = self._path.parent / "target.json"
        target.parent.mkdir()
        target.write_text("{}")
        self._path.symlink_to(target)

        with self.assertRaises(OSError):
            self._session.token()


class CredentialPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._root = Path(temp.name)
        self._config = self._root / ".tivu/config.toml"
        self._config.parent.mkdir()
        self._config.write_text((files("tivu") / "config.toml").read_text())
        self._xdg = self._root / "xdg"

    def test_lock_beside_config(self):
        with (
            patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self._xdg)}),
            patch.object(sys, "argv", [
                "tivu", "--chatgpt-status", "--config", str(self._config),
            ]),
            patch.object(recorder.logging, "basicConfig"),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            cli.main()

        self.assertIn("No saved ChatGPT accounts", output.getvalue())
        self.assertTrue((self._config.parent / "chatgpt.json.lock").exists())
        self.assertFalse((self._xdg / "tivu/chatgpt.json.lock").exists())

    def test_recorder_credentials(self):
        config = load_config(self._config)

        for key in ("database", "recordings_directory", "cache_directory"):
            config["storage"][key] = str(self._root / key)

        credentials = self._config.parent / "chatgpt.json"
        credentials.write_text(json.dumps({
            "host_id": "urn:uuid:test", "active": "test-client",
            "accounts": {"test-client": {
                "access_token": "access", "expires_at": time.time() + 3600,
                "scopes": [PLAN_SCOPE],
            }},
        }))
        credentials.chmod(0o600)

        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self._xdg)}):
            service = Recorder(config)
            self.assertTrue(service.state()["ai_enabled"])


class OAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._key = rsa.generate_private_key(public_exponent=_RSA_EXPONENT, key_size=_KEY_BITS)

    def setUp(self):
        self._driver = OAuthDriver()

    def test_loopback_and_pkce(self):
        urls = []
        requests = []

        def browser(url):
            values = parse_qs(urlparse(url).query)
            urls.append(values)
            callback = values["redirect_uri"][0] + "?" + urlencode({
                "state": values["state"][0], "code": "private-code", "client_id": _CLIENT,
            })
            requests.append(pool.submit(urllib.request.urlopen, callback))
            return True

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(oauth.webbrowser, "open", side_effect=browser),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            pending = self._driver.authorize({}, "urn:uuid:test")
            with requests[0].result(_WAIT_SECONDS) as response:
                self.assertEqual(response.status, HTTPStatus.OK)

        parameters = urls[0]
        self.assertEqual(parameters["client_id"], ["dynamic_agent_client"])
        self.assertEqual(parameters["agent_name_hint"], ["Tivu"])
        self.assertEqual(parameters["ext_agent_host_id"], ["urn:uuid:test"])
        self.assertIn("chatgpt.tokens.use.direct", parameters["scope"][0].split())
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(pending["code_verifier"].encode()).digest(),
        ).rstrip(b"=").decode()
        self.assertEqual(parameters["code_challenge"], [challenge])
        self.assertEqual(parameters["nonce"], [pending["nonce"]])
        self.assertTrue(pending["redirect_uri"].startswith("http://127.0.0.1:"))
        self.assertEqual(pending["client_id"], _CLIENT)

    def test_callback_validation(self):
        valid = {"state": "expected", "code": "private", "client_id": _CLIENT}
        self.assertEqual(oauth._callback(urlencode(valid), "expected", None)["client_id"], _CLIENT)
        invalid = [
            ({**valid, "state": "wrong"}, ValueError),
            ({**valid, "client_id": "other"}, RuntimeError),
            ({"state": "expected"}, RuntimeError),
            ({**valid, "error": "access_denied"}, RuntimeError),
        ]

        for values, failure in invalid:
            with self.subTest(values=values), self.assertRaises(failure):
                oauth._callback(urlencode(values), "expected", _CLIENT)

        with self.assertRaises(RuntimeError):
            oauth._callback(urlencode({"state": "expected", "code": "private"}), "expected", None)

        self.assertEqual(
            oauth._callback(urlencode({"state": "expected", "code": "private"}), "expected", _CLIENT),
            {"code": "private", "client_id": _CLIENT},
        )

    def test_authorize_timeout(self):
        with (
            patch.object(oauth.webbrowser, "open"),
            patch.object(oauth.time, "monotonic", side_effect=[0, 181]),
            patch("sys.stdout", new_callable=io.StringIO),
            self.assertRaisesRegex(RuntimeError, "timed out"),
        ):
            self._driver.authorize({}, "urn:uuid:test")

    def _identity(self, **overrides):
        now = int(time.time())
        claims = {
            "sub": _SUBJECT, "iss": _ISSUER, "aud": _CLIENT,
            "iat": now, "exp": now + 3600, "nonce": "nonce",
        }
        claims.update(overrides)
        return jwt.encode(claims, self._key, algorithm="RS256")

    def test_verified_identity(self):
        with patch.object(jwt, "PyJWKClient") as keys:
            keys.return_value.get_signing_key_from_jwt.return_value.key = self._key.public_key()
            claims = self._driver.verify(self._identity(), _CLIENT, "nonce")

        self.assertEqual(claims["sub"], _SUBJECT)

    def test_invalid_identity(self):
        invalid = [
            {"nonce": "other"}, {"aud": "other"}, {"iss": "https://example.com"},
            {"exp": 1}, {"sub": ""}, {"nonce": None},
        ]

        with patch.object(jwt, "PyJWKClient") as keys:
            keys.return_value.get_signing_key_from_jwt.return_value.key = self._key.public_key()

            for claims in invalid:
                with (
                    self.subTest(claims=claims),
                    self.assertRaisesRegex(RuntimeError, "verification failed"),
                ):
                    self._driver.verify(self._identity(**claims), _CLIENT, "nonce")

    def test_code_exchange_form(self):
        pending = {
            "code": "private-code", "client_id": _CLIENT, "code_verifier": "private-verifier",
            "redirect_uri": "http://127.0.0.1:54321/auth/callback",
        }

        with patch.object(oauth.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value = io.BytesIO(json.dumps(_tokens()).encode())
            self._driver.exchange(pending)

        form = parse_qs(request.call_args.args[0].data.decode())
        self.assertEqual(form["client_id"], [_CLIENT])
        self.assertEqual(form["redirect_uri"], [pending["redirect_uri"]])
        self.assertEqual(form["resource"], ["https://api.openai.com/v1"])
        self.assertEqual(form["code_verifier"], ["private-verifier"])

    def test_terminal_refresh_error(self):
        failure = urllib.error.HTTPError(
            "https://auth.openai.com", HTTPStatus.BAD_REQUEST, "private-error", {},
            io.BytesIO(b'{"error":"invalid_grant"}'),
        )

        with (
            patch.object(oauth.urllib.request, "urlopen", side_effect=failure),
            self.assertRaises(SessionExpired) as error,
        ):
            self._driver.refresh({"client_id": _CLIENT, "refresh_token": "private-refresh"})

        self.assertNotIn("private-", str(error.exception))


class AuthCliTests(unittest.TestCase):
    def test_account_commands(self):
        commands = (
            ("--chatgpt-login", "login"),
            ("--chatgpt-logout", "logout"),
            ("--chatgpt-status", "status"),
        )

        for command, method in commands:
            with self.subTest(command=command):
                with (
                    patch.object(sys, "argv", ["tivu", command, "--config", "/unused.toml"]),
                    patch.object(recorder.logging, "basicConfig"),
                    patch.object(recorder, "ChatGPTSession") as session,
                    patch.object(recorder, "load_config", return_value={}),
                    patch.object(recorder, "_serve") as serve,
                    patch.object(recorder.shutil, "which") as executable,
                    patch("sys.stdout", new_callable=io.StringIO) as output,
                ):
                    session.return_value.login.return_value = "user@example.com"
                    session.return_value.status.return_value = "Signed out."
                    cli.main()

                self.assertEqual(session.return_value.mock_calls, [getattr(call, method)()])
                serve.assert_not_called()
                executable.assert_not_called()
                self.assertTrue(output.getvalue())
