"""提供 OpenAI 相容介面的 OCR 服務：apple-vision、pp-ocr、hybrid-ocr、sikadeer-ocr。

本行程只講 HTTP、排隊與裁定。三個 worker 行程池負責讀取，使快的工作永不排在慢的之後：

fast  Apple Vision、PP-OCRv6，以及 markdown 與 json 的版面與表格模型
dual  每行 PP-OCRv6 + SikaDeer-Flash-OCR
full  整個 SikaDeer-OCR：hybrid-ocr 的爭議行，以及 sikadeer-ocr 的整頁

請求在任何像素解碼前先取得位置，因此超載服務立即回 429，而非做完會丟棄的工作。

文件 API（documents/）在背景透過相同的池讀整個檔案。其頁面等待空位而非被拒，因此永不把呼叫端擠出佇列。
"""
import asyncio
import base64
import io
import json
import logging
import os
import re
import time
import unicodedata
import urllib.request
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from starlette.formparsers import MultiPartParser

import jobs
from aigw import completions, document, errors, options, upload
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
from documents import uploads as documents_uploads
from documents import redactor, webhooks
from documents.identity import Gateway
from documents.records import Signer
from documents.encryption import master_key
from documents.render import PageRef
from documents.results import to_check, veiled
from documents.scheduler import Scheduler
from documents.store import Store
from pipeline.arbiter import apply_third_readings, finalise
from pipeline.chars import attach
from pipeline.inference import InferenceProcess
from pipeline.invoices import looks_like
from pipeline.native import native
from pipeline.router import should_escalate_to_vlm
import numpy as np
from recognizers.base import ReadOptions


ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("uvicorn.error")
settings = load(Ocr)
config = jobs.config
MODELS = ("apple-vision", "pp-ocr", "hybrid-ocr", "sikadeer-ocr", "auto-ocr")
_route_stats: dict[str, int] = {"fast_ok": 0, "escalated": 0, "fallback": 0}
CORES = performance_cores()
# 一個工作計多少核心。這些池各有全機行程並與另一個共享。
COST = {"fast": 2, "dual": 4}
# 開啟 GPU 推論時，det、讀取器 A 與讀取器 B 在 GPU 上跑，因此每個 dual worker 需要的 CPU 核心較少。
COST_GPU = {"fast": 2, "dual": 3}


def full_processes(memory):
    """完整版 SikaDeer-OCR 行程數：48 GB 以上 Mac 為 2，否則 1。"""
    return 2 if memory >= 48 else 1


