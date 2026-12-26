"""OCR service with an OpenAI-compatible interface: apple-vision, pp-ocr, hybrid-ocr, sikadeer-ocr.

This process only speaks HTTP, queues and arbitrates. Three pools of worker processes do the reading,
so that quick work never waits behind slow work:

  fast  Apple Vision, PP-OCRv6, and the layout and table models of markdown and json
  dual  PP-OCRv6 + SikaDeer-Flash-OCR on every line
  full  the whole SikaDeer-OCR: disputed lines of hybrid-ocr, and whole pages for sikadeer-ocr

A request takes its place before any pixel is decoded, so an overloaded service answers 429 at once
instead of doing work it will throw away.

The documents API (documents/) reads whole files in the background through the same pools. Its pages
wait for a free place instead of being rejected, so they never push a caller out of a queue.
"""
import asyncio
import base64
import io
import json
import os
import re
import tempfile
import time
import unicodedata
import urllib.request
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from pydantic_core import PydanticCustomError

import jobs
import mistral
from aigw import document, errors, upload
from aigw.images import media_type
from aigw.memory import MB, memory_pressure_level
from aigw.queueing import (
    PRIORITY_LOW,
    Abandoned,
    Bodies,
    Cores,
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
from aigw.settings import Ocr, load, memory_gb, performance_cores
from annotation import Annotation
from documents import api as documents_api
from documents.identity import Gateway
from documents.records import Signer
from documents.render import MAX_SELECTION, PageRef, select_pages
from documents.results import to_check
from documents.scheduler import Scheduler
from documents.store import Store
from pipeline.arbiter import apply_third_readings, finalise
from pipeline.chars import attach
from pipeline.inference import InferenceProcess
from pipeline.preprocess.native import native_stats
from pipeline.router import should_escalate_to_vlm
import numpy as np
from recognizers.base import ReadOptions


settings = load(Ocr)
config = jobs.config
MODELS = ("apple-vision", "pp-ocr", "hybrid-ocr", "sikadeer-ocr", "auto-ocr")
_route_stats: dict[str, int] = {"fast_ok": 0, "escalated": 0, "fallback": 0}
CORES = performance_cores()
# Cores one job counts for. Each of these pools has processes for the whole machine and shares it with the other.
COST = {"fast": 2, "dual": 4}
# With GPU inference on, det, reader A and reader B run on the GPU, so each dual worker needs fewer CPU cores.
COST_GPU = {"fast": 2, "dual": 3}


def full_processes(memory):
    """Number of full SikaDeer-OCR processes: 2 on >= 48 GB Macs, 1 otherwise."""
    return 2 if memory >= 48 else 1


def processes(pool, cores, memory, coreml, full_workers=1):
    """As many processes as it takes to fill the cores, or fewer: 8 GB of memory are for the first full model and the
    other programs, 9 GB for the inference process with GPU on, 5 GB per extra full worker, and a page may take 3 GB
    (docs/en/architecture.md, "Memory")."""
    pool_cost = (COST_GPU if coreml else COST)[pool]
    budget = (memory - 8 - (9 if coreml else 0) - 5 * max(0, full_workers - 1)) // 3
    return max(1, min(cores // pool_cost, budget))


def cost(pool, workers, cores, coreml=False):
    """Less than COST where the settings ask for more processes than that lets work at the same time."""
    pool_cost = (COST_GPU if coreml else COST)[pool]
    return max(1, min(pool_cost, cores // workers))


MAX_STAMP_FIELDS, MAX_STAMP_LABEL = 50, 100  # each one is compared with every line and cell of a page

# processes per pool, and jobs that may wait for each
_FULL_WORKERS = config.cpu.full_workers or full_processes(memory_gb())
WORKERS = {
    "fast": config.cpu.fast_workers or processes("fast", CORES, memory_gb(), config.coreml.enabled, _FULL_WORKERS),
    "dual": config.cpu.dual_workers or processes("dual", CORES, memory_gb(), config.coreml.enabled, _FULL_WORKERS),
    "full": _FULL_WORKERS,
}
QUEUES = {"fast": settings.ocr_queue_fast, "dual": settings.ocr_queue_dual, "full": settings.ocr_queue_full}
# disputed line crops from waiting requests merged into one job of the full pool; 0 turns merging off
BATCH_LINES = settings.ocr_batch_lines
JOB_TIMEOUT = settings.ocr_job_timeout
# For the worker processes, which inherit it. malloc keeps large blocks that were freed for reuse, and macOS counts them as
# used by the process: one that needs 0.7 GB between ordinary pages took up to 3.5 GB, and 6.4 GB after a page with a
# large picture. Without that cache a page takes about 2 to 3 % more CPU time, and an image of a few lines about 5 %
# (measured on macOS 27.3).
os.environ.setdefault("MallocLargeCache", "0")


def memory_limits(chosen):
    """MB one process of each pool may take, its models included, before it is replaced; 0 is no limit.

    Above what the largest page allowed takes, 2.7 GB for fast and 2.9 GB for dual, and at least twice the peak of
    full (docs/en/architecture.md, "Memory"). CoreML does not change it: the GPU sessions are in the inference process,
    which builds fixed shapes only and has no limit."""
    fast, dual = chosen.ocr_fast_max_memory_mb, chosen.ocr_dual_max_memory_mb
    return {"fast": 4096 if fast is None else fast, "dual": 5120 if dual is None else dual,
            "full": chosen.ocr_full_max_memory_mb}


MEMORY = memory_limits(settings)
MAX_BODY = settings.ocr_max_body_mb * MB
MAX_DOCUMENT = settings.documents_max_mb * MB

# a list of the characters one locale does not write is a few thousand
MAX_BANNED = 20000

state = {}
# the queues count requests; this counts their bytes, before they are read
bodies = Bodies(MAX_BODY, settings.ocr_body_budget_mb * MB)


async def submit(pool, function, payload, request, batch=False):
    """Queue a job; it is dropped unrun if the caller disconnects while it waits."""
    async def wanted():
        return not await request.is_disconnected()

    tenant = tenant_from_headers(request.headers)
    priority = priority_from_headers(request.headers)
    return await state["pools"][pool].run(function, payload, batch=batch, wanted=wanted, tenant=tenant, priority=priority,
                                          max_wait=settings.ocr_queue_max_wait)


def require(*models):
    for name in models:
        if not jobs.present(name):
            where = {"ppocr": config.models.ppocr, "flash": config.models.sikadeer, "full": config.models.sikadeer_full,
                     "structure": config.models.structure}[name]
            raise HTTPException(503, f"model files missing in {where}; see scripts/setup.sh")


async def run_fast(function, url, request):
    with state["lanes"]["fast"].admit():
        return await submit("fast", function, url, request)


def _is_heic_data_uri(source: object) -> bool:
    if not isinstance(source, str) or not source.startswith("data:"):
        return False
    head = source.split(",", 1)[0].lower()
    return head.startswith("data:image/heic") or head.startswith("data:image/heif")


def _call_mlx_vlm(source, request: Request | None, task: str = "text", *, preloaded_image=None) -> str | None:
    """Call local MLX PaddleOCR-VL endpoint for escalated pages; return None on failure."""
    base = os.environ.get("MLX_OCR_API_BASE", "http://127.0.0.1:8004/v1").rstrip("/")
    url = f"{base}/chat/completions"
    if isinstance(source, str) and source.startswith("data:") and not _is_heic_data_uri(source):
        data_uri = source
    else:
        img = preloaded_image if preloaded_image is not None else jobs.load(source)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    payload = json.dumps(
        {
            "model": "paddleocr-vl",
            "task": task,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_uri}}]}],
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if request is not None:
        for name in ("x-project-id", "x-tenant-id", "x-priority"):
            if value := request.headers.get(name):
                headers[name] = value
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=120) as resp:
            data = json.load(resp)
        return str(data["choices"][0]["message"]["content"])
    except Exception:
        return None


async def _route_auto_ocr(
    source,
    run_pp_ocr,
    request: Request | None,
    task: str = "text",
) -> tuple[tuple[int, int], dict]:
    """Single two-stage smart router shared by sync endpoints and /v1/documents."""
    img = await asyncio.to_thread(jobs.load, source)
    raw_pixels = np.asarray(img)
    if config.preprocess.full_range:
        from pipeline.preprocess.stages.lighting import full_range

        pixels = await asyncio.to_thread(full_range, raw_pixels)
    else:
        pixels = raw_pixels
    vlm_failed = False
    pre_esc, pre_reason = await asyncio.to_thread(should_escalate_to_vlm, pixels)
    if pre_esc:
        vlm_text = await asyncio.to_thread(_call_mlx_vlm, source, request, task, preloaded_image=img)
        if vlm_text is not None:
            _route_stats["escalated"] += 1
            return img.size, {"text": vlm_text, "lines": [], "routed_to": "paddleocr-vl", "route_reason": pre_reason}
        vlm_failed = True

    (width, height), result = await run_pp_ocr()
    post_esc, post_reason = await asyncio.to_thread(
        should_escalate_to_vlm,
        pixels,
        quality_report=result.get("quality"),
        lines=result.get("lines"),
    )
    if post_esc:
        if not vlm_failed:
            vlm_text = await asyncio.to_thread(_call_mlx_vlm, source, request, task, preloaded_image=img)
            if vlm_text is not None:
                _route_stats["escalated"] += 1
                result["text"] = vlm_text
                result["routed_to"] = "paddleocr-vl"
                result["route_reason"] = post_reason
                return (width, height), result
        _route_stats["fallback"] += 1
        result["routed_to"] = "pp-ocr"
        result["route_reason"] = f"fallback:{post_reason}"
        return (width, height), result
    _route_stats["fast_ok"] += 1
    result["routed_to"] = "pp-ocr"
    result["route_reason"] = "fast_ok"
    return (width, height), result


async def run_auto_ocr(source, options: ReadOptions, request: Request, task: str = "text") -> tuple[tuple[int, int], dict]:
    """Two-stage smart router for sync /v1/chat/completions and /v1/ocr."""
    async def _fast():
        require("ppocr")
        return await run_fast(jobs.pp_ocr, jobs.Read(source, options), request)

    return await _route_auto_ocr(source, _fast, request, task)


def _kv_bare(text: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def _kv_edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = curr
    return prev[-1]


def verify_kv_lines(result: dict, reference_lines: Sequence[str]) -> dict:
    """Pure-stdlib field verification for worker.py (avoids importing torch in the HTTP process)."""
    try:
        obj = json.loads(result.get("text", ""))
    except (ValueError, TypeError):
        return result
    if not isinstance(obj, dict) or not isinstance(obj.get("fields"), list):
        return result
    norm_lines = [_kv_bare(str(line)) for line in reference_lines]
    page_text = "".join(norm_lines)
    for field in obj["fields"]:
        field["source"] = "unknown"
        value = field.get("value", "")
        v = _kv_bare(str(value))
        if v and v not in page_text and not any(
            v in ln or (ln and _kv_edit_distance(v, ln) <= len(v) // 6) for ln in norm_lines
        ):
            field["value"] = f"⟦{value}|?⟧"
    return {**result, "text": json.dumps(obj, ensure_ascii=False)}


async def run_kv_fast(url, request):
    """Run SikaDeer kv extraction and PP-OCRv6 line reading in parallel; verify fields without LLM reread."""
    require("full")
    full_task = asyncio.create_task(run_full_job(jobs.read_kv_fast, url, request))
    fast_task = asyncio.create_task(run_fast(jobs.pp_ocr_lines, url, request))
    try:
        full_out, fast_out = await asyncio.gather(full_task, fast_task, return_exceptions=True)
    except BaseException:
        full_task.cancel()
        fast_task.cancel()
        await asyncio.gather(full_task, fast_task, return_exceptions=True)
        raise
    if isinstance(full_out, BaseException):
        raise full_out
    if isinstance(fast_out, (Overloaded, WorkerFailed)):
        return await run_full(url, "kv", request)
    if isinstance(fast_out, BaseException):
        raise fast_out
    size, result = full_out
    return size, await asyncio.to_thread(verify_kv_lines, result, fast_out)


async def run_full_job(function, payload, request):
    with state["lanes"]["full"].admit():
        return await submit("full", function, payload, request)


async def run_full(url, task, request):
    require("full")
    return await run_full_job(jobs.read_page, (url, task), request)


def decoder_unused(crops):
    """Why the disputed lines do not go to the decoder, or None when they should."""
    if not crops:
        return "not-needed"
    if not config.full.escalate:
        return "off"
    if not jobs.present("full"):
        return "absent"
    return None


def settled(result, readings, decoder, banned=""):
    """readings: for each disputed line, the decoder's text and the version of its weights; None when it did not read.
    decoder: used | not-needed | off | absent | busy | failed. Nothing is dropped without saying so."""
    if readings:
        texts, versions = zip(*readings)
        result = apply_third_readings(result, list(texts), banned, config.recognizer.traditional_only)
        result["model_versions"] = {**result.get("model_versions", {}), "sikadeer_full": versions[0]}
    result = attach(finalise(result))
    result.update(escalated=len(readings or []), decoder=decoder)
    return result


async def run_hybrid(url, options, request):
    """Both CTC readers on every line; the disputed lines then go to the decoder of the full model."""
    require("ppocr", "flash")
    with state["lanes"]["dual"].admit():
        size, result, crops = await submit("dual", jobs.first_pass, jobs.Read(url, options), request)
    readings, decoder = None, decoder_unused(crops)
    if decoder is None:
        try:
            with state["lanes"]["full"].admit():
                readings = await submit("full", jobs.read_disputed, crops, request, batch=True)
            decoder = "used"
        # the dual read is complete on its own: the disputed lines simply stay marked
        except Overloaded:
            decoder = "busy"
        except WorkerFailed:
            decoder = "failed"
    # off the event loop: with character boxes a dense page takes tens of milliseconds to settle
    return size, await asyncio.to_thread(settled, result, readings, decoder, options.banned)


def structured(model, task):
    """markdown and json built from the recognised lines and the layout and table models, with no language model.
    Without those models hybrid-ocr hands the page to the full model instead."""
    return task in ("markdown", "json") and (model == "pp-ocr" or model == "hybrid-ocr" and jobs.present("structure"))


def needs_full(model, task):
    """The whole SikaDeer-OCR reads the page itself."""
    return model == "sikadeer-ocr" or task != "text" and not structured(model, task)


def first_pool(model, task):
    """The pool a page goes to first."""
    if needs_full(model, task):
        return "full"
    return "dual" if model == "hybrid-ocr" else "fast"


def unavailable(model, task):
    """Why a model cannot run for this task, or None."""
    if needs_full(model, task):
        needs = ["full"]
    else:
        needs = {"hybrid-ocr": ["ppocr", "flash"], "pp-ocr": ["ppocr"], "auto-ocr": ["ppocr"],
                 "apple-vision": []}[model]
        needs += ["structure"] if task != "text" else []
    if all(jobs.present(name) for name in needs):
        return None
    return f"model files missing for {model}; see scripts/setup.sh"


class PoolReader:
    """Reads the pages of stored documents through the same pools as the chat endpoint. It waits for a
    free place instead of being rejected, and never settles for less because a queue is full."""

    def __init__(self, store):
        self.store = store

    @staticmethod
    async def run(pool, function, payload, batch=False, tenant="default", priority=PRIORITY_LOW):
        async with state["lanes"][pool].background():
            return await state["pools"][pool].run(function, payload, batch=batch, tenant=tenant, priority=priority)

    async def count_pages(self, job):
        tenant = f"doc:{job['id']}"
        return await self.run("fast", jobs.count_pages, (str(self.store.source(job["id"])), job["media_type"]), tenant=tenant)

    async def read_page(self, job, number):
        reason = unavailable(job["model"], job["task"])
        if reason:
            raise Rejected(503, reason)
        tenant = f"doc:{job['id']}"
        source = PageRef(str(self.store.source(job["id"])), job["media_type"], number, job["dpi"])
        if job["lane"] == "full":
            if job["task"] == "kv" and jobs.present("ppocr"):
                full_out, fast_out = await asyncio.gather(
                    self.run("full", jobs.read_kv_fast, source, tenant=tenant),
                    self.run("fast", jobs.pp_ocr_lines, source, tenant=tenant),
                    return_exceptions=True,
                )
                if isinstance(full_out, BaseException):
                    raise full_out
                if isinstance(fast_out, (Overloaded, WorkerFailed)):
                    size, result = await self.run("full", jobs.read_page, (source, "kv"), tenant=tenant)
                elif isinstance(fast_out, BaseException):
                    raise fast_out
                else:
                    size, result = full_out
                    result = await asyncio.to_thread(verify_kv_lines, result, fast_out)
            else:
                size, result = await self.run("full", jobs.read_page, (source, job["task"]), tenant=tenant)
        elif job["lane"] == "fast":
            if job["model"] == "auto-ocr" and job["task"] == "text":
                size, result = await _route_auto_ocr(
                    source,
                    lambda: self.run("fast", jobs.pp_ocr, source, tenant=tenant),
                    None,
                    "text",
                )
            elif job["model"] == "pp-ocr" and job["task"] != "text":
                size, result = await self.run(
                    "fast", jobs.pp_ocr_described, (source, ReadOptions(), job["task"], ()), tenant=tenant
                )
            else:
                function = jobs.apple_vision if job["model"] == "apple-vision" else jobs.pp_ocr
                size, result = await self.run("fast", function, source, tenant=tenant)
        else:
            size, result, crops = await self.run("dual", jobs.first_pass, source, tenant=tenant)
            readings, decoder = None, decoder_unused(crops)
            if decoder is None:
                # a failed decoder raises, and the scheduler reads the page again
                readings, decoder = await self.run("full", jobs.read_disputed, crops, batch=True, tenant=tenant), "used"
            result = await asyncio.to_thread(settled, result, readings, decoder)
        if job["task"] != "text" and job["lane"] != "full" and not (
            job["lane"] == "fast" and job["model"] == "pp-ocr"
        ):
            result = await self.run("fast", jobs.describe, (source, result, job["task"]), tenant=tenant)
        if "status" in result:  # of the structured output; "status" of a page means something else
            result["parse_status"] = result.pop("status")
        result.update(width=size[0], height=size[1], review=len(to_check(result)))
        return result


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
    # markdown and json: layout and tables over the recognised lines; kv needs field extraction by the full model
    task: Literal["text", "markdown", "json", "kv"] = "text"
    # pp-ocr and hybrid-ocr only; in extra_body with the OpenAI SDK
    banned_chars: str = Field("", max_length=MAX_BANNED)  # characters no reader may write; the caller owns the list
    char_boxes: bool = False  # add lines[].chars: a polygon for every character PP-OCRv6 read


def _short(pages: object) -> object:
    """Before pydantic tries a list as each of the types it may be, which takes gigabytes for a very long one."""
    if isinstance(pages, str | list) and len(pages) > MAX_SELECTION:
        raise PydanticCustomError("too_long", 'up to {limit} characters, or numbers in a list; a range such as "0-99" '
                                              "is shorter", {"limit": MAX_SELECTION})
    return pages


class OcrRequest(BaseModel):
    """POST /v1/ocr: the fields of a chat request, with the image, PDF or TIFF as `file`, or as `document` the way
    Mistral's OCR API and the gateway's /v1/ocr send it (mistral.py)."""
    model_config = ConfigDict(extra="allow")  # the other options of that API, so that the answer can name them

    file: str = ""  # an inline data URI; empty in a multipart upload, which carries the file itself
    document: mistral.Source | None = None
    dpi: int = Field(default=200, ge=72, le=300, description="Resolution PDF pages are rendered at")
    # with `file` these are numbers from 1 instead, such as "1-3,5"
    pages: Annotated[str | int | list[int] | None, BeforeValidator(_short)] = Field(default=None, description=(
        'Pages to read, counted from 0: `[0, 2]` or `"0-2,4"`, '
        f"up to {MAX_SELECTION} numbers or characters. Omitted: all"))
    model: str = "pp-ocr"
    # omitted: text, and with `document` the Markdown its callers expect, from the models that write it
    task: Literal["text", "markdown", "json", "kv"] | None = Field(default=None, description=(
        "Omitted: markdown, and text for apple-vision, which has no other. kv needs hybrid-ocr or sikadeer-ocr"))
    banned_chars: str = Field(default="", max_length=MAX_BANNED,
                              description="Characters no reader may write; pp-ocr and hybrid-ocr only")
    char_boxes: bool = Field(default=False, description=(
        "Add lines[].chars, a polygon a character; pp-ocr and hybrid-ocr only"))
    document_annotation_format: dict | None = Field(default=None, description=(
        'The fields wanted, as `{"type": "json_schema", "json_schema": {"name": ..., "schema": {...}}}`. A property is '
        "found by its label on the page: its name, `title` or `description`. The answer is in `document_annotation`"))

    stamp_fields: list[Annotated[str, Field(min_length=1, max_length=MAX_STAMP_LABEL, pattern=r"[^\s:：*/()（）]")]] = Field(
        default=[], max_length=MAX_STAMP_FIELDS, description=(
            "Labels of the places that should carry a red or blue stamp, as printed on the form. The answer is in "
            "`stamp_checks`, and the stamps found are in `stamps`; pp-ocr and hybrid-ocr with markdown or json"))

    def annotation(self) -> Annotation | None:
        if not self.document_annotation_format or self.document_annotation_format == {"type": "text"}:
            return None
        if not self.document:
            raise HTTPException(400, "document_annotation_format goes with `document`, as the gateway sends it")
        return Annotation(self.document_annotation_format)

    def uri(self) -> str:
        if self.document and self.file:
            raise HTTPException(422, "give file or document, not both")
        return self.document.uri() if self.document else self.file

    def page_numbers(self) -> str | None:
        if self.document:
            return mistral.one_based(self.pages)
        if self.pages is not None and not isinstance(self.pages, str):
            raise HTTPException(422, 'pages: page numbers from 1 as a string, such as "1-3,5"')
        return self.pages

    def chat(self) -> ChatRequest:
        model = self.model.removeprefix("openai/")
        usual = "markdown" if (self.document or self.stamp_fields) and model != "apple-vision" else "text"
        if usual == "markdown" and self.document_annotation_format and not structured(model, usual):
            usual = "kv"  # the only task of the full model that finds fields
        return ChatRequest(model=self.model, task=self.task or usual, banned_chars=self.banned_chars,
                           char_boxes=self.char_boxes, messages=[])


async def read_body(request: Request, place: Place) -> bytes:
    """The body, up to the size limit."""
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


async def read_pages(body: ChatRequest, sources: list, request: Request,
                     stamp_fields: Sequence[str] = ()) -> list[dict]:
    """The pages of one request, as many at a time as the pool that reads them has processes, so that a file of
    several pages takes about as long as one page while the service is not busy. Each page takes its place in the
    lane like a request of its own. When one cannot be read the others are given up: nothing of them would be sent."""
    at_once = asyncio.Semaphore(WORKERS[first_pool(model_of(body), body.task)])

    def give_up() -> None:
        for page in reading:
            if page is not asyncio.current_task():
                page.cancel()  # one that is waiting leaves the queue; one that is done does not mind

    async def read(source) -> dict:
        async with at_once:
            try:
                return await read_one(body, source, request, stamp_fields)
            except BaseException:
                give_up()  # before the place is free: the next page is not to begin
                raise

    reading = [asyncio.ensure_future(read(source)) for source in sources]
    try:
        return await asyncio.gather(*reading)
    finally:
        give_up()  # the caller has gone
        await asyncio.gather(*reading, return_exceptions=True)


async def ocr_pages(body: OcrRequest, chat: ChatRequest, data: bytes, kind: str,
                    request: Request) -> tuple[list[dict], list[int], int]:
    """The pages asked for, read as the chat endpoint reads an image -> (results, their numbers, pages in the file)"""
    wanted = body.page_numbers()
    if kind not in ("application/pdf", "image/tiff"):
        # not written to disk, like an image of the chat endpoint, and handed on as the bytes it came in
        numbers = select_pages(wanted, 1)
        return [await read_one(chat, data, request, body.stamp_fields)], numbers, 1
    # pages are rendered by the workers, from a file only this user can read, gone when the request ends
    with tempfile.NamedTemporaryFile(suffix=".upload") as file:
        await asyncio.to_thread(file.write, data)
        file.flush()
        count = await run_fast(jobs.count_pages, (file.name, kind), request)
        numbers = select_pages(wanted, count)
        if len(numbers) > settings.ocr_sync_max_pages:
            raise HTTPException(413, f"{len(numbers)} pages; this endpoint reads up to {settings.ocr_sync_max_pages}, "
                                     "choose some with `pages` or send the file to /v1/documents")
        pages = [PageRef(file.name, kind, number, body.dpi) for number in numbers]
        return await read_pages(chat, pages, request, body.stamp_fields), numbers, count


@asynccontextmanager
async def lifespan(application: FastAPI):
    state["lanes"] = {name: Lane(WORKERS[name], QUEUES[name]) for name in WORKERS}
    # one process holds the GPU sessions, so that they are built once and not in every worker; the workers started
    # below find it through their environment
    state["inference"] = InferenceProcess(config) if config.coreml.enabled and jobs.present("ppocr") else None
    warm = {"fast": jobs.warm_fast, "dual": jobs.warm_dual, "full": jobs.warm_full if jobs.present("full") else None}
    cores = state["cores"] = Cores(CORES)
    state["pools"] = {
        name: WorkerPool(WORKERS[name], warm[name], BATCH_LINES if name == "full" else 0, JOB_TIMEOUT,
                         record=state["lanes"][name].record, memory_limit=MEMORY[name] * MB,
                         share=(cores, name, cost(name, WORKERS[name], CORES, config.coreml.enabled))
                         if name in COST else None)
        for name in WORKERS
    }
    store = Store(settings.documents_dir, ttl=settings.documents_ttl_hours * 3600,
                  record_ttl=settings.documents_record_days * 86400)
    signer = Signer(settings.documents_dir / "record-key")  # in the folder Time Machine leaves out
    signer.prepare()
    # two runners per dual and full worker keep every worker fed while finished pages wait on other pools
    scheduler = Scheduler(store, PoolReader(store),
                          {"fast": WORKERS["fast"], "dual": WORKERS["dual"] * 2, "full": WORKERS["full"] * 2},
                          max_pages=settings.documents_max_pages)
    gateway = Gateway(settings.documents_gateway_url)
    application.state.documents = documents_api.Documents(
        store, scheduler, gateway, MAX_DOCUMENT, max_active=settings.documents_max_active_jobs,
        max_queued=settings.documents_max_queued_jobs, unavailable=unavailable, signer=signer,
        full_model=needs_full)
    await scheduler.start()
    yield
    await scheduler.stop()
    for pool in state["pools"].values():
        await pool.close()
    if state["inference"]:
        state["inference"].close()
    store.close()


app = FastAPI(title="ocr-service", version="1.0.0", lifespan=lifespan)
# the multipart framing and the other fields come on top of the file itself
app.add_middleware(documents_api.GuardUpload, limit=MAX_DOCUMENT + 64 * 1024)
app.add_middleware(documents_api.DocumentsRouteOnly)
app.include_router(documents_api.router)


def as_json(content) -> bytes:
    """What JSONResponse would send. FastAPI goes over every value of an answer it is handed as a dict, on the event
    loop: 30 ms for five pages with their character boxes, in which no other request is served. So a large answer is
    written here, in the thread that built it."""
    return json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def error_response(status, message, headers=None):
    """OpenAI error shape: it is the only part of an error the gateway passes on."""
    return JSONResponse(errors.body(status, message, headers), status_code=status, headers=headers)


@app.exception_handler(HTTPException)
def http_error(_: Request, error: HTTPException):
    return error_response(error.status_code, error.detail, error.headers)


@app.exception_handler(RequestValidationError)
def invalid(_: Request, error: RequestValidationError):
    first = error.errors()[0]
    return error_response(422, f"{'.'.join(str(part) for part in first['loc'][1:])}: {first['msg']}")


@app.exception_handler(Rejected)
def rejected(_: Request, error: Rejected):
    return error_response(error.status, error.message)


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded):
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(WorkerFailed)
def worker_failed(_: Request, error: WorkerFailed):
    return error_response(503, str(error), {"Retry-After": "5"})


@app.exception_handler(JobFailed)
def job_failed(_: Request, error: JobFailed):
    return error_response(500, str(error))


@app.exception_handler(Abandoned)
def abandoned(_: Request, __: Abandoned):
    return error_response(499, "client closed the request")


@app.get("/health")
async def health():
    pools = {name: pool.state() for name, pool in state["pools"].items()}
    failed = "failed" in pools.values()
    body = {"status": "failed" if failed else "ok", **pools,
            "lanes": {name: lane.stats() for name, lane in state["lanes"].items()},
            "cores": state["cores"].stats(),
            "bodies": bodies.stats(),
            "merged_jobs": state["pools"]["full"].merged,
            "memory_pressure": memory_pressure_level(),
            "native_preprocess": native_stats(),
            "auto_router": dict(_route_stats),
            "documents": {"unfinished": app.state.documents.store.active()}}
    if state["inference"]:  # while it is down the workers read on their CPU, so the service stays up
        body["inference"] = "running" if state["inference"].alive() else "down"
    return JSONResponse(body, status_code=503 if failed else 200)


@app.get("/v1/models")
def list_models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    async with bodies.admit(request) as place:
        return await answer(await read_request(request, place, ChatRequest), request)


@app.post("/v1/ocr")
async def ocr_document(request: Request):
    """The same reading as the chat endpoint, answered as a document.v1 object instead of a string inside a message.
    A request with `document` also gets the fields of Mistral's OCR API."""
    async with bodies.admit(request) as place:
        if upload.is_multipart(request.headers):
            fields, data = await upload.read_form(request.scope, await read_body(request, place), ("stamp_fields",))
            try:
                body = OcrRequest.model_validate(fields)
            except ValidationError as error:
                raise invalid_fields(error) from error
        else:
            body = await read_request(request, place, OcrRequest)
            data = await asyncio.to_thread(upload.decode_uri, body.uri())
        kind = media_type(data[:16])  # by content, not by what the caller claims
        if kind is None:
            raise HTTPException(415, "not a PDF, PNG, JPEG, TIFF, WebP or BMP file")
        chat, annotation = body.chat(), body.annotation()
        if annotation and chat.task != "kv" and not structured(model_of(chat), chat.task):
            raise HTTPException(400, f"{chat.model} finds no fields with task {chat.task}; use pp-ocr or hybrid-ocr "
                                     "with markdown or json, or hybrid-ocr or sikadeer-ocr with kv")
        if body.stamp_fields and not structured(model_of(chat), chat.task):
            raise HTTPException(400, "stamp_fields works with pp-ocr and hybrid-ocr on the markdown and json tasks")
        ignored = mistral.without_effect(body.model_extra or {}) if body.document else []
        results, numbers, count = await ocr_pages(body, chat, data, kind, request)

        def answered() -> bytes:
            out = document.ocr(results, kind, data, chat.task, numbers, count, body.stamp_fields)
            return as_json(mistral.answer(out, body.dpi, len(data), ignored, annotation) if body.document else out)

        return Response(await asyncio.to_thread(answered), media_type="application/json")


def model_of(body: ChatRequest) -> str:
    name = body.model.removeprefix("openai/")
    if name not in MODELS:
        raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
    return name


async def read_one(body: ChatRequest, source, request: Request, stamp_fields: Sequence[str] = ()) -> dict:
    """One page, given as the bytes of an image, a data URI or a PageRef, read with the engine and task the caller
    asked for."""
    name = model_of(body)
    started = time.perf_counter()
    native_docs = name == "apple-vision" and body.task in ("markdown", "json") and jobs.vision.vision_docs_available()
    layout = structured(name, body.task)
    if body.task != "text" and name not in ("hybrid-ocr", "sikadeer-ocr") and not layout and not native_docs:
        raise HTTPException(400, f"{name} cannot do task {body.task}; use hybrid-ocr or sikadeer-ocr")
    options = ReadOptions(body.banned_chars, body.char_boxes)
    if options != ReadOptions() and (name not in ("pp-ocr", "hybrid-ocr") or needs_full(name, body.task)):
        raise HTTPException(400, "banned_chars and char_boxes work with pp-ocr and hybrid-ocr on the text, "
                                 "markdown and json tasks")
    if layout:
        require("structure")
    single_pass = False
    if name == "apple-vision":
        if native_docs:
            (width, height), result = await run_fast(jobs.apple_vision_document, source, request)
            if body.task == "json" and "document" in result:
                result["text"] = json.dumps(result["document"], ensure_ascii=False)
        else:
            (width, height), result = await run_fast(jobs.apple_vision, source, request)
    elif name == "auto-ocr":
        (width, height), result = await run_auto_ocr(source, options, request, body.task)
    elif name == "pp-ocr":
        require("ppocr")
        if layout:
            (width, height), result = await run_fast(
                jobs.pp_ocr_described, (source, options, body.task, stamp_fields), request
            )
            single_pass = True
        else:
            (width, height), result = await run_fast(jobs.pp_ocr, jobs.Read(source, options), request)
    elif needs_full(name, body.task):
        if body.task == "kv" and jobs.present("ppocr"):
            (width, height), result = await run_kv_fast(source, request)
        else:
            (width, height), result = await run_full(source, body.task, request)
    else:
        (width, height), result = await run_hybrid(source, options, request)
    if layout and not single_pass:  # the request already holds its place in a lane
        result = await submit("fast", jobs.describe, (source, result, body.task, stamp_fields), request)
    result.update(engine=name, width=width, height=height, seconds=round(time.perf_counter() - started, 3))
    return result


async def answer(body: ChatRequest, request: Request):
    model_of(body)
    if body.stream:
        raise HTTPException(400, "stream is not supported; set stream=false")
    urls = [
        part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
        for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"exactly one image per request, got {len(urls)}")
    result = await read_one(body, urls[0], request)
    name = result["engine"]

    wants_json = body.response_format and body.response_format.type == "json_object"
    content = await asyncio.to_thread(json.dumps, result, ensure_ascii=False) if wants_json else result["text"]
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
