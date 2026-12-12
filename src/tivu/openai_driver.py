"""OpenAI Responses transport authenticated through ChatGPT."""

import json
import re
import urllib.error
import urllib.request
from http import HTTPStatus

from .chatgpt import ChatGPTSession
from .llm_errors import RETRY_STATUSES, LlmUnavailable

_RESPONSES_URL = "https://api.openai.com/v1/responses"
_JSON_TYPE = "application/json"
_POST_METHOD = "POST"
_SSE_DATA_PREFIX = "data:"
_COMPLETED_EVENT = "response.completed"
_FAILED_EVENTS = {"response.failed", "response.incomplete", "error"}
_MAX_ERROR_BYTES = 8192
_MAX_ERROR_DETAIL_CHARS = 600
_LIMIT_HINTS = {
    "rate_limit_exceeded": "rate limit reached; retry later or reduce the guide size",
    "subscription_sharing_usage_limit_exceeded": (
        "ChatGPT usage limit reached; manage usage at https://chatgpt.com/settings/usage"
    ),
    "subscription_sharing_usage_unavailable": "ChatGPT usage is temporarily unavailable; retry later",
    "subscription_sharing_user_not_eligible": "This ChatGPT account cannot authorize plan use",
    "subscription_sharing_unsupported_capability": "This request uses an unsupported ChatGPT capability",
    "subscription_sharing_invalid_user": "ChatGPT identity was rejected; check --chatgpt-status",
}


def _safe_detail(value, key):
    if not isinstance(value, str):
        return ""

    # Redact before truncating so partial keys cannot reach the terminal.
    value = value.replace(key, "[redacted]")
    value = re.sub(r"\bsk-[\w-]+", "[redacted]", value)
    value = re.sub(r"\bBearer\s+\S+", "Bearer [redacted]", value, flags=re.IGNORECASE)
    value = "".join(char if char.isprintable() else " " for char in value)
    return " ".join(value.split())[:_MAX_ERROR_DETAIL_CHARS]


def _http_error(error, key):
    message = f"LLM request failed (HTTP {error.code})"

    # Parse only the error field; never dump the response body.
    hint = (
        "check ChatGPT plan/app limits at https://chatgpt.com/settings/usage"
        if error.code == HTTPStatus.TOO_MANY_REQUESTS else "check ChatGPT sign-in and permissions"
    )

    try:
        body = json.loads(error.read(_MAX_ERROR_BYTES))
        details = body.get("error", body.get("detail", ""))
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        details = {}

    code = None
    detail = details

    if isinstance(details, dict):
        code = details.get("code") or details.get("type")
        detail = details.get("message")

    if isinstance(code, str):
        hint = _LIMIT_HINTS.get(code, hint)

    detail = _safe_detail(detail, key)
    suffix = f": {detail}" if detail else ""
    return f"{message}; {hint}{suffix}"


def _stream_response(response, token):
    parts = []

    for line in response:
        line = line.decode("utf-8").rstrip("\r\n")

        if line.startswith(_SSE_DATA_PREFIX):
            parts.append(line[len(_SSE_DATA_PREFIX):].lstrip())
            continue

        if line or not parts:
            continue

        event = json.loads("\n".join(parts))
        parts.clear()
        kind = event.get("type")

        if kind == _COMPLETED_EVENT:
            return event["response"]

        if kind in _FAILED_EVENTS:
            details = event.get("response", {}).get("error") or event
            code = details.get("code")
            hint = "ChatGPT inference did not complete"

            if isinstance(code, str):
                hint = _LIMIT_HINTS.get(code, hint)

            detail = _safe_detail(details.get("message"), token)
            raise RuntimeError(f"{hint}: {detail}" if detail else hint)

    raise RuntimeError("ChatGPT stream ended without completed inference")


class OpenAIDriver:
    def __init__(self, settings, session=None):
        self._settings = settings
        self._session = session if session is not None else ChatGPTSession()

    def available(self):
        return self._session.available()

    def generate(self, messages, output):
        # Keep Responses-specific fields and role mapping out of task orchestration.
        payload = {
            "model": self._settings["model"],
            "store": False,
            "stream": True,
            "input": [
                {**message, "role": "developer" if message["role"] == "system"
                 else message["role"]}
                for message in messages
            ],
            "text": {"format": output},
        }

        if self._settings.get("reasoning_effort"):
            payload["reasoning"] = {"effort": self._settings["reasoning_effort"]}

        return self._result(self._request(payload))

    def _request(self, payload):
        key = self._session.token()
        request = urllib.request.Request(
            _RESPONSES_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": _JSON_TYPE},
            method=_POST_METHOD,
        )
        # Do not forward credentials if the endpoint redirects.
        request.add_unredirected_header("Authorization", f"Bearer {key}")

        try:
            with urllib.request.urlopen(
                request, timeout=self._settings["timeout_seconds"],
            ) as response:
                data = _stream_response(response, key)
        except urllib.error.HTTPError as error:
            with error:
                message = _http_error(error, key)

            failure = LlmUnavailable if error.code in RETRY_STATUSES else RuntimeError
            raise failure(message) from None
        except (OSError, urllib.error.URLError):
            raise LlmUnavailable("LLM connection failed or timed out") from None
        except (ValueError, UnicodeError, KeyError, TypeError, AttributeError):
            raise RuntimeError("LLM returned invalid JSON") from None

        return data

    def _result(self, data):
        if not isinstance(data, dict) or data.get("status") != "completed":
            raise RuntimeError("LLM response did not complete")

        try:
            text = "".join(
                part["text"]
                for item in data["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"
            )
            result = json.loads(text)
        except (KeyError, TypeError, AttributeError, ValueError):
            raise RuntimeError("LLM returned no valid selection") from None

        return result
