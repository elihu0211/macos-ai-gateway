"""The body of an error answer: the OpenAI shape, plus a `code` that does not change between releases, whether
trying again can help, and how long to wait. Standard library only."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_CODES = {400: "invalid_request", 401: "unauthenticated", 403: "permission_denied", 404: "not_found",
          409: "conflict", 413: "too_large", 415: "unsupported_media", 422: "invalid_request", 429: "queue_full",
          499: "client_closed", 502: "unavailable", 503: "unavailable"}
_RETRYABLE = (429, 502, 503)


def body(status: int, message: str, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
    """`headers` are those of the answer: Retry-After is repeated in the body, as the gateway renames it."""
    wait = (headers or {}).get("Retry-After", "")
    return {"error": {
        "message": message,
        "type": "invalid_request_error" if status < 500 else "server_error",
        "code": _CODES.get(status, "invalid_request" if status < 500 else "internal"),
        "retryable": status in _RETRYABLE,
        "retry_after": int(wait) if wait.isdecimal() else None,
    }}