def processes(pool, cores, memory, coreml, full_workers=1):
    """填滿核心所需行程數或更少：8 GB 記憶體給第一個完整模型與其他程式，開啟 GPU 時推論行程 9 GB，每多一個 full worker 5 GB，
    一頁可能佔 3 GB（docs/zh-TW/architecture.md，〈記憶體〉）。"""
    pool_cost = (COST_GPU if coreml else COST)[pool]
    budget = (memory - 8 - (9 if coreml else 0) - 5 * max(0, full_workers - 1)) // 3
    return max(1, min(cores // pool_cost, budget))


def cost(pool, workers, cores, coreml=False):
    """設定要求的行程數超過可同時工作者時，小於 COST。"""
    pool_cost = (COST_GPU if coreml else COST)[pool]
    return max(1, min(pool_cost, cores // workers))


MAX_STAMP_FIELDS, MAX_STAMP_LABEL = 50, 100  # 每一個都會與頁面每行每格比對
# 頁面影像送往視覺模型時最大量：base64 後仍低於該服務預設接受的 32 MB（MLX_OCR_MAX_BODY_MB）。
VLM_MAX_IMAGE = 16 * MB
# 該模型寫的頁面其 model_versions 會指名它；其服務不告知載入哪些權重
VLM_VERSION = {"paddleocr_vl": None}

# 各池行程數，以及各自可等待的工作數
_FULL_WORKERS = config.cpu.full_workers or full_processes(memory_gb())
WORKERS = {
    "fast": config.cpu.fast_workers or processes("fast", CORES, memory_gb(), config.coreml.enabled, _FULL_WORKERS),
    "dual": config.cpu.dual_workers or processes("dual", CORES, memory_gb(), config.coreml.enabled, _FULL_WORKERS),
    "full": _FULL_WORKERS,
}
QUEUES = {"fast": settings.ocr_queue_fast, "dual": settings.ocr_queue_dual, "full": settings.ocr_queue_full}
# 把等待請求的爭議行裁切圖併入 full 池一個工作；0 關閉合併
BATCH_LINES = settings.ocr_batch_lines
JOB_TIMEOUT = settings.ocr_job_timeout
# 給繼承它的 worker 行程。malloc 保留已釋放的大區塊供重用，macOS 算作行程佔用：在普通頁面間需 0.7 GB 的行程曾占到 3.5
# GB，含大圖頁面後 6.4 GB。沒有該快取時一頁多約 2 到 3 % CPU 時間，少數行影像約 5 %（macOS 27.3 實測）。
os.environ.setdefault("MallocLargeCache", "0")


def memory_limits(chosen):
    """各池單一行程含模型在超過此 MB 時被替換；0 為無上限。

    高於允許最大頁面所需（fast 2.7 GB、dual 2.9 GB），且至少為 full 峰值兩倍（docs/zh-TW/architecture.md，〈記憶體〉）。
    CoreML 不改變它：GPU session 在推論行程，只建固定形狀且無上限。"""
    fast, dual = chosen.ocr_fast_max_memory_mb, chosen.ocr_dual_max_memory_mb
    return {"fast": 4096 if fast is None else fast, "dual": 5120 if dual is None else dual,
            "full": chosen.ocr_full_max_memory_mb}


MEMORY = memory_limits(settings)
MAX_BODY = settings.ocr_max_body_mb * MB
MAX_DOCUMENT = settings.documents_max_mb * MB

# 某 locale 不寫的字元清單有數千個
MAX_BANNED = 20000

state = {}
# 佇列數請求數；這裡在讀取前數其位元組
bodies = Bodies(MAX_BODY, settings.ocr_body_budget_mb * MB)


async def submit(pool, function, payload, request, batch=False):
    """把工作排入佇列；呼叫端等待時斷線則丟棄不執行。"""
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


def _turned(page: Image.Image, turn: int) -> Image.Image:
    """轉正的頁面：逆時針 `turn` 度，如結果的 `rotation` 所述。"""
    return page.rotate(turn, expand=True) if turn else page


def _page_uri(page: Image.Image) -> str:
    """頁面為 PNG；大照片為 JPEG，仍超過 VLM_MAX_IMAGE 時縮小。"""
    buffer, kind = io.BytesIO(), "png"
    page.save(buffer, format="PNG")
    while buffer.tell() > VLM_MAX_IMAGE:
        if kind == "jpeg":
            scale = 0.9 * (VLM_MAX_IMAGE / buffer.tell()) ** 0.5
            page = page.resize((max(1, int(page.width * scale)), max(1, int(page.height * scale))))
        buffer, kind = io.BytesIO(), "jpeg"
        page.save(buffer, format="JPEG", quality=95, subsampling=0)
    return f"data:image/{kind};base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _call_mlx_vlm(page: Image.Image, request: Request | None, task: str = "text") -> str | None:
    """詢問本機 MLX PaddleOCR-VL 升級頁面；沒有完整回答時為 None。送給它的是流程讀取的頁面，不是進來的檔案：該服務不轉正頁
    面，且丟失透明底上的文字。"""
    base = os.environ.get("MLX_OCR_API_BASE", "http://127.0.0.1:8004/v1").rstrip("/")
    url = f"{base}/chat/completions"
    data_uri = _page_uri(page)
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
        choice = data["choices"][0]
        text = str(choice["message"]["content"])
        # 空回答或在 token 上限被截斷者，內容少於 pp-ocr 讀到的
        return text if text.strip() and choice.get("finish_reason") != "length" else None
    except Exception:
        return None


async def _route_auto_ocr(
    source,
    run_pp_ocr,
    run_page_turn,
    request: Request | None,
    task: str = "text",
) -> tuple[tuple[int, int], dict]:
    """同步端點與 /v1/documents 共用的單一兩階段智慧路由。"""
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
        stands = await run_page_turn()  # 尚未有任何東西讀過頁面
        upright = await asyncio.to_thread(_turned, Image.fromarray(pixels), stands["rotation"])
        vlm_text = await asyncio.to_thread(_call_mlx_vlm, upright, request, task)
        if vlm_text is not None:
            _route_stats["escalated"] += 1
            return img.size, {"text": vlm_text, "lines": [], "routed_to": "paddleocr-vl", "route_reason": pre_reason,
                              "rotation": stands["rotation"],
                              "model_versions": {**stands["model_versions"], **VLM_VERSION}}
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
            upright = await asyncio.to_thread(_turned, Image.fromarray(pixels), result.get("rotation", 0))
            vlm_text = await asyncio.to_thread(_call_mlx_vlm, upright, request, task)
            if vlm_text is not None:
                _route_stats["escalated"] += 1
                result["text"] = vlm_text
                result["routed_to"] = "paddleocr-vl"
                result["route_reason"] = post_reason
                result["model_versions"] = {**result.get("model_versions", {}), **VLM_VERSION}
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
    """同步 /v1/chat/completions 的兩階段智慧路由。"""
    async def _fast():
        require("ppocr")
        return await run_fast(jobs.pp_ocr, jobs.Read(source, options), request)

    async def _turn():
        require("ppocr")
        return await run_fast(jobs.page_turn, source, request)

    return await _route_auto_ocr(source, _fast, _turn, request, task)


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
    """worker.py 用的純標準函式庫欄位驗證（避免在 HTTP 行程匯入 torch）。"""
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
    """SikaDeer kv 擷取與 PP-OCRv6 行讀取並行執行；不做 LLM 重讀即驗證欄位。"""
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
    """爭議行不送 decoder 的原因；應送時為 None。"""
    if not crops:
        return "not-needed"
    if not config.full.escalate:
        return "off"
    if not jobs.present("full"):
        return "absent"
    return None


def settled(result, readings, decoder, banned=""):
    """readings：每個爭議行的 decoder 文字與其權重版本；未讀時為 None。decoder: used | not-needed | off | absent | busy |
    failed。任何丟棄都會說明。"""
    if readings:
        texts, versions = zip(*readings)
        result = apply_third_readings(result, list(texts), banned, config.recognizer.traditional_only)
        result["model_versions"] = {**result.get("model_versions", {}), "sikadeer_full": versions[0]}
    result = attach(finalise(result))
    result.update(escalated=len(readings or []), decoder=decoder)
    return result


async def run_hybrid(url, options, request):
    """每行兩個 CTC 讀取器；爭議行接著送完整模型的 decoder。"""
    require("ppocr", "flash")
    with state["lanes"]["dual"].admit():
        size, result, crops = await submit("dual", jobs.first_pass, jobs.Read(url, options), request)
    readings, decoder = None, decoder_unused(crops)
    if decoder is None:
        try:
            with state["lanes"]["full"].admit():
                readings = await submit("full", jobs.read_disputed, crops, request, batch=True)
            decoder = "used"
        # 雙讀本身已完整：爭議行只是保持標記
        except Overloaded:
            decoder = "busy"
        except WorkerFailed:
            decoder = "failed"
    # 移出事件迴圈：帶字元框時密集頁面需數十毫秒裁定
    return size, await asyncio.to_thread(settled, result, readings, decoder, options.banned)


def structured(model, task):
    """由辨識行加版面與表格模型建立的 markdown 與 json，不用語言模型。沒有那些模型時 hybrid-ocr 改把頁面交給完整模型。"""
    return task in ("markdown", "json") and (model == "pp-ocr" or model == "hybrid-ocr" and jobs.present("structure"))


def needs_full(model, task):
    """整個 SikaDeer-OCR 自己讀頁面。"""
    return model == "sikadeer-ocr" or task != "text" and not structured(model, task)


def first_pool(model, task):
    """頁面先去的池。"""
    if needs_full(model, task):
        return "full"
    return "dual" if model == "hybrid-ocr" else "fast"


def unavailable(model, task):
    """模型無法執行此 task 的原因，或 None。"""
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
    """經與 chat 端點相同的池讀取已儲存文件的頁面。它等待空位而非被拒，絕不因佇列滿而將就。auto-ocr 的視覺模型是另一個服務：
    它忙不過來的頁面保留 pp-ocr 的讀取並如實說明。"""

    def __init__(self, store):
        self.store = store

    @staticmethod
    async def run(pool, function, payload, batch=False, tenant="default", priority=PRIORITY_LOW):
        async with state["lanes"][pool].background():
            return await state["pools"][pool].run(function, payload, batch=batch, tenant=tenant, priority=priority)

    async def count_pages(self, job):
        tenant = f"doc:{job['id']}"
        return await self.run("fast", jobs.count_pages, (str(self.store.source(job["id"])), job["media_type"], job.get("key", b"")), tenant=tenant)

    async def redact_page(self, job, number):
        """task=redact 的一頁。塗好的頁面放在 result["output"]，由儲存區另外保存。"""
        reason = unavailable(job["model"], "text")
        if reason:
            raise Rejected(503, reason)
        tenant = f"doc:{job['id']}"
        source = PageRef(str(self.store.source(job["id"])), job["media_type"], number, job["dpi"], job.get("key", b""))
        asked = json.loads(job["options"]) if job.get("options") else {}
        picture, media = await self.run("fast", jobs.redaction_picture, (source, job["pages"]), tenant=tenant)
        body = redactor.request_body(picture, media, job["model"], asked)
        result, painted = await redactor.redact(state["redact"], body, job["owner"])
        if painted is not None:
            # 一頁的影像回影像；其他回 PDF，每一頁各自存成單頁 PDF
            if job["media_type"] != "application/pdf" and job["pages"] == 1:
                result["output"] = painted
            else:
                result["output"] = await self.run("fast", jobs.painted_page, (painted, job["dpi"]), tenant=tenant)
        return result

    async def read_page(self, job, number):
        if job["task"] == "redact":
            return await self.redact_page(job, number)
        reason = unavailable(job["model"], job["task"])
        if reason:
            raise Rejected(503, reason)
        tenant = f"doc:{job['id']}"
        source = PageRef(str(self.store.source(job["id"])), job["media_type"], number, job["dpi"], job.get("key", b""))
        asked = json.loads(job["options"]) if job.get("options") else {}
        stamp_fields, entities = asked.get("stamp_fields", []), asked.get("redact_entities", [])
        options = ReadOptions(asked.get("banned_chars", ""), asked.get("char_boxes", False) or bool(entities),
                              asked.get("dewarp", True))
        line_read = jobs.Read(source, options) if options != ReadOptions() else source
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
                    lambda: self.run("fast", jobs.page_turn, source, tenant=tenant),
                    None,
                    "text",
                )
            elif job["model"] == "pp-ocr" and job["task"] != "text":
                size, result = await self.run(
                    "fast", jobs.pp_ocr_described, (source, options, job["task"], stamp_fields), tenant=tenant
                )
            else:
                function = jobs.apple_vision if job["model"] == "apple-vision" else jobs.pp_ocr
                size, result = await self.run("fast", function, line_read, tenant=tenant)
        else:
            size, result, crops = await self.run("dual", jobs.first_pass, line_read, tenant=tenant)
            readings, decoder = None, decoder_unused(crops)
            if decoder is None:
                # 失敗的 decoder 拋出例外，排程器重讀該頁
                readings, decoder = await self.run("full", jobs.read_disputed, crops, batch=True, tenant=tenant), "used"
            result = await asyncio.to_thread(settled, result, readings, decoder, options.banned)
        if job["task"] != "text" and job["lane"] != "full" and not (
            job["lane"] == "fast" and job["model"] == "pp-ocr"
        ):
            result = await self.run("fast", jobs.describe, (source, result, job["task"], stamp_fields), tenant=tenant)
        if looks_like(result.get("lines", [])):
            if found := await self.run("fast", jobs.invoices, (source, result), tenant=tenant):
                result["invoices"] = found
        if entities:
            result["redactions"] = await self.run("fast", jobs.personal_data, (source, result, entities), tenant=tenant)
            if not asked.get("char_boxes"):  # 讀它們是為了放置框
                for line in result["lines"]:
                    line.pop("chars", None)
        if "status" in result:  # 結構化輸出的；頁面的 "status" 是另一個意思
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
    type: Literal["text", "json_object", "json_schema"] = "text"
    json_schema: dict | None = None  # 搭配 json_schema：{"name": ..., "schema": {...}}，所要的欄位


class ChatRequest(BaseModel):
    model: str
    messages: list[Message]
    stream: bool = False
    stream_options: dict | None = None  # include_usage
    response_format: ResponseFormat | None = None
    # markdown 與 json：對辨識行做版面與表格；kv 需完整模型擷取欄位
    task: Literal["text", "markdown", "json", "kv"] = "text"
    # 僅 pp-ocr 與 hybrid-ocr；用 OpenAI SDK 時放 extra_body
    banned_chars: str = Field("", max_length=MAX_BANNED)  # 任何讀取器不得寫出的字元；清單由呼叫端持有
    char_boxes: bool = False  # 加 lines[].chars：PP-OCRv6 讀到每個字元的多邊形
    dewarp: bool = True  # 讀取前把拍攝頁面攤平；False 照原樣讀


class DocumentOptions(BaseModel):
    """/v1/documents 上傳中控制讀取的欄位；檔案與工作本身的欄位在 documents/api.py。"""
    model: str
    task: Literal["text", "markdown", "json", "kv", "redact"] | None = None
    banned_chars: str = Field(default="", max_length=MAX_BANNED)
    char_boxes: bool = False
    dewarp: bool = True
    document_annotation_format: dict | None = None
    stamp_fields: list[Annotated[str, Field(min_length=1, max_length=MAX_STAMP_LABEL, pattern=r"[^\s:：*/()（）]")]] = Field(
        default=[], max_length=MAX_STAMP_FIELDS)
    redact_entities: list[Annotated[str, Field(max_length=40)]] = Field(default=[], max_length=50)
    # 以下只用於 task=redact
    redact_visual: list[Annotated[str, Field(max_length=40)]] = Field(default=[], max_length=10)
    mask_review: bool = False
    pad: int = 4
    fill: str = Field(default="black", max_length=20)
    dry_run: bool = False


# 只有 task=redact 收的欄位，以及它不收的讀取欄位
PAINTING = ("redact_visual", "mask_review", "pad", "fill", "dry_run")
READING = ("banned_chars", "char_boxes", "dewarp", "document_annotation_format", "stamp_fields")


async def prepare_redaction(request: Request, body: DocumentOptions, given: dict[str, object]) -> dict[str, object]:
    """task=redact 的上傳 -> 隨工作保留的選項。`given` 是呼叫端實際給了的欄位。"""
    if body.model not in ("pp-ocr", "hybrid-ocr", "apple-vision"):
        raise HTTPException(400, "task redact reads with pp-ocr, hybrid-ocr or apple-vision")
    unused = [name for name in READING if name in given]
    if unused:
        raise HTTPException(400, f"{', '.join(unused)} does not work with task redact")
    kept: dict[str, object] = {name: getattr(body, name) for name in PAINTING if name in given}
    if "redact_entities" in given:  # 空清單是不找文字，和省略不同
        kept["redact_entities"] = body.redact_entities
    from redaction import ENTITIES

    entities = body.redact_entities if "redact_entities" in given else ENTITIES
    await run_fast(jobs.refused_redaction, (list(entities), body.redact_visual, body.model, body.mask_review,
                                            body.pad, body.fill), request)
    return kept


async def read_body(request: Request, place: Place) -> bytes:
    """本文，至大小上限。"""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        # 超過上限後繼續讀並丟棄：提早回應只讓呼叫端看到斷掉的管線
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
    """以大小上限讀本文，再於事件迴圈外解析。"""
    body = await read_body(request, place)
    try:
        return await asyncio.to_thread(kind.model_validate_json, body)
    except ValidationError as error:
        raise invalid_fields(error) from error


async def start_uploads() -> documents_uploads.Uploads | None:
    """分段續傳需要 run.sh 掛好的記憶體磁碟與 fetch.sh 下載的 tusd；缺一就不提供，其他功能照常。"""
    folder, binary = os.environ.get("UPLOADS_DIR"), ROOT / "var" / "tusd" / "tusd"
    if not (folder and binary.is_file()):
        log.warning("resumable upload is off: no memory disk or no tusd")
        return None
    uploads = documents_uploads.Uploads(Path(folder), binary)
    try:
        await uploads.start()
    except (OSError, RuntimeError) as error:
        log.error("resumable upload is off: %s", error)
        return None
    return uploads


@asynccontextmanager
async def lifespan(application: FastAPI):
    native()  # 沒有其函式庫則任何頁面都讀不了，否則每個 worker 會各自發現
    # 在啟動任何子行程之前從環境拿掉：解析上傳檔的行程不需要主金鑰
    documents_key = master_key(os.environ.pop("DOCUMENTS_KEY", ""))
    state["lanes"] = {name: Lane(WORKERS[name], QUEUES[name]) for name in WORKERS}
    # 由一個行程持有 GPU session，只建一次而非每個 worker 建；下面啟動的 worker 經環境變數找到它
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
                  record_ttl=settings.documents_record_days * 86400, key=documents_key)
    notifier = webhooks.Notifier(store, webhooks.Endpoints(settings.documents_dir / webhooks.FILE))
    signer = Signer(settings.documents_dir / "record-key")  # 在 Time Machine 排除的資料夾中
    signer.prepare()
    # 每個 dual 與 full worker 兩個 runner，使完成頁面在等其他池時 worker 仍有事做
    scheduler = Scheduler(store, PoolReader(store),
                          # redact 只等去識別化服務回應，一次一頁，讓同步請求仍分得到它的工作程序
                          {"fast": WORKERS["fast"], "dual": WORKERS["dual"] * 2, "full": WORKERS["full"] * 2,
                           "redact": 1},
                          max_pages=settings.documents_max_pages)
    gateway = Gateway(settings.documents_gateway_url)
    application.state.documents = documents_api.Documents(
        store, scheduler, gateway, MAX_DOCUMENT, max_active=settings.documents_max_active_jobs,
        max_queued=settings.documents_max_queued_jobs, unavailable=unavailable, signer=signer,
        full_model=needs_full, prepare=prepare_document)
    state["redact"] = httpx.AsyncClient(base_url=settings.documents_redact_url, trust_env=False)
    await scheduler.start()
    await notifier.start()
    application.state.uploads = await start_uploads()
    yield
    if application.state.uploads:
        await application.state.uploads.stop()
    await notifier.stop()
    await scheduler.stop()
    await state["redact"].aclose()
    for pool in state["pools"].values():
        await pool.close()
    if state["inference"]:
        state["inference"].close()
    store.close()


app = FastAPI(title="ocr-service", version="1.0.0", lifespan=lifespan)
# 上傳檔留在記憶體：Starlette 超過 1 MiB 就把明文寫到系統暫存區
MultiPartParser.spool_max_size = MAX_DOCUMENT + 256 * 1024
# multipart 框架與其他欄位在檔案本身之上
app.add_middleware(documents_api.GuardUpload, limit=MAX_DOCUMENT + 256 * 1024)
app.add_middleware(documents_api.DocumentsRouteOnly)
app.include_router(documents_uploads.router)  # 要在 /v1/documents/{id} 之前
app.include_router(documents_api.router)


def error_response(status, message, headers=None):
    """OpenAI 錯誤格式：這是閘道唯一會傳下去的錯誤部分。"""
    body, headers = errors.answer(status, message, headers)
    return JSONResponse(body, status_code=status, headers=headers)


def for_caller(request: Request, message: str) -> str:
    """文件 API 的呼叫端除非拿主金鑰，錯誤裡不指名引擎。其他路由的呼叫端自己指定了模型。"""
    documents = request.url.path.startswith(documents_api.PATH)
    return veiled(message) if documents and not getattr(request.state, "master", False) else message


@app.exception_handler(HTTPException)
def http_error(request: Request, error: HTTPException):
    return error_response(error.status_code, for_caller(request, error.detail), error.headers)


@app.exception_handler(RequestValidationError)
def invalid(request: Request, error: RequestValidationError):
    first = error.errors()[0]
    said = f"{'.'.join(str(part) for part in first['loc'][1:])}: {first['msg']}"
    # 欄位不合法時可能還沒認出呼叫端：文件路徑一律不列出引擎名稱
    return error_response(422, veiled(said) if request.url.path.startswith(documents_api.PATH) else said)


@app.exception_handler(Rejected)
def rejected(request: Request, error: Rejected):
    return error_response(error.status, for_caller(request, error.message))


@app.exception_handler(Overloaded)
def overloaded(_: Request, error: Overloaded):
    return error_response(429, str(error), {"Retry-After": str(error.retry_after)})


@app.exception_handler(WorkerFailed)
def worker_failed(_: Request, error: WorkerFailed):
    return error_response(503, str(error))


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
            "native": {"build": native().build_id[:12], "operations": native().versions},
            "auto_router": dict(_route_stats),
            "documents": {"unfinished": app.state.documents.store.active()}}
    if state["inference"]:  # 它停擺時 worker 在 CPU 上讀，服務維持運作
        body["inference"] = "running" if state["inference"].alive() else "down"
    return JSONResponse(body, status_code=503 if failed else 200)


@app.get("/v1/models")
async def list_models(request: Request):
    if request.headers.get("x-gateway-route") == "models":
        bifrost = request.headers.get("x-bifrost-url", "").rstrip("/")
        if not bifrost.startswith("http://127.0.0.1:"):
            raise HTTPException(503, "gateway upstream not configured")
        from documents.identity import KEY_HEADERS, LOCAL_PROVIDER_PREFIXES, _OPENER

        sent = {k: v for k in (*KEY_HEADERS, "x-bf-vk") if (v := request.headers.get(k))}
        if not sent:
            raise HTTPException(401, "an API key is required")

        def _fetch() -> tuple[int, dict]:
            req = urllib.request.Request(bifrost + "/v1/models", headers=sent)
            try:
                with _OPENER.open(req, timeout=10) as reply:
                    return reply.status, json.load(reply)
            except urllib.error.HTTPError as err:
                return err.code, {}
            except (OSError, ValueError):
                return 0, {}

        status, body = await asyncio.to_thread(_fetch)
        if status in (401, 403):
            raise HTTPException(status, "invalid API key")
        if status != 200:
            raise HTTPException(503, "the gateway cannot list models, retry later")
        ids: set[str] = set()
        for item in body.get("data", []):
            mid = str(item.get("id", ""))
            for prefix in LOCAL_PROVIDER_PREFIXES:
                if mid.startswith(prefix):
                    mid = mid.removeprefix(prefix)
                    break
            if mid:
                ids.add(mid)
        return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in sorted(ids)]}
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "local"} for name in MODELS]}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    async with bodies.admit(request) as place:
        body = await read_request(request, place, ChatRequest)
        reply = await answer(body, request)
    if body.stream:
        return StreamingResponse(completions.events(reply, body.stream_options),
                                 media_type=completions.STREAM_TYPE, headers=completions.STREAM_HEADERS)
    return reply


