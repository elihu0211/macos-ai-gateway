"""De-identification service with an OpenAI-compatible interface: the model `redact`.

An image or a PDF goes in; the same page comes out with personal data painted over, and a list of what was
painted and where (never what it said). A PDF is read page by page and rebuilt from the painted pictures, so
its text layer does not come along. The page is read by the OCR service on this machine, the data is found in
the text by rules and checksums (names without a label by Apple's on-device model), and what is not text (seals, pictures, faces, barcodes) by the layout model
and Apple Vision. Worker processes do the work, so a hung job is killed without disturbing the others.

A request takes its place before any pixel is decoded, so an overloaded service answers 429 at once.
Neither pages nor findings are logged.
"""
import asyncio
import base64
import json
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, Literal, Protocol, TypedDict

import redaction
from aigw import document, errors, upload
from aigw.images import media_type
from aigw.memory import MB
from aigw.queueing import (
    PRIORITY_NORMAL,
    Abandoned,
    Bodies,
    JobFailed,
    Lane,
    Overloaded,
    Place,
    Rejected,
    WorkerFailed,
    WorkerPool,
    priority_from_headers,
    tenant_from_headers,
)
from aigw.settings import Redact, load, performance_cores
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

import jobs

MODEL = "redact"


settings = load(Redact)
# a worker waits for the OCR service while it holds a page, so there are more of them than cores would need
WORKERS = settings.redact_workers or min(4, max(1, performance_cores() // 2))
QUEUE = settings.redact_queue
JOB_TIMEOUT = settings.redact_job_timeout
# MB one worker may take before it is replaced; 0 is no limit
MEMORY = settings.redact_max_memory_mb
MAX_BODY = settings.redact_max_body_mb * MB

class Runner(Protocol):
    """What the service needs of its pool of worker processes: aigw.queueing.WorkerPool is one."""

    async def run(self, function: Callable[[jobs.Job], jobs.Answer], payload: jobs.Job, *,
                  wanted: Callable[[], Awaitable[bool]] | None = None,
                  tenant: str = "default", priority: int = PRIORITY_NORMAL,
                  max_wait: float = 0) -> jobs.Answer: ...

    def state(self) -> str: ...

    async def close(self) -> None: ...


class Unstarted:
    """The pool until the service starts: it has no workers, and no job reaches it, because the lane is only
    opened in `lifespan`."""

    async def run(self, function: Callable[[jobs.Job], jobs.Answer], payload: jobs.Job, *,
                  wanted: Callable[[], Awaitable[bool]] | None = None,
                  tenant: str = "default", priority: int = PRIORITY_NORMAL,
                  max_wait: float = 0) -> jobs.Answer:
        raise WorkerFailed("the service has not started")

    def state(self) -> str:
        return "absent"

    async def close(self) -> None:
        return None


class State(TypedDict):
    lane: Lane
    pool: Runner


state = State(lane=Lane(WORKERS, QUEUE), pool=Unstarted())
# the queue counts requests; this counts their bytes, before they are read
bodies = Bodies(MAX_BODY, settings.redact_body_budget_mb * MB)


class Part(BaseModel):
    type: str
    text: str | None = None
    image_url: dict[str, Any] | str | None = None


class Message(BaseModel):
    role: str
    content: str | list[Part] | None = None


class ChatRequest(BaseModel):
    model: str
    messages: list[Message]
    stream: bool = False
    # in extra_body with the OpenAI SDK
    entities: list[str] | None = None  # kinds of text to find; omitted: all of redaction.ENTITIES; []: none
    visual: list[str] = []  # what is not text, from redaction.VISUAL
    ocr_model: Literal["pp-ocr", "hybrid-ocr", "apple-vision"] = "pp-ocr"
    mask_review: bool = False  # hybrid-ocr: paint every line it left marked for review
    pad: int = 4  # pixels added around every box, 0 to 64
    fill: str = "black"  # how a box is erased: redaction.FILLS, or #RRGGBB
    dpi: int | None = None  # PDF only: the resolution its pages are rendered at, 72 to 300
    dry_run: bool = False  # only find: no image in the answer


class RedactRequest(BaseModel):
    """POST /v1/redact: the fields of a chat request, with the page or PDF as `file`."""
    file: str
    entities: list[str] | None = None
    visual: list[str] = []
    ocr_model: Literal["pp-ocr", "hybrid-ocr", "apple-vision"] = "pp-ocr"
    mask_review: bool = False
    pad: int = 4
    fill: str = "black"
    dpi: int | None = None
    dry_run: bool = False

    def chat(self) -> ChatRequest:
        part = {"type": "image_url", "image_url": {"url": self.file}}
        return ChatRequest.model_validate({**self.model_dump(exclude={"file"}), "model": MODEL,
                                           "messages": [{"role": "user", "content": [part]}]})


async def read_body(request: Request, place: Place) -> bytes:
    """The body, up to the size limit."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        # past the limit, keep reading and discard: answering early only shows the caller a broken pipe
        if size <= MAX_BODY:
            chunks.append(chunk)
        else:
            chunks.clear()
    if size > MAX_BODY:
        raise HTTPException(413, f"request body larger than {MAX_BODY // 1024 // 1024} MB")
    place.size = size
    return b"".join(chunks)


def invalid_fields(error: ValidationError) -> HTTPException:
    first = error.errors()[0]
    return HTTPException(422, f"{'.'.join(str(part) for part in first['loc'])}: {first['msg']}")


async def read_request[Body: BaseModel](request: Request, place: Place, kind: type[Body]) -> Body:
    """Read the body with a size limit, then parse it off the event loop."""
    body = await read_body(request, place)
    try:
        return await asyncio.to_thread(kind.model_validate_json, body)
    except ValidationError as error:
        raise invalid_fields(error) from error


def plan_of(body: ChatRequest) -> jobs.Job:
    """The job a request asks for, or an HTTP error naming what is wrong with it."""
    urls = [
        url for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
        if isinstance(url := part.image_url.get("url") if isinstance(part.image_url, dict) else part.image_url, str)
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"exactly one image or PDF per request, got {len(urls)}")
    entities = redaction.ENTITIES if body.entities is None else tuple(dict.fromkeys(body.entities))
    for name, given, known in (("entities", entities, redaction.ENTITIES), ("visual", body.visual, redaction.VISUAL)):
        unknown = [kind for kind in given if kind not in known]
        if unknown:
            raise HTTPException(400, f"unknown {name} {', '.join(unknown)}; available: {', '.join(known)}")
    if not entities and not body.visual:
        raise HTTPException(400, "nothing to look for: give entities, visual, or both")
    if any(kind in redaction.REGION_KINDS for kind in body.visual) and body.ocr_model == "apple-vision":
        raise HTTPException(400, "seal and image regions come from the layout model: use pp-ocr or hybrid-ocr")
    if body.mask_review and body.ocr_model != "hybrid-ocr":
        raise HTTPException(400, "mask_review marks the lines hybrid-ocr could not settle: use ocr_model hybrid-ocr")
    if not 0 <= body.pad <= 64:
        raise HTTPException(400, "pad is 0 to 64 pixels")
    if not redaction.is_fill(body.fill):
        raise HTTPException(400, f"unknown fill {body.fill!r}; available: {', '.join(redaction.FILLS)}, or #RRGGBB")
    if body.dpi is not None and not 72 <= body.dpi <= 300:
        raise HTTPException(400, "dpi is 72 to 300")
    options = redaction.Options(entities=entities, visual=tuple(dict.fromkeys(body.visual)),
                                mask_review=body.mask_review, pad=body.pad, fill=body.fill)
    return jobs.Job(urls[0], body.ocr_model, options, body.dry_run, body.dpi or 0)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
    state["lane"] = Lane(WORKERS, QUEUE)
    state["pool"] = WorkerPool(WORKERS, jobs.warm, timeout=JOB_TIMEOUT, record=state["lane"].record,
                               memory_limit=MEMORY * MB)
    yield
    await state["pool"].close()


app = FastAPI(title="redact-service", version="1.0.0", lifespan=lifespan)


def error_response(status: int, message: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    """OpenAI error shape: it is the only part of an error the gateway passes on."""
    return JSONResponse(errors.body(status, message, headers), status_code=status, headers=headers)


@app.exception_handler(HTTPException)
def http_error(_: Request, error: HTTPException) -> JSONResponse:
    return error_response(error.status_code, error.detail, error.headers)


@app.exception_handler(RequestValidationError)
def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
    first = error.errors()[0]
    return error_response(422, f"{'.'.join(str(part) for part in first['loc'][1:])}: {first['msg']}")


@app.exception_handler(Rejected)
def rejected(_: Request, error: Rejected) -> JSONResponse:
    return error_response(error.status, error.message, {"Retry-After": "5"} if error.status == 503 else None)


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded) -> JSONResponse:
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(WorkerFailed)
def worker_failed(_: Request, error: WorkerFailed) -> JSONResponse:
    return error_response(503, str(error), {"Retry-After": "5"})


@app.exception_handler(JobFailed)
def job_failed(_: Request, error: JobFailed) -> JSONResponse:
    return error_response(500, str(error))


@app.exception_handler(Abandoned)
def abandoned(_: Request, __: Abandoned) -> JSONResponse:
    return error_response(499, "client closed the request")


@app.get("/health")
async def health() -> JSONResponse:
    pool = state["pool"].state()
    body: dict[str, Any] = {"status": "failed" if pool == "failed" else "ok", "workers": pool, "lane": state["lane"].stats(),
            "bodies": bodies.stats(), "ocr": jobs.OCR_URL}
    return JSONResponse(body, status_code=503 if pool == "failed" else 200)


@app.get("/v1/models")
def list_models() -> dict[str, Any]:
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "local"}]}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> dict[str, Any]:
    async with bodies.admit(request) as place:
        return await answer(await read_request(request, place, ChatRequest), request)


@app.post("/v1/redact")
async def redact_document(request: Request) -> dict[str, Any]:
    """The same work as the chat endpoint, answered as a document.v1 object instead of a string inside a message."""
    async with bodies.admit(request) as place:
        if upload.is_multipart(request.headers):
            fields, data = await upload.read_form(request.scope, await read_body(request, place), ("entities", "visual"))
            kind = media_type(data[:16])
            if kind is None:
                raise HTTPException(415, "not a PDF, PNG, JPEG, TIFF, WebP or BMP file")
            uri = f"data:{kind};base64," + await asyncio.to_thread(lambda: base64.b64encode(data).decode("ascii"))
            try:
                body = RedactRequest.model_validate({**fields, "file": uri})
            except ValidationError as error:
                raise invalid_fields(error) from error
        else:
            body = await read_request(request, place, RedactRequest)
        reply = await answer(body.chat(), request)
        result = json.loads(reply["choices"][0]["message"]["content"])
        return await asyncio.to_thread(document.redacted, result, body.file)


async def answer(body: ChatRequest, request: Request) -> dict[str, Any]:
    if body.model.removeprefix("openai/") != MODEL:
        raise HTTPException(404, f"unknown model {body.model}; available: {MODEL}")
    if body.stream:
        raise HTTPException(400, "stream is not supported; set stream=false")
    job = plan_of(body)

    async def wanted() -> bool:
        return not await request.is_disconnected()

    with state["lane"].admit():
        result = await state["pool"].run(
            jobs.run,
            job,
            wanted=wanted,
            tenant=tenant_from_headers(request.headers),
            priority=priority_from_headers(request.headers),
            max_wait=settings.redact_queue_max_wait,
        )
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": MODEL,
        # one JSON document: the painted image as a data URI, and what was painted
        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(result)},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
