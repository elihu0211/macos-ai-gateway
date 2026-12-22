"""Read a page through the gateway: one image per call, typed result, retries on the statuses that pass."""
from __future__ import annotations

import base64
import json
import os
import random
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from email.message import Message
from typing import Any

RETRY_STATUS = frozenset({429, 502, 503, 504, 524})
# the gateway renames the service's Retry-After on its way out
RETRY_AFTER = ("Retry-After", "llm_provider-retry-after")


class GatewayError(Exception):
    """Anything that kept a page from being read.

    status: the HTTP status, None when there was no answer. retry_after: seconds the gateway asked to wait."""

    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


class RateLimited(GatewayError):
    """429: the queue is full."""


class Unavailable(GatewayError):
    """The gateway or its workers could not answer: 502, 503, 504, 524, no connection, or a timeout."""


class Untrusted(GatewayError):
    """The certificate did not verify: the root is missing or another one, or something on the way opens TLS.

    Nothing was sent, neither the key nor the page, and trying again would not change it."""


class Unauthorized(GatewayError):
    """401 or 403: the key is wrong or may not use the model."""


class Rejected(GatewayError):
    """The request was refused and will be refused again: fix it."""


class InvalidResponse(GatewayError):
    """A 200 whose body is not the documented result."""


@dataclass(frozen=True)
class Char:
    text: str
    confidence: float
    polygon: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float
    bbox: tuple[int, int, int, int]
    polygon: tuple[tuple[int, int], ...]
    vertical: bool
    status: str | None  # hybrid-ocr: agreed | resolved | review
    marked: str | None  # hybrid-ocr: the text with ⟦…⟧ where a person should look
    chars: tuple[Char, ...] | None  # one per character of `text` when the reading asked for char_boxes, else None


@dataclass(frozen=True)
class Region:
    type: str  # doc_title, paragraph_title, text, table, seal, image, header_image, ...
    bbox: tuple[int, int, int, int]  # [x0, y0, x1, y1] in the coordinates of the image as sent
    score: float
    text: str


@dataclass(frozen=True)
class Reading:
    text: str
    lines: tuple[Line, ...]
    width: int
    height: int
    engine: str
    seconds: float
    review: int  # lines still to review (hybrid-ocr)
    decoder: str | None  # what happened to the disputed lines (hybrid-ocr)
    truncated: bool  # the model's output ran too long: review the page
    regions: tuple[Region, ...] = ()  # layout regions in reading order: the markdown and json tasks, else empty


# what the service sends is JSON: the values below are checked as they are read, and a wrong shape is an InvalidResponse
def _points(value: Iterable[Any]) -> tuple[tuple[int, int], ...]:
    return tuple((int(x), int(y)) for x, y in value)


def _box(value: Iterable[Any]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(v) for v in value)
    return x0, y0, x1, y1


def _line(raw: Mapping[str, Any]) -> Line:
    chars = raw.get("chars")
    return Line(text=raw["text"], confidence=float(raw.get("confidence", 0.0)), bbox=_box(raw["bbox"]),
                polygon=_points(raw.get("polygon", ())), vertical=bool(raw.get("vertical", False)),
                status=raw.get("status"), marked=raw.get("marked"),
                chars=None if chars is None else tuple(
                    Char(c["text"], float(c["confidence"]), _points(c["polygon"])) for c in chars))


def _region(raw: Mapping[str, Any]) -> Region:
    return Region(type=raw["type"], bbox=_box(raw["bbox"]), score=float(raw.get("score", 0.0)),
                  text=raw.get("text", ""))


def parse(body: Mapping[str, Any], char_boxes: bool = False) -> Reading:
    """The body of a chat completion made with response_format json_object -> a Reading.

    With char_boxes every line must carry one box per character of its text: the boxes belong to the text, so
    a line without them is a broken answer, not one to make up for here."""
    try:
        choice = body["choices"][0]
        result = json.loads(choice["message"]["content"])
        lines = tuple(_line(raw) for raw in result["lines"])
        if char_boxes:
            for line in lines:
                if line.chars is None or "".join(c.text for c in line.chars) != line.text:
                    raise InvalidResponse(f"char_boxes asked for, but the boxes do not match the line {line.text!r}")
        return Reading(
            text=result["text"], lines=lines, width=int(result["width"]),
            height=int(result["height"]), engine=result["engine"], seconds=float(result["seconds"]),
            review=int(result.get("review", 0)), decoder=result.get("decoder"),
            truncated=choice.get("finish_reason") == "length",
            regions=tuple(_region(raw) for raw in result.get("regions", ())))
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise InvalidResponse(f"not the documented result: {error!r}") from error


