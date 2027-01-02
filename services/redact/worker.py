"""OpenAI 相容介面的去識別化服務：模型 `redact`。

傳入影像或 PDF；回傳同一頁面，個資已塗掉，並附塗了什麼、在哪裡的清單（絕不含原文）。PDF 逐頁讀取，再由塗過
的圖片重建，所以文字層不會帶過來。頁面由本機的 OCR 服務讀取，資料由規則與檢查碼在文字中找出（沒有標籤的姓名
由 Apple 裝置端模型找），非文字內容（印章、圖片、人臉、條碼）由版面模型與 Apple Vision 找出。工作由 worker
程序執行，所以卡住的工作可直接終止而不影響其他工作。

請求在任何像素解碼前就先占位，因此超載的服務立刻回 429。
頁面與找到的內容都不記錄。
"""
import asyncio
import base64
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, Literal, Protocol, TypedDict

import redaction
from aigw import completions, document, errors, upload
from aigw.images import media_type
from aigw.memory import MB, memory_pressure_level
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
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError

import jobs

MODEL = "redact"


settings = load(Redact)
# worker 持有頁面時要等 OCR 服務，所以數量比核心數需要的多
WORKERS = settings.redact_workers or min(4, max(1, performance_cores() // 2))
QUEUE = settings.redact_queue
JOB_TIMEOUT = settings.redact_job_timeout
# 單一 worker 超過多少 MB 就替換；0 表示不限
MEMORY = settings.redact_max_memory_mb
MAX_BODY = settings.redact_max_body_mb * MB

class Runner(Protocol):
    """服務對其 worker 程序池的需求：aigw.queueing.WorkerPool 就是一種。"""

    async def run(self, function: Callable[[jobs.Job], jobs.Answer], payload: jobs.Job, *,
                  wanted: Callable[[], Awaitable[bool]] | None = None,
                  tenant: str = "default", priority: int = PRIORITY_NORMAL,
                  max_wait: float = 0) -> jobs.Answer: ...

    def state(self) -> str: ...

    async def close(self) -> None: ...


class Unstarted:
    """服務啟動前的 pool：沒有 worker，也不會有工作到它，因為 lane 到 `lifespan` 才開放。"""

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
# 佇列計算請求數；這個在讀取前計算它們的位元組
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
    stream_options: dict[str, Any] | None = None  # include_usage
    # 用 OpenAI SDK 時放在 extra_body
    entities: list[str] | None = None  # 要找的文字種類；省略：redaction.ENTITIES 全部；[]：不找
    visual: list[str] = []  # 非文字內容，取自 redaction.VISUAL
    ocr_model: Literal["pp-ocr", "hybrid-ocr", "apple-vision"] = "pp-ocr"
    mask_review: bool = False  # hybrid-ocr：把它標記待覆核的每一行塗掉
    pad: int = 4  # 每個框四周加的像素，0 到 64
    fill: str = "black"  # 框怎麼抹：redaction.FILLS，或 #RRGGBB
    dpi: int | None = None  # 僅 PDF：頁面渲染解析度，72 到 300
    dry_run: bool = False  # 只找：回應中沒有影像


class RedactRequest(BaseModel):
    """POST /v1/redact：chat 請求的欄位，頁面或 PDF 放在 `file`。"""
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
    """主體，讀到大小上限為止。"""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        # 超過上限後繼續讀並丟棄：提早回應只會讓呼叫端看到 broken pipe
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
    """在大小限制內讀取主體，再於事件迴圈之外解析。"""
    body = await read_body(request, place)
    try:
        return await asyncio.to_thread(kind.model_validate_json, body)
    except ValidationError as error:
        raise invalid_fields(error) from error


def plan_of(body: ChatRequest) -> jobs.Job:
    """請求所要求的工作，或指出問題的 HTTP 錯誤。"""
    urls = [
        url for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
        if isinstance(url := part.image_url.get("url") if isinstance(part.image_url, dict) else part.image_url, str)
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"exactly one image or PDF per request, got {len(urls)}")
    entities = redaction.ENTITIES if body.entities is None else tuple(dict.fromkeys(body.entities))
    reason = redaction.refused(entities, body.visual, body.ocr_model, body.mask_review, body.pad, body.fill, body.dpi)
    if reason:
        raise HTTPException(400, reason)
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
    """OpenAI 的錯誤格式：閘道只傳遞錯誤中的這一部分。"""
    body, sent = errors.answer(status, message, headers)
    return JSONResponse(body, status_code=status, headers=sent)


@app.exception_handler(HTTPException)
def http_error(_: Request, error: HTTPException) -> JSONResponse:
    return error_response(error.status_code, error.detail, error.headers)


@app.exception_handler(RequestValidationError)
def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
    first = error.errors()[0]
    return error_response(422, f"{'.'.join(str(part) for part in first['loc'][1:])}: {first['msg']}")


@app.exception_handler(Rejected)
def rejected(_: Request, error: Rejected) -> JSONResponse:
    return error_response(error.status, error.message)


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded) -> JSONResponse:
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(WorkerFailed)
def worker_failed(_: Request, error: WorkerFailed) -> JSONResponse:
    return error_response(503, str(error))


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
            "bodies": bodies.stats(), "memory_pressure": memory_pressure_level(), "ocr": jobs.OCR_URL}
    return JSONResponse(body, status_code=503 if pool == "failed" else 200)


@app.get("/v1/models")
def list_models() -> dict[str, Any]:
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "local"}]}


@app.post("/v1/chat/completions", response_model=None)
async def chat_completions(request: Request) -> dict[str, Any] | StreamingResponse:
    async with bodies.admit(request) as place:
        body = await read_request(request, place, ChatRequest)
        reply = await answer(body, request)
    if body.stream:
        return StreamingResponse(completions.events(reply, body.stream_options),
                                 media_type=completions.STREAM_TYPE, headers=completions.STREAM_HEADERS)
    return reply


@app.post("/v1/redact")
async def redact_document(request: Request) -> dict[str, Any]:
    """和 chat 端點做同樣的工作，以 document.v1 物件回應，而不是訊息中的字串。"""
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
    job = replace(plan_of(body), priority=request.headers.get("x-priority", ""))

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
    # 一份 JSON 文件：塗過的影像（data URI），以及塗了什麼
    return completions.completion(MODEL, json.dumps(result))
