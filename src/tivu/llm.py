"""Small structured-output client for OpenAI-compatible and local endpoints."""

import json
import re
import time
import uuid
from urllib.parse import urlsplit

from .safe_http import MAX_TEXT_BYTES, FetchError, fetch_url

_JSON_TYPE = "application/json"
_COMPLETIONS_PATH = "/chat/completions"
_MAX_ATTEMPTS = 3
_RETRY_DELAYS = (0.8, 2.0)
_RETRY_STATUSES = {429, 500, 502, 503, 504}
_PROVIDER_ENDPOINTS = {
    "openai-compatible": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "ollama": "http://localhost:11434/v1",
}
_KEY_REQUIRED_ENDPOINTS = {
    "https://api.openai.com/v1", "https://api.anthropic.com/v1",
}


class LlmError(RuntimeError):
    """Provider unavailable or returned invalid structured output."""


def _redact(text, key):
    if key:
        text = text.replace(key, "[redacted]")
    text = re.sub(r"\bsk-[\w-]+", "[redacted]", text)
    return re.sub(r"\bBearer\s+\S+", "Bearer [redacted]", text, flags=re.I)


def _validate_url(url):
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise LlmError("Invalid AI endpoint") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LlmError("AI endpoint must be HTTP or HTTPS")
    if parts.username or parts.password:
        raise LlmError("AI endpoint must not contain credentials")
    return url


class LlmClient:
    """One structured output provider; optional by design."""

    def __init__(self, endpoint, model, api_key, timeout=30, provider="openai-compatible"):
        self._endpoint = (endpoint or _PROVIDER_ENDPOINTS.get(provider, "")).strip().rstrip("/")
        self._model = (model or "").strip()
        self._key = api_key or ""
        self._timeout = timeout
        self._provider = provider
        self._session = str(uuid.uuid4())

    def missing_settings(self):
        missing = []
        if not self._model:
            missing.append("model")
        if not self._endpoint:
            missing.append("endpoint")
        elif not self._key and self._endpoint in _KEY_REQUIRED_ENDPOINTS:
            missing.append("credential")
        return tuple(missing)

    def available(self):
        return not self.missing_settings()

    def _opencode_go(self):
        parts = urlsplit(self._endpoint)
        return parts.hostname == "opencode.ai" and parts.path.startswith("/inference/go/")

    def generate(self, messages, schema, name="response"):
        if not self.available():
            raise LlmError("AI settings are incomplete")
        _validate_url(self._endpoint)
        if self._provider == "anthropic":
            return self._generate_anthropic(messages, schema, name)

        payload = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": name, "strict": True, "schema": schema,
                },
            },
        }
        headers = {"Content-Type": _JSON_TYPE, "Accept": _JSON_TYPE}
        if self._opencode_go():
            headers["x-opencode-session"] = self._session
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        data = self._send(_COMPLETIONS_PATH, payload, headers)
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") not in ("stop", "length", None):
                raise ValueError("incomplete")
            content = choice["message"]["content"]
            if isinstance(content, str):
                return json.loads(content)
            return content
        except (KeyError, IndexError, TypeError, ValueError):
            raise LlmError("AI returned invalid structured output") from None

    def _generate_anthropic(self, messages, schema, name):
        payload = {
            "model": self._model,
            "max_tokens": 2048,
            "system": "\n".join(row["content"] for row in messages if row["role"] == "system"),
            "messages": [row for row in messages if row["role"] != "system"],
            "tools": [{"name": name, "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": name},
        }
        data = self._send("/messages", payload, {
            "Content-Type": _JSON_TYPE, "Accept": _JSON_TYPE,
            "x-api-key": self._key, "anthropic-version": "2023-06-01",
        })
        try:
            return next(
                row["input"] for row in data["content"]
                if row["type"] == "tool_use" and row["name"] == name
            )
        except (KeyError, StopIteration, TypeError):
            raise LlmError("AI returned invalid structured output") from None

    def _send(self, path, payload, headers):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in range(_MAX_ATTEMPTS):
            try:
                _response, raw = fetch_url(
                    self._endpoint + path,
                    max_bytes=MAX_TEXT_BYTES, timeout=self._timeout,
                    trusted_urls=(self._endpoint,), headers=headers,
                    data=body, method="POST",
                )
                return json.loads(raw)
            except FetchError as error:
                if attempt + 1 < _MAX_ATTEMPTS and _transient(error):
                    time.sleep(_RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)])
                    continue
                raise LlmError(f"AI request failed: {_redact(str(error), self._key)}") from None
            except (ValueError, UnicodeError):
                raise LlmError("AI returned invalid structured output") from None


def _transient(error):
    text = str(error)
    match = re.search(r"HTTP (\d{3})", text)
    return "timed out" in text or bool(match and int(match.group(1)) in _RETRY_STATUSES)

