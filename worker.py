"""OpenAI 相容的本機 OCR worker：apple-vision、sikadeer-ocr、hybrid-ocr。"""
import asyncio
import base64
import binascii
import io
import json
import logging
import multiprocessing
import os
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager
from typing import Literal

import numpy as np
import objc
import Vision
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from Foundation import NSData
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel
from sikadeer_ocr.infer import mark

import engine

LANGUAGES = os.environ.get("OCR_LANGUAGES", "zh-Hant,en-US").split(",")
MODELS = ("apple-vision", "sikadeer-ocr", "hybrid-ocr")
CROP_PAD = 0.18
ROW_GAP = 0.6
# 模型程序數（各載一份模型），以及全部在忙時最多排幾件
WORKERS = int(os.environ.get("OCR_WORKERS", "1"))
QUEUE = int(os.environ.get("OCR_QUEUE", "32"))

log = logging.getLogger("uvicorn.error")
state = {"pool": None, "pending": 0}


def report_preload(future):
    if not future.cancelled() and future.exception():
        log.error("模型預載失敗：%s", future.exception())


def new_pool():
    pool = ProcessPoolExecutor(WORKERS, mp_context=multiprocessing.get_context("spawn"))
    if os.path.isdir(engine.MODEL_DIR):
        # 一開始就把模型載進每個程序，不讓第一批請求等
        for _ in range(WORKERS):
            pool.submit(engine.preload).add_done_callback(report_preload)
    return pool


async def infer(job, *args):
    """交給空閒的模型程序；都在忙就排隊，隊伍滿了回 429，讓呼叫端退避重試。"""
    if not os.path.isdir(engine.MODEL_DIR):
        raise HTTPException(503, f"找不到模型資料夾 {engine.MODEL_DIR}，請先下載 SikaDeer-OCR")
    if state["pending"] >= WORKERS + QUEUE:
        raise HTTPException(429, f"OCR 佇列已滿（{state['pending']} 件），請稍後重試", headers={"Retry-After": "5"})
    state["pending"] += 1
    pool = state["pool"]
    try:
        return await asyncio.wrap_future(pool.submit(job, *args))
    except BrokenProcessPool as error:
        # 模型程序被系統結束（例如記憶體不足）後整個 pool 不能再用，換一個新的
        if state["pool"] is pool:
            log.error("模型程序異常結束，重建 pool")
            state["pool"] = new_pool()
        raise HTTPException(503, "模型程序異常結束，已重建，請重試") from error
    finally:
        state["pending"] -= 1


