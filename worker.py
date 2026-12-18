"""OpenAI 相容的本機 OCR worker：apple-vision、sikadeer-ocr、hybrid-ocr。"""
import base64
import binascii
import io
import json
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import numpy as np
import objc
import torch
import Vision
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from Foundation import NSData
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read, mark, read_lines

MODEL_DIR = os.environ.get("SIKADEER_MODEL_DIR", "models/sikadeer-ocr")
LANGUAGES = os.environ.get("OCR_LANGUAGES", "zh-Hant,en-US").split(",")
MODELS = ("apple-vision", "sikadeer-ocr", "hybrid-ocr")
CROP_PAD = 0.18
ROW_GAP = 0.6

log = logging.getLogger("uvicorn.error")
gpu_lock = threading.Lock()
sikadeer = {}


def get_sikadeer():
    """呼叫端須持有 gpu_lock。第一次用到才載入，apple-vision 不佔模型記憶體。"""
    if not sikadeer:
        if not os.path.isdir(MODEL_DIR):
            raise HTTPException(503, f"找不到模型資料夾 {MODEL_DIR}，請先下載 SikaDeer-OCR")
        device = "mps" if torch.backends.mps.is_available() else "cpu"
        sikadeer["model"], sikadeer["charset"] = load(MODEL_DIR, device=device)
        log.info("SikaDeer-OCR loaded on %s", device)
    return sikadeer["model"], sikadeer["charset"]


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


def run_sikadeer(image, task):
    pixels = np.array(image)
    with gpu_lock:
        model, charset = get_sikadeer()
        if task == "text":
            # 不用 read() 的 text 模式：它對白底影像會加跑逐行複查，字距大的手寫行被拆成單字，讀出不相干的內容。
            text, info = llm_read(model, [pixels], "text")[0]
            return {"text": text, "stop": info["stop"]}
        result = read(model, charset, pixels, task=task)
    output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
    if "status" in result:
        output["status"] = result["status"]
    return output


def run_hybrid(image):
    """Apple Vision 只負責找行的位置；文字一律由 SikaDeer-OCR 在原解析度的裁切上重讀。"""
    lines = merge_rows(vision_lines(image))
    if not lines:
        return {**run_sikadeer(image, "text"), "fallback": "whole-image"}
    width, height = image.size
    pixels = np.array(image)
    crops, vertical = [], []
    for line in lines:
        x0, y0, x1, y1 = line["bbox"]
        pad = int(min(x1 - x0, y1 - y0) * CROP_PAD)
        crops.append(pixels[max(0, y0 - pad):min(height, y1 + pad), max(0, x0 - pad):min(width, x1 + pad)])
        vertical.append(is_column(line))
    with gpu_lock:
        model, charset = get_sikadeer()
        readings = read_lines(model, crops, vertical, charset)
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
    yield


app = FastAPI(title="local-ocr-worker", lifespan=lifespan)


@app.exception_handler(HTTPException)
def openai_error(_: Request, error: HTTPException):
    """LiteLLM 只轉出 OpenAI 格式的 error.message，FastAPI 預設的 detail 會被丟掉。"""
    kind = "invalid_request_error" if error.status_code < 500 else "server_error"
    return JSONResponse({"error": {"message": error.detail, "type": kind}}, status_code=error.status_code)


@app.exception_handler(RequestValidationError)
def openai_validation_error(request: Request, error: RequestValidationError):
    first = error.errors()[0]
    where = ".".join(str(p) for p in first["loc"][1:])
    return openai_error(request, HTTPException(422, f"{where}: {first['msg']}"))


@app.get("/v1/models")
def list_models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


@app.post("/v1/chat/completions")
def chat_completions(body: ChatRequest):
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
    image = decode_image(urls[0])

    started = time.perf_counter()
    if name == "apple-vision":
        result = run_apple_vision(image)
    elif name == "sikadeer-ocr":
        result = run_sikadeer(image, body.task)
    else:
        result = run_hybrid(image)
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
