"""OCR service with an OpenAI-compatible interface: apple-vision, pp-ocr, hybrid-ocr, sikadeer-ocr.

This process only speaks HTTP, queues and arbitrates. Three pools of worker processes do the reading,
so that quick work never waits behind slow work:

  fast  Apple Vision and PP-OCRv6
  dual  PP-OCRv6 + SikaDeer-Flash-OCR on every line
  full  the whole SikaDeer-OCR: disputed lines of hybrid-ocr, and whole pages for sikadeer-ocr

A request takes its place before any pixel is decoded, so an overloaded service answers 429 at once
instead of doing work it will throw away.
"""
import asyncio
import json
import os
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

import jobs
import vision
from aigw.queueing import Abandoned, Lane, Overloaded, Rejected, WorkerFailed, WorkerPool
from pipeline.arbiter import apply_third_readings, finalise


def setting(name, default):
    return int(os.environ.get(name) or default)


def performance_cores():
    try:
        out = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True, check=True)
        return int(out.stdout)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return os.cpu_count() or 4


config = jobs.config
CORES = performance_cores()
MODELS = ("apple-vision", "pp-ocr", "hybrid-ocr", "sikadeer-ocr")
# processes per pool, and jobs that may wait for each
WORKERS = {
    "fast": config.cpu.fast_workers or min(8, max(1, CORES // 2)),
    "dual": config.cpu.dual_workers or max(1, CORES // 4),
    "full": 1,  # one copy of the large model; line crops of waiting requests are merged into its calls
}
QUEUES = {"fast": setting("OCR_QUEUE_FAST", 64), "dual": setting("OCR_QUEUE_DUAL", 32), "full": setting("OCR_QUEUE_FULL", 16)}
# disputed line crops from waiting requests merged into one job of the full pool; 0 turns merging off
BATCH_LINES = setting("OCR_BATCH_LINES", 32)
JOB_TIMEOUT = setting("OCR_JOB_TIMEOUT", 300)
MAX_BODY = setting("OCR_MAX_BODY_MB", 32) * 1024 * 1024

state = {}


async def submit(pool, function, payload, request, batch=False):
    """Queue a job; it is dropped unrun if the caller disconnects while it waits."""
    async def wanted():
        return not await request.is_disconnected()

    return await state["pools"][pool].run(function, payload, batch=batch, wanted=wanted)


def require(*models):
    for name in models:
        if not jobs.present(name):
            where = {"ppocr": config.models.ppocr, "flash": config.models.sikadeer, "full": config.models.sikadeer_full}[name]
            raise HTTPException(503, f"model files missing in {where}; see scripts/setup.sh")


async def run_fast(function, url, request):
    with state["lanes"]["fast"].admit():
        return await submit("fast", function, url, request)


async def run_full(url, task, request):
    require("full")
    with state["lanes"]["full"].admit():
        return await submit("full", jobs.read_page, (url, task), request)


async def run_hybrid(url, request):
    """Both CTC readers on every line; the disputed lines then go to the decoder of the full model."""
    require("ppocr", "flash")
    with state["lanes"]["dual"].admit():
        size, result, crops = await submit("dual", jobs.first_pass, url, request)
    escalated = 0
    if crops and config.full.escalate and jobs.present("full"):
        try:
            with state["lanes"]["full"].admit():
                readings = await submit("full", jobs.read_disputed, crops, request, batch=True)
        except (Overloaded, WorkerFailed):
            pass  # the dual read is complete on its own: the disputed lines simply stay marked
        else:
            escalated = len(readings)
            result = apply_third_readings(result, readings)
    result = finalise(result)
    result["escalated"] = escalated
    return size, result


class Part(BaseModel):
    type: str
    text: str | None = None
    image_url: dict | str | None = None


class Message(BaseModel):
    role: str
    content: str | list[Part] | None = None


class ResponseFormat(BaseModel):
    type: Literal["text", "json_object"] = "text"


class ChatRequest(BaseModel):
    model: str
    messages: list[Message]
    stream: bool = False
    response_format: ResponseFormat | None = None
    # markdown, json and kv need layout or field extraction: they go to the full model
    task: Literal["text", "markdown", "json", "kv"] = "text"


async def read_request(request: Request) -> ChatRequest:
    """Read the body with a size limit, then parse it off the event loop."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        # past the limit, keep reading and discard: answering early only shows the caller a broken pipe
        if size <= MAX_BODY:
            chunks.append(chunk)
        else:
            chunks.clear()
    if size > MAX_BODY:
        raise HTTPException(413, f"request body larger than {MAX_BODY // 1024 // 1024} MB")
    try:
        return await asyncio.to_thread(ChatRequest.model_validate_json, b"".join(chunks))
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise HTTPException(422, f"{where}: {first['msg']}") from error


@asynccontextmanager
async def lifespan(_: FastAPI):
    state["lanes"] = {name: Lane(WORKERS[name], QUEUES[name]) for name in WORKERS}
    warm = {"fast": jobs.warm_fast, "dual": jobs.warm_dual, "full": jobs.warm_full if jobs.present("full") else None}
    state["pools"] = {
        name: WorkerPool(WORKERS[name], warm[name], BATCH_LINES if name == "full" else 0, JOB_TIMEOUT,
                         record=state["lanes"][name].record)
        for name in WORKERS
    }
    yield
    for pool in state["pools"].values():
        await pool.close()


app = FastAPI(title="ocr-service", lifespan=lifespan)


def error_response(status, message, headers=None):
    """OpenAI error shape: it is the only part of an error the gateway passes on."""
    kind = "invalid_request_error" if status < 500 else "server_error"
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=status, headers=headers)


@app.exception_handler(HTTPException)
def http_error(_: Request, error: HTTPException):
    return error_response(error.status_code, error.detail, error.headers)


@app.exception_handler(Rejected)
def rejected(_: Request, error: Rejected):
    return error_response(error.status, error.message)


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded):
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(WorkerFailed)
def worker_failed(_: Request, error: WorkerFailed):
    return error_response(503, str(error), {"Retry-After": "5"})


@app.exception_handler(Abandoned)
def abandoned(_: Request, __: Abandoned):
    return error_response(499, "client closed the request")


@app.get("/health")
async def health():
    pools = {name: pool.state() for name, pool in state["pools"].items()}
    failed = "failed" in pools.values()
    body = {"status": "failed" if failed else "ok", **pools,
            "lanes": {name: lane.stats() for name, lane in state["lanes"].items()},
            "merged_jobs": state["pools"]["full"].merged}
    return JSONResponse(body, status_code=503 if failed else 200)


@app.get("/v1/models")
def list_models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await read_request(request)
    name = body.model.removeprefix("openai/")
    if name not in MODELS:
        raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
    if body.stream:
        raise HTTPException(400, "stream is not supported; set stream=false")
    urls = [
        part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
        for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"exactly one image per request, got {len(urls)}")

    started = time.perf_counter()
    if body.task != "text" and name not in ("hybrid-ocr", "sikadeer-ocr"):
        raise HTTPException(400, f"{name} only reads text; use hybrid-ocr or sikadeer-ocr for task {body.task}")
    if name == "apple-vision":
        (width, height), result = await run_fast(vision.recognise, urls[0], request)
    elif name == "pp-ocr":
        require("ppocr")
        (width, height), result = await run_fast(jobs.pp_ocr, urls[0], request)
    elif name == "sikadeer-ocr" or body.task != "text":
        (width, height), result = await run_full(urls[0], body.task, request)
    else:
        (width, height), result = await run_hybrid(urls[0], request)
    result.update(engine=name, width=width, height=height, seconds=round(time.perf_counter() - started, 3))

    wants_json = body.response_format and body.response_format.type == "json_object"
    content = json.dumps(result, ensure_ascii=False) if wants_json else result["text"]
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": name,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "length" if result.get("stop") in ("cap", "loop") else "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
