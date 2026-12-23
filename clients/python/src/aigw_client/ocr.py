"""Read an image, or a whole PDF, through the gateway: typed results, retries on the statuses that pass."""
from __future__ import annotations

import base64
import http.client
import json
import os
import random
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from email.message import Message
from typing import IO, Any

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
    """The gateway or its workers could not answer: 502, 503, 504, 524, no connection, a timeout, or an answer that
    was cut off on its way."""


class Untrusted(GatewayError):
    """The certificate did not verify: the root is missing or another one, or something on the way opens TLS.

    Nothing was sent, neither the key nor the page, and trying again would not change it."""


class Unauthorized(GatewayError):
    """401 or 403: the key is wrong or may not use the model. Or no HTTP status: the gateway did not accept the client
    certificate, or asked for one that was not given."""


class Rejected(GatewayError):
    """The request was refused and will be refused again: fix it. A redirect (3xx) is one of these: it is not followed,
    so base_url or what stands in front of the gateway has to change."""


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
    status: str | None  # hybrid-ocr: agreed | resolved | review; pp-ocr: review for a line under a stamp or another sheet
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
    review: int  # lines still to review
    decoder: str | None  # what happened to the disputed lines (hybrid-ocr)
    truncated: bool  # the model's output ran too long: review the page
    regions: tuple[Region, ...] = ()  # layout regions in reading order: the markdown and json tasks, else empty


@dataclass(frozen=True)
class DocumentLine:
    text: str
    confidence: float | None  # None: the engine gives none
    bbox: tuple[int, int, int, int]  # [x0, y0, x1, y1] in pixels of the page as sent, before it was turned
    review: bool  # a person has to check it
    alternatives: tuple[str, ...]  # what each reader read, when they disagree about the line
    # hybrid-ocr: agreed | resolved | review, how its two readers compare; it does not replace `review`.
    # None: one reader, or a gateway that does not give it yet
    status: str | None = None


@dataclass(frozen=True)
class Page:
    page: int  # its number in the file as sent, from 1
    width: int
    height: int
    rotation: int  # degrees it was turned counter-clockwise to stand upright
    text: str  # empty with the task kv, which reads fields only
    lines: tuple[DocumentLine, ...]  # empty when the engine has no lines (sikadeer-ocr)
    review: bool  # a person has to check the whole page: the doubt has no line, or the reading was cut off


@dataclass(frozen=True)
class Document:
    model: str  # the engine that read it
    pages: tuple[Page, ...]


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


def _get(raw: Mapping[str, Any], name: str, *kinds: type) -> Any:
    """A field of document.v1. An error names the field and never its value, which could be text of the page."""
    value = raw[name]
    if not isinstance(value, kinds):
        raise TypeError(f"{name} is not {' or '.join(kind.__name__ for kind in kinds)}")
    return value


def _document_line(raw: Mapping[str, Any], alternatives: Mapping[str, tuple[str, ...]]) -> DocumentLine:
    confidence = _get(raw, "confidence", int, float, type(None))
    x0, y0, x1, y1 = (round(at) for at in _get(raw, "bbox", list))
    return DocumentLine(text=_get(raw, "text", str), confidence=None if confidence is None else float(confidence),
                        bbox=(x0, y0, x1, y1), review=_get(raw, "review", bool),
                        alternatives=alternatives.get(_get(raw, "id", str), ()),
                        status=_get(raw, "status", str, type(None)) if "status" in raw else None)


def _page(raw: Mapping[str, Any], review: Iterable[Mapping[str, Any]], truncated: bool) -> Page:
    """review: the entries of this page."""
    if raw["status"] != "ok":  # /v1/ocr answers with an error instead; it may not pass for an empty page
        raise ValueError("a page was not read")
    alternatives: dict[str, tuple[str, ...]] = {}
    for entry in review:
        line = _get(entry, "line_id", str, type(None))
        texts = tuple(_get(reading, "text", str) for reading in _get(entry, "alternatives", list))
        if line is None:
            truncated = True
        else:
            alternatives[line] = alternatives.get(line, ()) + texts
    return Page(page=_get(raw, "page", int), width=_get(raw, "width", int), height=_get(raw, "height", int),
                rotation=_get(raw, "rotation", int), text=_get(raw, "text", str, type(None)) or "",
                lines=tuple(_document_line(line, alternatives) for line in _get(raw, "lines", list)), review=truncated)


