"""OCR service with an OpenAI-compatible interface: apple-vision, sikadeer-ocr, hybrid-ocr.

This process only speaks HTTP and queues. Apple Vision and SikaDeer-OCR each run in their own pool
of processes, so fast and slow work do not wait for each other. A request takes its places before any
pixel is decoded, so an overloaded service answers 429 at once instead of doing work it will throw away.
"""
import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sikadeer_ocr.infer import mark

import engine
import vision
from aigw.queueing import Abandoned, Lane, Overloaded, Rejected, WorkerFailed, WorkerPool


def setting(name, default):
    return int(os.environ.get(name) or default)


MODELS = ("apple-vision", "sikadeer-ocr", "hybrid-ocr")
# model processes (one copy of the model each) and jobs that may wait for them
WORKERS = setting("OCR_WORKERS", 1)
QUEUE = setting("OCR_QUEUE", 32)
# Apple Vision processes (about 0.5 GB each) and jobs that may wait for them
VISION_WORKERS = setting("OCR_VISION_WORKERS", 2)
VISION_QUEUE = setting("OCR_VISION_QUEUE", 64)
# line crops from waiting hybrid-ocr requests merged into one model call; 0 turns merging off
BATCH_LINES = setting("OCR_BATCH_LINES", 32)
JOB_TIMEOUT = setting("OCR_JOB_TIMEOUT", 300)
MAX_BODY = setting("OCR_MAX_BODY_MB", 32) * 1024 * 1024

state = {}


async def submit(pool, function, payload, request, batch=False):
    """Queue a job; it is dropped unrun if the caller disconnects while it waits."""
    async def wanted():
        return not await request.is_disconnected()

    return await state[pool].run(function, payload, batch=batch, wanted=wanted)


async def read_page(function, payload, request, batch=False):
    if not os.path.isdir(engine.MODEL_DIR):
        raise HTTPException(503, f"model weights not found in {engine.MODEL_DIR}")
    return await submit("model_pool", function, payload, request, batch)


async def run_apple_vision(url, request):
    with state["vision"].admit():
        return await submit("vision_pool", vision.recognise, url, request)


async def run_sikadeer(url, request, task):
    with state["model"].admit():
        size, pixels = await asyncio.to_thread(vision.load_page, url)
        return size, await read_page(engine.read_image, (pixels, task), request)


async def run_hybrid(url, request):
    """Apple Vision only finds where the lines are; SikaDeer-OCR re-reads each at full resolution."""
    with state["model"].admit():
        with state["vision"].admit():
            size, lines, crops, page = await submit("vision_pool", vision.find_lines, url, request)
        if not lines:
            result = await read_page(engine.read_image, (page, "text"), request)
            return size, {**result, "fallback": "whole-image"}
        readings = await read_page(engine.read_crops, crops, request, batch=True)
    for line, reading in zip(lines, readings):
        line["vision_text"] = line["text"]
        line["text"] = reading["text"]
        line["marked"] = mark(reading["text"], reading["uncertain"])
        line["agreement"] = round(reading["agreement"], 3)
        line["stop"] = reading["stop"]
    stops = {l["stop"] for l in lines}
    stop = "loop" if "loop" in stops else "cap" if "cap" in stops else "eos"
    return size, {"text": "\n".join(l["marked"] for l in lines), "stop": stop, "lines": lines}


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
    present = os.path.isdir(engine.MODEL_DIR)
    state["vision"] = Lane(VISION_WORKERS, VISION_QUEUE)
    state["model"] = Lane(WORKERS, QUEUE)
    state["vision_pool"] = WorkerPool(VISION_WORKERS, vision.warm, timeout=JOB_TIMEOUT, record=state["vision"].record)
    state["model_pool"] = WorkerPool(WORKERS, engine.preload if present else None, BATCH_LINES, JOB_TIMEOUT,
                                     record=state["model"].record)
    yield
    await state["vision_pool"].close()
    await state["model_pool"].close()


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
    pools = {"vision": state["vision_pool"].state(), "model": state["model_pool"].state()}
    failed = "failed" in pools.values()
    body = {"status": "failed" if failed else "ok", **pools,
            "lanes": {"vision": state["vision"].stats(), "model": state["model"].stats()},
            "merged_jobs": state["model_pool"].merged}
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
    if name == "apple-vision":
        (width, height), result = await run_apple_vision(urls[0], request)
    elif name == "sikadeer-ocr":
        (width, height), result = await run_sikadeer(urls[0], request, body.task)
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