def refuse_options(name: str, task: str, annotation: Annotation | None, stamp_fields: Sequence[str],
                   entities: Sequence[str]) -> None:
    """所要求而此模型在此 task 做不到者，在讀任何頁面前。"""
    if annotation and task != "kv" and not structured(name, task):
        raise HTTPException(400, f"{name} finds no fields with task {task}; use pp-ocr or hybrid-ocr "
                                 "with markdown or json, or hybrid-ocr or sikadeer-ocr with kv")
    if stamp_fields and not structured(name, task):
        raise HTTPException(400, "stamp_fields works with pp-ocr and hybrid-ocr on the markdown and json tasks")
    if entities and (name not in ("pp-ocr", "hybrid-ocr") or needs_full(name, task)):
        raise HTTPException(400, "redact_entities works with pp-ocr and hybrid-ocr on the text, markdown and json tasks")


def read_options(name: str, task: str, banned: str, char_boxes: bool, dewarp: bool) -> ReadOptions:
    """對讀取本身的要求；只有行讀取器做得到。"""
    asked = ReadOptions(banned, char_boxes, dewarp)
    if asked != ReadOptions() and (name not in ("pp-ocr", "hybrid-ocr") or needs_full(name, task)):
        raise HTTPException(400, "banned_chars, char_boxes and dewarp=false work with pp-ocr and hybrid-ocr on the text, "
                                 "markdown and json tasks")
    return asked


