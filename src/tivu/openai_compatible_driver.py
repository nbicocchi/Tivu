"""OpenAI-compatible Chat Completions transport."""

import json
import os
import re
import urllib.error
import urllib.request

from .llm_errors import RETRY_STATUSES, LlmUnavailable

_JSON_TYPE = "application/json"
_POST_METHOD = "POST"
_COMPLETIONS_PATH = "/chat/completions"
_MAX_ERROR_BYTES = 8192
_MAX_ERROR_CHARS = 600


class OpenAICompatibleDriver:
    def __init__(self, settings):
        self._settings = settings

    def available(self):
        variable = self._settings.get("api_key_env")
        return not variable or bool(os.environ.get(variable, "").strip())

    def generate(self, messages, output):
        variable = self._settings.get("api_key_env")
        key = os.environ.get(variable, "").strip() if variable else ""

        if variable and not key:
            raise RuntimeError(f"Missing API key environment variable: {variable}")

        payload = {
            "model": self._settings["model"],
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {key: value for key, value in output.items() if key != "type"},
            },
            "stream": False,
        }

        if self._settings.get("reasoning_effort"):
            payload["reasoning_effort"] = self._settings["reasoning_effort"]

        request = urllib.request.Request(
            self._settings["base_url"].rstrip("/") + _COMPLETIONS_PATH,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": _JSON_TYPE},
            method=_POST_METHOD,
        )

        # Never forward API credentials to redirect targets.
        if key:
            request.add_unredirected_header("Authorization", f"Bearer {key}")

        try:
            with urllib.request.urlopen(
                request, timeout=self._settings["timeout_seconds"],
            ) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                message = self._error(error, key)

            failure = LlmUnavailable if error.code in RETRY_STATUSES else RuntimeError
            raise failure(message) from None
        except (OSError, urllib.error.URLError):
            raise LlmUnavailable("LLM connection failed or timed out") from None
        except (ValueError, UnicodeError):
            raise RuntimeError("LLM returned invalid JSON") from None

        try:
            choice = data["choices"][0]

            if choice["finish_reason"] != "stop":
                raise RuntimeError("LLM response did not complete")

            return json.loads(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError("LLM returned invalid structured output") from None

    def _error(self, error, key):
        detail = ""

        try:
            body = json.loads(error.read(_MAX_ERROR_BYTES))
            detail = body["error"]

            if isinstance(detail, dict):
                detail = detail.get("message", "")
        except (ValueError, KeyError, TypeError, OSError):
            pass

        if not isinstance(detail, str):
            detail = ""

        # Redact before truncation, including echoed bearer credentials.
        if key:
            detail = detail.replace(key, "[redacted]")

        detail = re.sub(r"\bsk-[\w-]+", "[redacted]", detail)
        detail = re.sub(r"\bBearer\s+\S+", "Bearer [redacted]", detail, flags=re.IGNORECASE)
        detail = " ".join(
            "".join(char if char.isprintable() else " " for char in detail).split()
        )[:_MAX_ERROR_CHARS]
        suffix = f": {detail}" if detail else ""
        return f"LLM request failed (HTTP {error.code}){suffix}"