def parse_document(body: Mapping[str, Any]) -> Document:
    """The answer of POST /v1/ocr, a document.v1 object -> a Document."""
    try:
        if body["schema"] != "document.v1":
            raise ValueError("schema is not document.v1")
        review = [(_get(entry, "page", int), entry) for entry in _get(body, "review", list)]
        truncated = {_get(entry, "page", int) for entry in _get(body, "warnings", list) if entry["code"] == "truncated"}
        pages = tuple(_page(raw, [entry for at, entry in review if at == raw["page"]], raw["page"] in truncated)
                      for raw in _get(body, "pages", list))
        if not pages:
            raise ValueError("no pages")
        return Document(model=_get(body, "model", str), pages=pages)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer to report, not an address to go to. urllib would repeat the call there with every
    header it was given, so the key and a service token would reach a host that nobody configured, and whatever that
    host answered would pass for the gateway's reading."""

    def http_error_302(self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
                       headers: http.client.HTTPMessage) -> None:
        # nobody takes it, so urllib raises the HTTPError of the redirect itself, and never reads where it points
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def redirected(status: int, location: str | None) -> str:
    """What to say about a redirect. Of where it points only the host: the rest of the address can carry a token of
    the proxy that sent it."""
    try:
        host = urllib.parse.urlsplit(location or "").hostname
    except ValueError:
        host = None
    where = f" to {host}" if host else ""
    return (f"the gateway answered with a redirect ({status}{where}), which is not followed: the key would go with it. "
            "Check base_url and what stands in front of the gateway")


NO_CLIENT_CERTIFICATE = "the gateway did not accept the client certificate, or none was given"


def refused_client_certificate(error: BaseException) -> bool:
    """The gateway's alert about our certificate, or about having none. TLS 1.3 sends it after the handshake, so it
    can arrive while the answer is read, outside of URLError."""
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    alert = str(cause.reason) if isinstance(cause, ssl.SSLError) else ""
    return "ALERT" in alert and ("CERTIFICATE" in alert or "UNKNOWN_CA" in alert)


ALERT_WAIT = 2.0  # seconds; the alert follows the handshake at once, and a gateway that has none says nothing


class _Listener(http.client.HTTPSConnection):
    """A connection that only listens: it sends nothing after the handshake, not even the request."""

    def connect(self) -> None:
        super().connect()
        self.sock.settimeout(ALERT_WAIT)
        self.sock.recv(1)  # raises the alert
        raise ConnectionError("no alert")


class _Listen(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext | None) -> None:
        super().__init__(context=context)
        self.given = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_Listener, req, context=self.given)