async def prepare_document(request: Request, model: str, task: str | None,
                           fields: dict[str, object]) -> tuple[str, dict[str, object]]:
    """檢查 /v1/documents 上傳的讀取選項 -> (task, 隨工作保留的選項)。`fields` 是檔案與工作本身欄位以外的表
    單欄位。"""
    given = dict(fields)
    schema = given.get("document_annotation_format")
    if isinstance(schema, str):
        try:
            given["document_annotation_format"] = json.loads(schema) if schema.strip() else None
        except ValueError:
            raise HTTPException(422, "document_annotation_format: a JSON object") from None
    ignored = options.without_effect({name: value for name, value in given.items()
                                      if name not in DocumentOptions.model_fields})
    try:
        body = DocumentOptions.model_validate({name: value for name, value in given.items() if name in DocumentOptions.model_fields
                                          and value is not None} | {"model": model, "task": task})
    except ValidationError as error:
        raise invalid_fields(error) from error
    if task == "redact":
        return task, await prepare_redaction(request, body, {k: v for k, v in given.items() if v is not None})
    misplaced = [name for name in PAINTING if name in given]
    if misplaced:
        raise HTTPException(400, f"{', '.join(misplaced)} works with task redact")
    wanted = body.document_annotation_format
    annotation = Annotation(wanted) if wanted and wanted != {"type": "text"} else None
    if task is None:
        plain = model in ("apple-vision", "auto-ocr")
        task = "markdown" if (annotation or body.stamp_fields) and not plain else "text"
        if annotation and task == "markdown" and not structured(model, task):
            task = "kv"  # 完整模型唯一能找欄位的 task
    refuse_options(model, task, annotation, body.stamp_fields, body.redact_entities)
    read_options(model, task, body.banned_chars, body.char_boxes, body.dewarp)
    if body.redact_entities:
        await run_fast(jobs.unknown_entities, body.redact_entities, request)
    kept: dict[str, object] = {}
    if annotation:
        kept["document_annotation_format"] = wanted
    for name in ("stamp_fields", "redact_entities", "banned_chars", "char_boxes"):
        if value := getattr(body, name):
            kept[name] = value
    if not body.dewarp:
        kept["dewarp"] = False
    if ignored:
        kept["ignored"] = ignored
    return task, kept


