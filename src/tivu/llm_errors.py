"""Shared LLM transport failures."""

from http import HTTPStatus

RETRY_STATUSES = {
    HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS,
    HTTPStatus.INTERNAL_SERVER_ERROR, HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT,
}


class LlmUnavailable(RuntimeError):
    """A temporary transport failure permits another configured endpoint."""
