"""OpenAI 相容介面的 MLX VLM OCR 服務：`paddleocr-vl` 與 `uzhi-ocr`。

透過 mlx-vlm，在 Apple Silicon 統一記憶體上原生執行 `mlx-community/PaddleOCR-VL-1.8-8bit` 與
`Uzhi-AI/Uzhi-OCR-Luma-3.1`。只監聽 loopback；輸入與輸出絕不記錄。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from aigw import completions, errors
from aigw.images import FORMATS, PILLOW_NAMES
from aigw.memory import MB, memory_pressure_level
from aigw.queueing import (
    PRIORITY_NORMAL,
    Abandoned,
    Bodies,
    FairLock,
    Lane,
    Overloaded,
    Place,
    Rejected,
    priority_from_headers,
    tenant_from_headers,
)
from aigw.settings import MlxOcr, load
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ValidationError

MODEL = "paddleocr-vl"
MODELS = ("paddleocr-vl", "uzhi-ocr")
ROOT = Path(__file__).resolve().parents[2]
settings = load(MlxOcr)
def _default_paddle_dir() -> Path:
    """優先使用 8-bit 權重，若本機尚未重新下載則平滑回退至既有 bf16 目錄。"""
    quantized = ROOT / "models" / "paddleocr-vl-1.8-8bit"
    legacy = ROOT / "models" / "paddleocr-vl-1.8-bf16"
    if (quantized / "config.json").is_file() or not (legacy / "config.json").is_file():
        return quantized
    return legacy


MODEL_DIRS: dict[str, Path] = {
    "paddleocr-vl": settings.mlx_ocr_model_dir or _default_paddle_dir(),
    "uzhi-ocr": settings.mlx_ocr_uzhi_model_dir or (ROOT / "models" / "uzhi-ocr-luma-3.1"),
}
MAX_PIXELS = settings.mlx_ocr_max_megapixels * 1_000_000
# paddleocr-vl 把更大的頁面縮到這個大小。它的 checkpoint 寫 1,003,520，在拍照的頁面上會漏掉文字；這個值
# 是 processor 本身的預設。在 55 頁 MDPBench 的橫排、直排與手寫頁面上，字元錯誤率從 17.8 降到 12.4 %。
# 每頁耗時為 2.3 倍，GPU 記憶體峰值多 0.1 GB（M4 Pro），因重複自身而撞到 MLX_OCR_MAX_TOKENS 的回答
# 更多（105 頁中 18 頁，原為 10 頁）。
PADDLE_MAX_PIXELS = 2_822_400
# 重複同一段到這麼長、這麼多次就是失控；每生成 LOOP_EVERY 個 token 查一次
LOOP_CHARS, LOOP_TIMES, LOOP_EVERY = 400, 8, 32
TASKS = ("text", "markdown", "table")
MAX_BODY = settings.mlx_ocr_max_body_mb * MB
MAX_TOKENS = settings.mlx_ocr_max_tokens

lane = Lane(1, settings.mlx_ocr_queue)
bodies = Bodies(MAX_BODY, settings.mlx_ocr_body_budget_mb * MB)
_gpu_lock = FairLock()
_loaded_state: dict[str, tuple[Any, Any, Any]] = {}

app = FastAPI(title="mlx-ocr-service")


def error_response(status: int, message: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    body, sent = errors.answer(status, message, headers)
    return JSONResponse(body, status_code=status, headers=sent)


@app.exception_handler(HTTPException)
def http_error(_: Request, error: HTTPException) -> JSONResponse:
    return error_response(error.status_code, error.detail, error.headers)


@app.exception_handler(ValidationError)
def invalid(_: Request, error: ValidationError) -> JSONResponse:
    first = error.errors()[0]
    place = ".".join(str(part) for part in first["loc"])  # 主體不是 JSON 時為空
    return error_response(422, f"{place}: {first['msg']}" if place else first["msg"])


@app.exception_handler(Rejected)
def rejected(_: Request, error: Rejected) -> JSONResponse:
    return error_response(error.status, error.message)


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded) -> JSONResponse:
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(Abandoned)
def abandoned(_: Request, __: Abandoned) -> JSONResponse:
    return error_response(499, "client closed the request")


@app.exception_handler(Exception)
def failed(_: Request, error: Exception) -> JSONResponse:
    return error_response(500, f"the page could not be read ({type(error).__name__})")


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
    task: str = "text"
    stream: bool = False
    stream_options: dict[str, Any] | None = None  # include_usage
    max_tokens: int | None = None


def weights_present(model_name: str = MODEL) -> bool:
    folder = MODEL_DIRS.get(model_name)
    return folder is not None and (folder / "config.json").is_file()


def _decode_data_uri(source: str) -> tuple[Image.Image, int]:
    """（影像, 它的檔案大小位元組數）"""
    head, _, payload = source.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise Rejected(400, "image_url must be an inline data:...;base64, URI")
    try:
        raw = base64.b64decode(payload, validate=True)
    except ValueError as error:
        raise Rejected(400, f"cannot decode image: {error}") from error
    try:
        image = Image.open(io.BytesIO(raw), formats=FORMATS)
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        return ImageOps.exif_transpose(image).convert("RGB"), len(raw)
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {PILLOW_NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error


def _extract_image_url(body: ChatRequest) -> str:
    for msg in body.messages:
        if isinstance(msg.content, list):
            for part in msg.content:
                if part.type == "image_url" and part.image_url:
                    return part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
    raise HTTPException(400, "exactly one image per request is required")


def _prompt_for_task(model_name: str, task: str) -> str:
    if model_name == "uzhi-ocr":
        if task in ("markdown", "table"):
            return "Parse the document into Markdown with all text and tables preserved in Traditional Chinese."
        return "Extract all text from this image accurately."
    if task == "table":
        return "Table Recognition:"
    return "OCR:"


def _ensure_loaded(model_name: str) -> tuple[Any, Any, Any]:
    if model_name not in _loaded_state:
        folder = MODEL_DIRS[model_name]
        if not weights_present(model_name):
            raise HTTPException(503, f"model weights missing at {folder}; run services/mlx-ocr/fetch.sh")
        from mlx_vlm import load as mlx_load
        from mlx_vlm.utils import load_config

        model, processor = mlx_load(str(folder))
        if model_name == "paddleocr-vl":
            processor.image_processor.max_pixels = PADDLE_MAX_PIXELS  # 不在資料夾中：fetch.sh 會檢查它的雜湊
        config = load_config(str(folder))
        _loaded_state[model_name] = (model, processor, config)
    return _loaded_state[model_name]


def _looping(text: str) -> bool:
    """回答的尾端是否一直重複同一段。長度與次數都要夠：表格裡的空格子與目次的點線也會重複，但沒有這麼長。
    在題庫存下的 2248 個回答上量過：判為重複的 44 個錯字率都超過 50 %，標準答案沒有一篇被判到。"""
    tail = text[-4000:]
    for period in range(1, min(300, len(tail) // LOOP_TIMES) + 1):
        span = max(LOOP_TIMES * period, LOOP_CHARS)
        if len(tail) >= span and tail[-span:-period] == tail[-span + period:]:
            return True
    return False


def _run_mlx(image: Image.Image, model_name: str, prompt_text: str, max_tokens: int,
             stop: threading.Event | None = None) -> tuple[str, bool]:
    """（文字, 是否在 max_tokens 停下而可能被截斷）。影像直接由記憶體傳入 mlx-vlm，不寫暫存檔。模型開始重複自己、超過時間
    或 `stop` 被設定時中止生成，不回傳半篇。"""
    from mlx_vlm import stream_generate
    from mlx_vlm.prompt_utils import apply_chat_template

    model, processor, config = _ensure_loaded(model_name)
    prompt = cast(str, apply_chat_template(processor, config, prompt_text, num_images=1))
    deadline = time.monotonic() + settings.mlx_ocr_job_timeout
    text, cut, pieces = "", False, stream_generate(model, processor, prompt, cast(Any, [image]), max_tokens=max_tokens,
                                                   temperature=0.0)
    with contextlib.closing(pieces):
        for count, piece in enumerate(pieces, 1):
            text += piece.text
            cut = piece.finish_reason == "length"
            if stop is not None and stop.is_set():
                raise Abandoned
            if time.monotonic() > deadline:
                raise Rejected(408, "the model did not finish this page in time")
            if count % LOOP_EVERY == 0 and _looping(text):
                raise Rejected(422, "the model could not read this page: its answer kept repeating")
    if _looping(text):
        raise Rejected(422, "the model could not read this page: its answer kept repeating")
    clean = getattr(processor, "clean_output", None)
    return cast(str, clean(text)) if callable(clean) else text, cut


@app.get("/health")
async def health() -> dict[str, Any]:
    models_status = {
        name: {"loaded": name in _loaded_state, "weights_present": weights_present(name)}
        for name in MODELS
    }
    return {
        "status": "ok",
        "model": MODEL,
        "models": models_status,
        "loaded": MODEL in _loaded_state,
        "weights_present": weights_present(MODEL),
        "memory_pressure": memory_pressure_level(),
        "lane": lane.stats(),
        "gpu_queue": _gpu_lock.stats(),
        "bodies": bodies.stats(),
    }


@app.get("/v1/models")
def list_models() -> dict[str, Any]:
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


async def _infer(
    image: Image.Image,
    model_name: str,
    task: str,
    max_tokens: int | None,
    *,
    request: Request,
    tenant: str = "default",
    priority: int = PRIORITY_NORMAL,
) -> tuple[str, bool, float]:
    limit = min(max_tokens or MAX_TOKENS, MAX_TOKENS)
    prompt_text = _prompt_for_task(model_name, task)
    with lane.admit():
        started = time.perf_counter()
        async with _gpu_lock.hold(tenant=tenant, priority=priority, max_wait=settings.mlx_ocr_queue_max_wait):
            if await request.is_disconnected():  # 等待中放棄了：GPU 留給下一個
                raise Abandoned
            stop = threading.Event()
            reading = asyncio.create_task(asyncio.to_thread(_run_mlx, image, model_name, prompt_text, limit, stop))
            try:
                while not (await asyncio.wait({reading}, timeout=0.5))[0]:
                    if await request.is_disconnected():  # 放棄的呼叫端不該繼續占著 GPU
                        stop.set()
            finally:
                stop.set()
                await asyncio.wait({reading})  # GPU 鎖要等生成真的停下才放
            text, cut = reading.result()
        elapsed = time.perf_counter() - started
        lane.record(elapsed)
    return text, cut, round(elapsed, 3)


async def _read_body(request: Request, place: Place) -> bytes:
    """串流讀取請求本文至上限，超過後繼續排空串流以免呼叫端看到 broken pipe。"""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size <= MAX_BODY:
            chunks.append(chunk)
        else:
            chunks.clear()
    if size > MAX_BODY:
        raise HTTPException(413, f"request body larger than {settings.mlx_ocr_max_body_mb} MB")
    place.size = size
    return b"".join(chunks)


@app.post("/v1/chat/completions", response_model=None)
async def chat_completions(request: Request) -> JSONResponse | StreamingResponse:
    async with bodies.admit(request) as place:
        raw = await _read_body(request, place)
        body = ChatRequest.model_validate_json(raw)
        name = body.model.removeprefix("openai/")
        if name not in MODELS:
            raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
        if not weights_present(name):
            raise HTTPException(503, f"model weights missing at {MODEL_DIRS[name]}; run services/mlx-ocr/fetch.sh")
        image, _ = _decode_data_uri(_extract_image_url(body))
        text, cut, seconds = await _infer(
            image,
            name,
            body.task,
            body.max_tokens,
            request=request,
            tenant=tenant_from_headers(request.headers),
            priority=priority_from_headers(request.headers),
        )
    reply = completions.completion(name, text, "length" if cut else "stop", engine=name, seconds=seconds)
    if body.stream:
        return StreamingResponse(completions.events(reply, body.stream_options),
                                 media_type=completions.STREAM_TYPE, headers=completions.STREAM_HEADERS)
    return JSONResponse(reply)
