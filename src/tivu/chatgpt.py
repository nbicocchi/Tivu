"""ChatGPT account selection, consent, and renewable sessions."""

import math
import time

from .auth import PLAN_SCOPE
from .credentials import CredentialStore
from .oauth import OAuthDriver, SessionExpired

_REFRESH_MARGIN = 60
_TOKEN_FIELDS = ("access_token", "refresh_token", "id_token", "expires_at", "scopes")


def _tokens(response, previous):
    for field in ("access_token", "refresh_token"):
        if not isinstance(response.get(field), str) or not response[field]:
            raise RuntimeError("ChatGPT returned an incomplete token set")

    lifetime = response.get("expires_in")
    token_type = response.get("token_type")

    if (
        isinstance(lifetime, bool) or not isinstance(lifetime, (int, float))
        or not math.isfinite(lifetime) or lifetime <= 0
        or not isinstance(token_type, str) or token_type.lower() != "bearer"
    ):
        raise RuntimeError("ChatGPT returned invalid token expiry or type")

    scopes = response.get("scope")

    if scopes is not None and not isinstance(scopes, str):
        raise RuntimeError("ChatGPT returned invalid granted scopes")

    return {
        **previous, "access_token": response["access_token"],
        "refresh_token": response["refresh_token"],
        "id_token": response.get("id_token", previous.get("id_token")),
        "expires_at": time.time() + lifetime,
        "scopes": scopes.split() if scopes is not None else previous.get("scopes", []),
    }


class ChatGPTSession:
    def __init__(self, store=None, driver=None, path=None):
        self._store = store if store is not None else CredentialStore(path)
        self._driver = driver if driver is not None else OAuthDriver()

    def available(self):
        # Inspect local consent only; token() verifies renewability on actual requests.
        try:
            data = self._store.snapshot()
            account = data["accounts"].get(data.get("active"), {})
            expiry = account.get("expires_at", 0)
            access = account.get("access_token")

            if (
                not isinstance(access, str) or not access
                or PLAN_SCOPE not in account.get("scopes", [])
                or isinstance(expiry, bool) or not isinstance(expiry, (int, float))
                or not math.isfinite(expiry)
            ):
                return False

            return expiry > time.time() + _REFRESH_MARGIN or bool(account.get("refresh_token"))
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, OverflowError):
            return False

    def login(self, selection=None):
        with self._store.locked() as data:
            selected = selection or data.get("active") or data.get("pending")

            if selected == "new":
                selected = None

            if selected is not None and selected not in data["accounts"]:
                raise RuntimeError("Unknown ChatGPT account; use --chatgpt-status to list accounts")

            account = data["accounts"].get(selected, {})
            self._store.save(data)
            pending = self._driver.authorize(account, data["host_id"])
            client_id = pending["client_id"]
            previous = data["accounts"].get(client_id, {"client_id": client_id})

            # Retain issued registration IDs even when code exchange must be repeated.
            data["accounts"][client_id] = previous

            if not previous.get("subject"):
                data["pending"] = client_id

            self._store.save(data)
            response = self._driver.exchange(pending)
            claims = self._driver.verify(response.get("id_token"), client_id, pending["nonce"])

            if previous.get("subject") not in (None, claims["sub"]):
                raise RuntimeError("ChatGPT identity changed; saved account was not replaced")

            account = _tokens(response, previous)
            account.update({
                "subject": claims["sub"], "email": claims.get("email", ""),
                "issuer": claims["iss"],
            })
            data["accounts"][client_id] = account
            data["active"] = client_id
            data.pop("pending", None)
            self._store.save(data)

            if PLAN_SCOPE not in account["scopes"]:
                raise RuntimeError(
                    "Signed in, but ChatGPT plan use was not granted; "
                    "run --chatgpt-login to enable it",
                )

            return account["email"] or client_id

    def token(self):
        # Serialize refreshes across processes; rotating tokens must never race.
        with self._store.locked() as data:
            account = data["accounts"].get(data.get("active"), {})

            if not account.get("access_token"):
                raise RuntimeError("Sign in first with --chatgpt-login")

            if PLAN_SCOPE not in account.get("scopes", []):
                raise RuntimeError("ChatGPT plan use is not authorized; run --chatgpt-login")

            if account["expires_at"] > time.time() + _REFRESH_MARGIN:
                return account["access_token"]

            try:
                response = self._driver.refresh(account)
            except SessionExpired:
                for field in _TOKEN_FIELDS:
                    account.pop(field, None)

                self._store.save(data)
                raise

            if response.get("id_token"):
                claims = self._driver.verify(response["id_token"], account["client_id"])

                if claims["sub"] != account["subject"]:
                    raise RuntimeError("ChatGPT refresh changed identity; credentials were preserved")

            refreshed = _tokens(response, account)
            data["accounts"][account["client_id"]] = refreshed
            self._store.save(data)

            if PLAN_SCOPE not in refreshed["scopes"]:
                raise RuntimeError("ChatGPT plan permission was removed; run --chatgpt-login")

            return refreshed["access_token"]

    def logout(self):
        failure = None

        with self._store.locked() as data:
            account = data["accounts"].get(data.get("active"), {})

            if account.get("refresh_token"):
                try:
                    self._driver.revoke(account)
                except RuntimeError as error:
                    failure = error

            for field in _TOKEN_FIELDS:
                account.pop(field, None)

            self._store.save(data)

        if failure is not None:
            raise failure

    def status(self):
        with self._store.locked() as data:
            rows = []

            for client_id, account in data["accounts"].items():
                label = " ".join((account.get("email") or client_id).split())
                state = "signed in" if account.get("access_token") else "signed out"
                marker = "*" if client_id == data.get("active") else "-"
                rows.append(f"{marker} {label} [{client_id}]: {state}")

        return "\n".join(rows) or "No saved ChatGPT accounts. Run --chatgpt-login."