class OcrClient:
    """base_url: where `/v1/chat/completions` and `/v1/ocr` live, without the path.

    ca_file: the root certificate (PEM) of a gateway whose certificate comes from an authority of your own. It is then
    the only one trusted: not the certificates of the system, nor SSL_CERT_FILE and SSL_CERT_DIR, so a firewall that
    inspects TLS cannot stand in for the gateway even on a computer that trusts the firewall's own root.
    client_cert: the certificate (PEM) of this caller, for a gateway that asks for one (mutual TLS). client_key: its
    key, unless the same file holds both.
    headers: sent with every request, for example the two of a Cloudflare Access service token.
    max_wait: the longest wait before a retry, in seconds, whatever the gateway asks for in Retry-After.
    sleep and random: replaceable, so tests need no waiting.

    The key and `headers` go to base_url only: a redirect is never followed, it is raised as Rejected."""

    def __init__(self, base_url: str, api_key: str, *, model: str = "hybrid-ocr", timeout: float = 600.0,
                 max_retries: int = 4, backoff: float = 1.0, max_wait: float = 60.0,
                 headers: Mapping[str, str] | None = None,
                 ca_file: str | os.PathLike[str] | None = None,
                 client_cert: str | os.PathLike[str] | None = None, client_key: str | os.PathLike[str] | None = None,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random):
        if ca_file is not None and not base_url.lower().startswith("https://"):
            raise ValueError("ca_file needs an https:// base_url: without TLS there is no certificate to check")
        if client_cert is not None and not base_url.lower().startswith("https://"):
            raise ValueError("client_cert needs an https:// base_url: without TLS no certificate is shown")
        if client_key is not None and client_cert is None:
            raise ValueError("client_key needs client_cert")
        self.url = base_url.rstrip("/") + "/v1/chat/completions"
        self.file_url = base_url.rstrip("/") + "/v1/ocr"
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.max_retries, self.backoff, self.max_wait = max_retries, backoff, max_wait
        self.headers = dict(headers or {})
        self.context = None
        handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
        if ca_file is not None or client_cert is not None:
            self.context = ssl.create_default_context(cafile=ca_file)
            if client_cert is not None:
                self.context.load_cert_chain(client_cert, client_key)
            handlers.append(urllib.request.HTTPSHandler(context=self.context))
        self.opener = urllib.request.build_opener(*handlers)
        self.listener = urllib.request.build_opener(_Listen(self.context))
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

    def _once(self, url: str, payload: bytes) -> Mapping[str, Any]:
        request = urllib.request.Request(url, payload, {
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "User-Agent": "macos-ai-gateway-client", **self.headers})
        try:
            with self.opener.open(request, timeout=self.timeout) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as error:
            with error:  # closes the connection, also for a redirect, whose body nobody reads
                raise self._error(error) from error
        # Everything the network can do to a call, while it is sent and while the answer is read. urllib wraps only
        # what happens before the answer begins: a body cut short or a status line that is not HTTP arrives as it is
        except (OSError, http.client.HTTPException) as error:
            if refused_client_certificate(error):
                raise Unauthorized(NO_CLIENT_CERTIFICATE) from error
            if isinstance(getattr(error, "reason", error), (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError)):
                self._ask_why(url)
            reason = getattr(error, "reason", None)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise Untrusted(f"the certificate of the gateway did not verify: {reason.verify_message}") from error
            # http.client quotes what it received in its message: name the kind only
            said = error if isinstance(error, OSError) else type(error).__name__
            raise Unavailable(f"no answer from the gateway: {said}") from error
        except ValueError as error:
            raise InvalidResponse(f"the answer is not JSON: {error}") from error

    def _ask_why(self, url: str) -> None:
        """A gateway that refuses the client certificate says so and closes at once. When our request is still on its
        way then, sending it fails and the alert cannot be read any more. The same can happen to any other request,
        however small, so connect again and only listen."""
        if not url.lower().startswith("https://"):
            return
        try:
            self.listener.open(url, timeout=self.timeout)
        except (OSError, http.client.HTTPException) as error:
            if refused_client_certificate(error):
                raise Unauthorized(NO_CLIENT_CERTIFICATE) from error

    @staticmethod
    def _error(error: urllib.error.HTTPError) -> GatewayError:
        if 300 <= error.code < 400:
            return Rejected(redirected(error.code, error.headers.get("Location")), error.code)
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

    def _send(self, url: str, payload: bytes) -> Mapping[str, Any]:
        """The answer, asked for again when it is an error that passes."""
        for attempt in range(self.max_retries + 1):
            try:
                return self._once(url, payload)
            except (RateLimited, Unavailable) as error:
                if attempt == self.max_retries:
                    raise
                wait = error.retry_after
                if wait is None:
                    wait = self.backoff * 2 ** attempt * (0.5 + self.jitter())
                # a proxy on the way can ask for a day, or for more than time.sleep() takes
                self.sleep(min(wait, self.max_wait))
        raise AssertionError("unreachable")  # pragma: no cover

    def read(self, image: bytes, media_type: str = "image/png", *, banned_chars: str = "",
             char_boxes: bool = False, task: str = "text") -> Reading:
        """One image -> its reading. Retries on 429, 502, 503, 504, 524 and a missing answer, with back-off."""
        return parse(self._send(self.url, self.request(image, media_type, banned_chars, char_boxes, task)), char_boxes)

    def read_file(self, file: bytes, media_type: str = "application/pdf", *, task: str = "text",
                  dpi: int = 200) -> Document:
        """A whole PDF or image -> its pages, rendered and read by the gateway.

        dpi: what the pages of a PDF are rendered at, 72 to 300. A file with more pages than the gateway reads in one
        call is Rejected (413): it is not split here. One page that cannot be read fails the call. Retries like
        read()."""
        kind = "image_url" if media_type.startswith("image/") else "document_url"
        uri = f"data:{media_type};base64," + base64.b64encode(file).decode("ascii")
        # the gateway drops an option outside of extra_body without a word
        body = {"model": self.model, "document": {"type": kind, kind: uri}, "extra_body": {"task": task, "dpi": dpi}}
        return parse_document(self._send(self.file_url, json.dumps(body).encode("utf-8")))
