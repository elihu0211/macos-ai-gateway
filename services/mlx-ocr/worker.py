"""MLX VLM OCR service with OpenAI-compatible interface: model `paddleocr-vl`.

Runs mlx-community/PaddleOCR-VL-1.8-bf16 natively on Apple Silicon unified memory via mlx-vlm.
Listens on loopback only; inputs and OCR outputs are never logged.
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, cast

from aigw.images import FORMATS, NAMES
from aigw.memory import MB
from aigw.queueing import Bodies, Lane, Overloaded, Rejected
from aigw.settings import MlxOcr, load
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel

MODEL = "paddleocr-vl"
ROOT = Path(__file__).resolve().parents[2]
settings = load(MlxOcr)
MODEL_DIR = settings.mlx_ocr_model_dir or (ROOT / "models" / "paddleocr-vl-1.8-bf16")
MAX_PIXELS = settings.mlx_ocr_max_megapixels * 1_000_000
MAX_BODY = settings.mlx_ocr_max_body_mb * MB
MAX_TOKENS = settings.mlx_ocr_max_tokens

lane = Lane(1, settings.mlx_ocr_queue)
bodies = Bodies(MAX_BODY, settings.mlx_ocr_body_budget_mb * MB)
_gpu_lock = asyncio.Lock()
_loaded_state: dict[str, Any] = {}

app = FastAPI(title="mlx-ocr-service")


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
    max_tokens: int | None = None


class OcrRequest(BaseModel):
    model: str = MODEL
    document: dict[str, Any] | None = None
    task: str = "markdown"
    max_tokens: int | None = None


def weights_present() -> bool:
    return (MODEL_DIR / "config.json").is_file()


def _decode_data_uri(source: str) -> Image.Image:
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
        return ImageOps.exif_transpose(image).convert("RGB")
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error


def _extract_image_url(body: ChatRequest) -> str:
    for msg in body.messages:
        if isinstance(msg.content, list):
            for part in msg.content:
                if part.type == "image_url" and part.image_url:
                    return part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
    raise HTTPException(400, "exactly one image per request is required")


def _prompt_for_task(task: str) -> str:
    if task == "table":
        return "Table Recognition:"
    return "OCR:"


def _ensure_loaded() -> tuple[Any, Any, Any]:
    if "model" not in _loaded_state:
        if not weights_present():
            raise HTTPException(503, f"model weights missing at {MODEL_DIR}; run services/mlx-ocr/fetch.sh")
        from mlx_vlm import load as mlx_load
        from mlx_vlm.utils import load_config

        model, processor = mlx_load(str(MODEL_DIR))
        config = load_config(str(MODEL_DIR))
        _loaded_state["model"] = model
        _loaded_state["processor"] = processor
        _loaded_state["config"] = config
    return _loaded_state["model"], _loaded_state["processor"], _loaded_state["config"]


def _run_mlx(image: Image.Image, prompt_text: str, max_tokens: int) -> str:
    from mlx_vlm import generate
    from mlx_vlm.prompt_utils import apply_chat_template

    model, processor, config = _ensure_loaded()
    prompt = cast(str, apply_chat_template(processor, config, prompt_text, num_images=1))
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        image.save(tmp_path, format="PNG")
        out = generate(model, processor, prompt, [tmp_path], max_tokens=max_tokens, temperature=0.0, verbose=False)
        return out.text if hasattr(out, "text") else str(out)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "model": MODEL,
        "loaded": "model" in _loaded_state,
        "weights_present": weights_present(),
        "lane": lane.stats(),
    }


async def _infer(image: Image.Image, task: str, max_tokens: int | None) -> tuple[str, float]:
    limit = min(max_tokens or MAX_TOKENS, MAX_TOKENS)
    prompt_text = _prompt_for_task(task)
    try:
        with lane.admit():
            started = time.perf_counter()
            async with _gpu_lock:
                text = await asyncio.to_thread(_run_mlx, image, prompt_text, limit)
            elapsed = time.perf_counter() - started
            lane.record(elapsed)
    except Overloaded as error:
        raise HTTPException(429, str(error)) from error
    return text, round(elapsed, 3)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, f"request body larger than {settings.mlx_ocr_max_body_mb} MB")
    body = ChatRequest.model_validate_json(raw)
    name = body.model.removeprefix("openai/")
    if name != MODEL:
        raise HTTPException(404, f"unknown model {body.model}; available: {MODEL}")
    if body.stream:
        raise HTTPException(400, "stream is not supported; set stream=false")
    if not weights_present():
        raise HTTPException(503, f"model weights missing at {MODEL_DIR}; run services/mlx-ocr/fetch.sh")
    try:
        image = _decode_data_uri(_extract_image_url(body))
    except Rejected as error:
        raise HTTPException(error.status, error.message) from error
    text, seconds = await _infer(image, body.task, body.max_tokens)
    return JSONResponse(
        {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "engine": MODEL,
            "seconds": seconds,
        }
    )


@app.post("/v1/ocr")
async def ocr_endpoint(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, f"request body larger than {settings.mlx_ocr_max_body_mb} MB")
    body = OcrRequest.model_validate_json(raw)
    name = body.model.removeprefix("mistral/").removeprefix("openai/")
    if name != MODEL:
        raise HTTPException(404, f"unknown model {body.model}; available: {MODEL}")
    if not weights_present():
        raise HTTPException(503, f"model weights missing at {MODEL_DIR}; run services/mlx-ocr/fetch.sh")
    doc = body.document or {}
    source = doc.get("image_url") or doc.get("document_url")
    if not isinstance(source, str):
        raise HTTPException(400, "document.image_url or document.document_url must be a data URI string")
    try:
        image = _decode_data_uri(source)
    except Rejected as error:
        raise HTTPException(error.status, error.message) from error
    text, seconds = await _infer(image, body.task, body.max_tokens)
    return JSONResponse(
        {
            "pages": [{"index": 0, "markdown": text}],
            "model": MODEL,
            "seconds": seconds,
        }
    )