def retry_after(headers: Mapping[str, str] | Message[str, str] | None) -> float | None:
    for name in RETRY_AFTER:
        value = (headers or {}).get(name)
        if value:
            try:
                return max(0.0, float(value))
            except ValueError:
                return None
    return None


class OcrClient:
    """base_url: where `/v1/chat/completions` lives, without the path.

    ca_file: the root certificate (PEM) of a gateway with its own authority, such as the bundled Caddy. It is then
    the only one trusted: not the certificates of the system, nor SSL_CERT_FILE and SSL_CERT_DIR, so a firewall that
    inspects TLS cannot stand in for the gateway even on a computer that trusts the firewall's own root.
    headers: sent with every request, for example the two of a Cloudflare Access service token.
    sleep and random: replaceable, so tests need no waiting."""

    def __init__(self, base_url: str, api_key: str, *, model: str = "hybrid-ocr", timeout: float = 600.0,
                 max_retries: int = 4, backoff: float = 1.0, headers: Mapping[str, str] | None = None,
                 ca_file: str | os.PathLike[str] | None = None,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random):
        if ca_file is not None and not base_url.lower().startswith("https://"):
            raise ValueError("ca_file needs an https:// base_url: without TLS there is no certificate to check")
        self.url = base_url.rstrip("/") + "/v1/chat/completions"
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.max_retries, self.backoff = max_retries, backoff
        self.headers = dict(headers or {})
        self.context = None if ca_file is None else ssl.create_default_context(cafile=ca_file)
        self.sleep, self.jitter = sleep, jitter

    def request(self, image: bytes, media_type: str, banned_chars: str, char_boxes: bool, task: str) -> bytes:
        body: dict[str, Any] = {
            "model": self.model, "temperature": 0, "response_format": {"type": "json_object"}, "task": task,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {
                "url": f"data:{media_type};base64," + base64.b64encode(image).decode("ascii")}}]}],
        }
        if banned_chars:
            body["banned_chars"] = banned_chars
        if char_boxes:
            body["char_boxes"] = True
        return json.dumps(body).encode("utf-8")

    def _once(self, payload: bytes) -> Mapping[str, Any]:
        request = urllib.request.Request(self.url, payload, {
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "User-Agent": "macos-ai-gateway-client", **self.headers})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout,  # noqa: S310 - a configured URL
                                        context=self.context) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as error:
            raise self._error(error) from error
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as error:
            reason = getattr(error, "reason", None)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise Untrusted(f"the certificate of the gateway did not verify: {reason.verify_message}") from error
            raise Unavailable(f"no answer from the gateway: {error}") from error
        except ValueError as error:
            raise InvalidResponse(f"the answer is not JSON: {error}") from error

    @staticmethod
    def _error(error: urllib.error.HTTPError) -> GatewayError:
        try:
            message = json.loads(error.read())["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = error.reason or "error"
        status, after = error.code, retry_after(error.headers)
        if status == 429:
            return RateLimited(message, status, after)
        if status in RETRY_STATUS:
            return Unavailable(message, status, after)
        if status in (401, 403):
            return Unauthorized(message, status)
        return Rejected(message, status)

    def read(self, image: bytes, media_type: str = "image/png", *, banned_chars: str = "",
             char_boxes: bool = False, task: str = "text") -> Reading:
        """One image -> its reading. Retries on 429, 502, 503, 504, 524 and a missing answer, with back-off."""
        payload = self.request(image, media_type, banned_chars, char_boxes, task)
        for attempt in range(self.max_retries + 1):
            try:
                return parse(self._once(payload), char_boxes)
            except (RateLimited, Unavailable) as error:
                if attempt == self.max_retries:
                    raise
                wait = error.retry_after
                self.sleep(wait if wait is not None else self.backoff * 2 ** attempt * (0.5 + self.jitter()))
        raise AssertionError("unreachable")  # pragma: no cover