def model_of(body: ChatRequest) -> str:
    name = body.model.removeprefix("openai/")
    if name not in MODELS:
        raise HTTPException(404, f"unknown model {body.model}; available: {', '.join(MODELS)}")
    return name


async def read_one(body: ChatRequest, source, request: Request, stamp_fields: Sequence[str] = (),
                   entities: Sequence[str] = ()) -> dict:
    """以影像位元組、data URI 或 PageRef 給出的一頁，用呼叫端要求的引擎與 task 讀取。`entities`：要在該讀取中找出的個
    資類型。"""
    name = model_of(body)
    started = time.perf_counter()
    native_docs = name == "apple-vision" and body.task in ("markdown", "json") and jobs.vision.vision_docs_available()
    layout = structured(name, body.task)
    if body.task != "text" and name not in ("hybrid-ocr", "sikadeer-ocr") and not layout and not native_docs:
        raise HTTPException(400, f"{name} cannot do task {body.task}; use hybrid-ocr or sikadeer-ocr")
    options = read_options(name, body.task, body.banned_chars, body.char_boxes or bool(entities), body.dewarp)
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
    if layout and not single_pass:
        result = await run_fast(jobs.describe, (source, result, body.task, stamp_fields), request)
    if looks_like(result.get("lines", [])):
        if found := await run_fast(jobs.invoices, (source, result), request):
            result["invoices"] = found
    if entities:
        result["redactions"] = await run_fast(jobs.personal_data, (source, result, entities), request)
        if not body.char_boxes:  # 讀它們是為了放置框
            for line in result["lines"]:
                line.pop("chars", None)
    result.update(engine=name, width=width, height=height, seconds=round(time.perf_counter() - started, 3))
    return result