def decode_image(url: str) -> Image.Image:
    """只收 data URI：不代抓遠端網址，避免被當成 SSRF 跳板。"""
    head, _, payload = url.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise HTTPException(400, "image_url 只接受 data:...;base64, 開頭的內嵌影像")
    try:
        image = Image.open(io.BytesIO(base64.b64decode(payload, validate=True)))
        return ImageOps.exif_transpose(image).convert("RGB")
    except (binascii.Error, UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise HTTPException(400, f"影像無法解碼：{error}") from error


def is_column(line):
    """直書的一欄：瘦高而且不只一個字。單一瘦字（如「倉」）的高寬比也會超過 1.5，不能只看框。"""
    x0, y0, x1, y1 = line["bbox"]
    return y1 - y0 > 1.5 * (x1 - x0) and len(line["text"]) > 1


def reading_order(lines):
    """直書（過半是直框）欄由右到左；橫書同一橫列由左到右，列與列由上到下。"""
    if sum(map(is_column, lines)) * 2 > len(lines):
        return sorted(lines, key=lambda l: -l["bbox"][0])
    rows = []
    for line in sorted(lines, key=lambda l: (l["bbox"][1] + l["bbox"][3]) / 2):
        center = (line["bbox"][1] + line["bbox"][3]) / 2
        if rows and rows[-1][0]["bbox"][1] <= center <= rows[-1][0]["bbox"][3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [line for row in rows for line in sorted(row, key=lambda l: l["bbox"][0])]


def vision_lines(image: Image.Image):
    """Apple Vision 辨識，回傳像素座標（左上原點）的行清單。"""
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    png = buffer.getvalue()
    width, height = image.size
    with objc.autorelease_pool():
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(LANGUAGES)
        request.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
            NSData.dataWithBytes_length_(png, len(png)), None
        )
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise HTTPException(500, f"Apple Vision 失敗：{error}")
        lines = []
        for observation in request.results() or []:
            best = observation.topCandidates_(1)[0]
            box = observation.boundingBox()
            x0 = max(0, int(box.origin.x * width))
            x1 = min(width, int((box.origin.x + box.size.width) * width) + 1)
            y0 = max(0, int((1 - box.origin.y - box.size.height) * height))
            y1 = min(height, int((1 - box.origin.y) * height) + 1)
            if x1 > x0 and y1 > y0:
                lines.append({"text": str(best.string()), "confidence": round(float(best.confidence()), 2),
                              "bbox": [x0, y0, x1, y1]})
    return reading_order(lines)


def merge_rows(lines):
    """Vision 常把同一行手寫字切成好幾框；水平相鄰的框併起來，再交給 SikaDeer-OCR 整行讀。"""
    merged = []
    for line in lines:
        if merged:
            a, b = merged[-1]["bbox"], line["bbox"]
            heights = (a[3] - a[1], b[3] - b[1])
            overlap = min(a[3], b[3]) - max(a[1], b[1])
            upright = not (is_column(merged[-1]) or is_column(line))
            if upright and b[0] >= a[0] and overlap > 0.5 * min(heights) and b[0] - a[2] < ROW_GAP * max(heights):
                merged[-1] = {"text": merged[-1]["text"] + line["text"],
                              "confidence": min(merged[-1]["confidence"], line["confidence"]),
                              "bbox": [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]}
                continue
        merged.append(line)
    return merged


def run_apple_vision(image):
    lines = vision_lines(image)
    return {"text": "\n".join(l["text"] for l in lines), "lines": lines}


async def run_sikadeer(image, task):
    return await infer(engine.read_image, np.array(image), task)


async def run_hybrid(image):
    """Apple Vision 只負責找行的位置；文字一律由 SikaDeer-OCR 在原解析度的裁切上重讀。"""
    lines = merge_rows(await run_in_threadpool(vision_lines, image))
    if not lines:
        return {**await run_sikadeer(image, "text"), "fallback": "whole-image"}
    width, height = image.size
    pixels = np.array(image)
    crops, vertical = [], []
    for line in lines:
        x0, y0, x1, y1 = line["bbox"]
        pad = int(min(x1 - x0, y1 - y0) * CROP_PAD)
        crops.append(pixels[max(0, y0 - pad):min(height, y1 + pad), max(0, x0 - pad):min(width, x1 + pad)])
        vertical.append(is_column(line))
    readings = await infer(engine.read_crops, crops, vertical)
    for line, reading in zip(lines, readings):
        line["vision_text"] = line["text"]
        line["text"] = reading["text"]
        line["marked"] = mark(reading["text"], reading["uncertain"])
        line["agreement"] = round(reading["agreement"], 3)
        line["stop"] = reading["stop"]
    stops = {l["stop"] for l in lines}
    stop = "loop" if "loop" in stops else "cap" if "cap" in stops else "eos"
    return {"text": "\n".join(l["marked"] for l in lines), "stop": stop, "lines": lines}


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


@asynccontextmanager
async def lifespan(_: FastAPI):
    vision_lines(Image.new("RGB", (64, 64), "white"))
    state["pool"] = new_pool()
    yield
    state["pool"].shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="local-ocr-worker", lifespan=lifespan)


@app.exception_handler(HTTPException)
def openai_error(_: Request, error: HTTPException):
    """LiteLLM 只轉出 OpenAI 格式的 error.message，FastAPI 預設的 detail 會被丟掉。"""
    kind = "invalid_request_error" if error.status_code < 500 else "server_error"
    return JSONResponse({"error": {"message": error.detail, "type": kind}},
                        status_code=error.status_code, headers=error.headers)


@app.exception_handler(RequestValidationError)
def openai_validation_error(request: Request, error: RequestValidationError):
    first = error.errors()[0]
    where = ".".join(str(p) for p in first["loc"][1:])
    return openai_error(request, HTTPException(422, f"{where}: {first['msg']}"))


@app.get("/health")
async def health():
    return {"workers": WORKERS, "queue": QUEUE, "pending": state["pending"]}


@app.get("/v1/models")
def list_models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


@app.post("/v1/chat/completions")
async def chat_completions(body: ChatRequest):
    name = body.model.removeprefix("openai/")
    if name not in MODELS:
        raise HTTPException(404, f"沒有這個模型：{body.model}；可用：{', '.join(MODELS)}")
    if body.stream:
        raise HTTPException(400, "不支援 stream，請設 stream=false")
    urls = [
        part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
        for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"每個請求要剛好一張影像，收到 {len(urls)} 張")
    image = await run_in_threadpool(decode_image, urls[0])

    started = time.perf_counter()
    if name == "apple-vision":
        result = await run_in_threadpool(run_apple_vision, image)
    elif name == "sikadeer-ocr":
        result = await run_sikadeer(image, body.task)
    else:
        result = await run_hybrid(image)
    result.update(engine=name, width=image.width, height=image.height,
                  seconds=round(time.perf_counter() - started, 3))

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
