"""MLX VLM OCR service with OpenAI-compatible interface: `paddleocr-vl` and `uzhi-ocr`.

Runs `mlx-community/PaddleOCR-VL-1.8-bf16` and `Uzhi-AI/Uzhi-OCR-Luma-3.1` natively on
Apple Silicon unified memory via mlx-vlm. Listens on loopback only; inputs and outputs are never logged.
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

from aigw.images import FORMATS, PILLOW_NAMES
from aigw.memory import MB, memory_pressure_level
from aigw.queueing import (
    PRIORITY_NORMAL,
    Bodies,
    FairLock,
    Lane,
    Overloaded,
    Rejected,
    priority_from_headers,
    tenant_from_headers,
)
from aigw.settings import MlxOcr, load
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel

MODEL = "paddleocr-vl"
MODELS = ("paddleocr-vl", "uzhi-ocr")
ROOT = Path(__file__).resolve().parents[2]
settings = load(MlxOcr)
MODEL_DIRS: dict[str, Path] = {
    "paddleocr-vl": settings.mlx_ocr_model_dir or (ROOT / "models" / "paddleocr-vl-1.8-bf16"),
    "uzhi-ocr": settings.mlx_ocr_uzhi_model_dir or (ROOT / "models" / "uzhi-ocr-luma-3.1"),
}
MAX_PIXELS = settings.mlx_ocr_max_megapixels * 1_000_000
MAX_BODY = settings.mlx_ocr_max_body_mb * MB
MAX_TOKENS = settings.mlx_ocr_max_tokens

lane = Lane(1, settings.mlx_ocr_queue)
bodies = Bodies(MAX_BODY, settings.mlx_ocr_body_budget_mb * MB)
_gpu_lock = FairLock()
_loaded_state: dict[str, tuple[Any, Any, Any]] = {}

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


def weights_present(model_name: str = MODEL) -> bool:
    folder = MODEL_DIRS.get(model_name)
    return folder is not None and (folder / "config.json").is_file()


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
        config = load_config(str(folder))
        _loaded_state[model_name] = (model, processor, config)
    return _loaded_state[model_name]


def _run_mlx(image: Image.Image, model_name: str, prompt_text: str, max_tokens: int) -> str:
    from mlx_vlm import generate
    from mlx_vlm.prompt_utils import apply_chat_template

    model, processor, config = _ensure_loaded(model_name)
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
    }


async def _infer(
    image: Image.Image,
    model_name: str,
    task: str,
    max_tokens: int | None,
    *,
    tenant: str = "default",
    priority: int = PRIORITY_NORMAL,
) -> tuple[str, float]:
    limit = min(max_tokens or MAX_TOKENS, MAX_TOKENS)
    prompt_text = _prompt_for_task(model_name, task)
    try:
        with lane.admit():
            started = time.perf_counter()
            async with _gpu_lock.hold(tenant=tenant, priority=priority, max_wait=settings.mlx_ocr_queue_max_wait):
                text = await asyncio.to_thread(_run_mlx, image, model_name, prompt_text, limit)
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
    if name not in MODELS:
        raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
    if body.stream:
        raise HTTPException(400, "stream is not supported; set stream=false")
    if not weights_present(name):
        raise HTTPException(503, f"model weights missing at {MODEL_DIRS[name]}; run services/mlx-ocr/fetch.sh")
    try:
        image = _decode_data_uri(_extract_image_url(body))
    except Rejected as error:
        raise HTTPException(error.status, error.message) from error
    text, seconds = await _infer(
        image,
        name,
        body.task,
        body.max_tokens,
        tenant=tenant_from_headers(request.headers),
        priority=priority_from_headers(request.headers),
    )
    return JSONResponse(
        {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": name,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "engine": name,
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
    if name not in MODELS:
        raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
    if not weights_present(name):
        raise HTTPException(503, f"model weights missing at {MODEL_DIRS[name]}; run services/mlx-ocr/fetch.sh")
    doc = body.document or {}
    source = doc.get("image_url") or doc.get("document_url")
    if not isinstance(source, str):
        raise HTTPException(400, "document.image_url or document.document_url must be a data URI string")
    try:
        image = _decode_data_uri(source)
    except Rejected as error:
        raise HTTPException(error.status, error.message) from error
    text, seconds = await _infer(
        image,
        name,
        body.task,
        body.max_tokens,
        tenant=tenant_from_headers(request.headers),
        priority=priority_from_headers(request.headers),
    )
    return JSONResponse(
        {
            "pages": [{"index": 0, "markdown": text}],
            "model": name,
            "seconds": seconds,
        }
    )