def schema_wanted(body: ChatRequest) -> tuple[ChatRequest, Annotation | None]:
    """json_schema 型別的 `response_format` 要求表單欄位：答案為由讀到欄位填入的物件，如文件 API 的
    `document_annotation`。"""
    wanted = body.response_format
    if not wanted or wanted.type != "json_schema":
        return body, None
    name = model_of(body)
    annotation = Annotation(wanted.model_dump(), "response_format")
    if "task" not in body.model_fields_set:  # 欄位來自版面模型，否則來自完整模型
        body = body.model_copy(update={"task": "markdown" if structured(name, "markdown") else "kv"})
    if name in ("apple-vision", "auto-ocr") or body.task != "kv" and not structured(name, body.task):
        raise HTTPException(400, f"{name} finds no fields with task {body.task}; use pp-ocr or hybrid-ocr with "
                                 "markdown or json, or hybrid-ocr or sikadeer-ocr with kv")
    return body, annotation


def annotated(annotation: Annotation, result: dict, uri: str, task: str) -> tuple[str, list[dict]]:
    """-> (物件的 JSON, 警告)"""
    data = upload.decode_uri(uri)
    out = document.ocr([result], media_type(data[:16]) or "application/octet-stream", data, task)
    found, warnings = annotation.fill(out["pages"])
    return json.dumps(found, ensure_ascii=False), out["warnings"] + warnings


async def answer(body: ChatRequest, request: Request) -> dict:
    model_of(body)
    urls = [
        part.image_url["url"] if isinstance(part.image_url, dict) else part.image_url
        for message in body.messages if isinstance(message.content, list)
        for part in message.content if part.type == "image_url" and part.image_url
    ]
    if len(urls) != 1:
        raise HTTPException(400, f"exactly one image per request, got {len(urls)}")
    body, annotation = schema_wanted(body)
    result = await read_one(body, urls[0], request)
    name = result["engine"]

    extra = {}
    if annotation:
        content, warnings = await asyncio.to_thread(annotated, annotation, result, urls[0], body.task)
        if warnings:  # 需要人查看的欄位；沒有它們物件看起來像已確認
            extra["warnings"] = warnings
    elif body.response_format and body.response_format.type == "json_object":
        content = await asyncio.to_thread(json.dumps, result, ensure_ascii=False)
    else:
        content = result["text"]
    return completions.completion(name, content, "length" if result.get("stop") in ("cap", "loop") else "stop", **extra)
