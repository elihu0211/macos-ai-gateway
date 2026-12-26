"""The documents API: upload, follow, fetch and delete. See docs/en/documents-api.md."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, Security, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field
from starlette.datastructures import Headers

from aigw import document as document_v1
from aigw.images import DOCUMENT_TYPES, media_type
from aigw.queueing import Rejected
from documents.identity import Caller, Gateway
from documents.records import Signer, SigningError
from documents.render import MAX_SELECTION, parse_pages
from documents.results import as_json, as_markdown, as_text, document
from documents.scheduler import Scheduler
from documents.store import COMPLETED, FAILED, IdempotencyConflict, NotDeleted, Store

PATH = "/v1/documents"
Model = Literal["hybrid-ocr", "pp-ocr", "sikadeer-ocr", "apple-vision", "auto-ocr"]
Task = Literal["text", "markdown", "json", "kv"]
Status = Literal["queued", "processing", "completed", "failed"]
HEARTBEAT = 15.0
POLL_AFTER = 2  # seconds a caller waits before asking about an unfinished document again
log = logging.getLogger("uvicorn.error")


@dataclass
class Documents:
    """What the routes need; the service puts one on app.state.documents."""

    store: Store
    scheduler: Scheduler
    gateway: Gateway
    max_bytes: int
    max_active: int  # unfinished jobs of one caller
    max_queued: int  # unfinished jobs of everybody
    unavailable: Callable[[str, str], str | None]  # (model, task) -> why it cannot run now
    signer: Signer  # signs the records of deletions
    # (model, task) -> the full model reads the page itself, so the job waits in its lane
    full_model: Callable[[str, str], bool] = lambda model, task: model == "sikadeer-ocr" or task != "text"


class PageCount(BaseModel):
    total: int | None = Field(description="Unknown until the file has been opened")
    completed: int
    failed: int


class PageStatus(BaseModel):
    page: int
    status: Literal["pending", "processing", "completed", "failed"]
    review_lines: int
    error: str | None


class Document(BaseModel):
    id: str
    object: Literal["document"]
    status: Status
    model: Model
    task: Task
    filename: str
    bytes: int
    pages: PageCount
    page_status: list[PageStatus]
    review_lines: int = Field(description="Lines, or for sikadeer-ocr places, a person still has to check")
    error: str | None
    created_at: int
    updated_at: int
    expires_at: int = Field(description="Unix time after which the job and its results are deleted")


class ReviewLine(BaseModel):
    page: int
    line: int
    text: str = Field(description="The line, or the surroundings, with the uncertain part as ⟦a|b⟧")
    bbox: list[float] | None = Field(description="Null for results of sikadeer-ocr, which have no line boxes")


class DocumentResult(BaseModel):
    id: str
    object: Literal["document.result"]
    status: Status
    model: Model
    task: Task
    error: str | None = Field(description="Set when the document failed; the pages that were read are still here")
    pages: list[dict] = Field(description="Per page: page, status, error, text, lines and what the engine adds. A "
                                          "page that was read has model_versions: each model that read it and the "
                                          "SHA-256 prefix of its weights, null when that could not be told")
    review: list[ReviewLine]


class DeletionRecord(BaseModel):
    statement: str = Field(description="The signed text, itself JSON: parse it after checking the signature")
    signature: str = Field(description="SSH signature over the statement, namespace deletion-record")
    key_id: str = Field(description="Fingerprint of the public key that verifies it")


class Deleted(BaseModel):
    id: str
    object: Literal["document"]
    deleted: bool
    record: DeletionRecord | None = Field(description="Null when it could not be signed now; fetch it later")


class ErrorDetail(BaseModel):
    message: str
    type: str
    code: str = Field(description="Does not change between releases; branch on it, not on the message")
    retryable: bool
    retry_after: int | None = Field(description="Seconds, when the answer also has Retry-After")


class Error(BaseModel):
    error: ErrorDetail


def errors(*codes: int) -> dict:
    meaning = {400: "The request or the file has a problem", 401: "Invalid API key",
               403: "The key may not do this", 404: "No such document for this caller",
               409: "Not finished yet, nothing could be read, or not deleted yet", 413: "Too large",
               415: "Not a PDF or a supported image",
               422: "Invalid field, or an Idempotency-Key reused for a different request",
               429: "Too many unfinished documents", 500: "The file could not be deleted yet",
               503: "Model or gateway not available, or the record could not be signed"}
    return {code: {"model": Error, "description": meaning[code]} for code in codes}


bearer = HTTPBearer(auto_error=False, description="A virtual key of the gateway")
router = APIRouter(prefix=PATH, tags=["documents"])


def service(request: Request) -> Documents:
    return request.app.state.documents


async def current_caller(request: Request, documents: Documents = Depends(service),
                         _: object = Security(bearer)) -> Caller:
    return await documents.gateway.identify(request.headers)


def find(documents: Documents, document_id: str, caller: Caller) -> dict:
    # somebody else's document and a missing one look the same
    job = documents.store.get(document_id, caller.owner)
    if not job:
        raise HTTPException(404, "no such document")
    return job


def view(documents: Documents, job: dict) -> dict:
    return document(job, documents.store.page_states(job["id"]))


def signed(documents: Documents, statement: str) -> dict:
    return {"statement": statement, "signature": documents.signer.sign(statement),
            "key_id": documents.signer.key_id}


def save(source: BinaryIO, folder: Path, limit: int) -> tuple[Path, int, str, str]:
    """Copy the upload next to the store; returns (path, bytes, sha256, media type)."""
    digest, size, head = hashlib.sha256(), 0, b""
    handle, name = tempfile.mkstemp(dir=folder)
    path = Path(name)
    try:
        with os.fdopen(handle, "wb") as target:
            while chunk := source.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"file larger than {limit // 1024 // 1024} MB")
                head = head or chunk[:16]
                digest.update(chunk)
                target.write(chunk)
        if not size:
            raise HTTPException(400, "the file is empty")
        kind = media_type(head)
        if kind not in DOCUMENT_TYPES:
            raise HTTPException(415, "not a PDF, PNG, JPEG, TIFF, WebP or BMP file")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, size, digest.hexdigest(), kind


@router.post("", status_code=202, response_model=Document, summary="Upload a document",
             responses={202: {"headers": {"Retry-After": {
                 "description": "Seconds to wait before asking how far it is", "schema": {"type": "integer"}}}},
                 **errors(400, 401, 403, 413, 415, 422, 429, 503)})
async def create_document(
    response: Response,
    file: UploadFile = File(description="PDF, PNG, JPEG, TIFF, WebP or BMP"),
    model: Model = Form("hybrid-ocr"),
    task: Task = Form("text", description="apple-vision and auto-ocr read text only; kv needs hybrid-ocr or sikadeer-ocr"),
    dpi: int = Form(200, ge=72, le=300, description="Resolution PDF pages are rendered at"),
    pages: str | None = Form(None, max_length=MAX_SELECTION,
                             description='Pages to read, such as "1-3,5"; omitted: all'),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", min_length=1, max_length=255),
    caller: Caller = Depends(current_caller),
    documents: Documents = Depends(service),
):
    """Store the file and return at once. Pages are then read in the background, several at a time."""
    if task != "text" and model not in ("hybrid-ocr", "sikadeer-ocr") and (model != "pp-ocr" or task == "kv"):
        raise HTTPException(400, f"{model} cannot do task {task}; use hybrid-ocr or sikadeer-ocr")
    if not caller.may_use(model):
        raise HTTPException(403, f"this key may not use {model}")
    if pages is not None:
        try:
            parse_pages(pages)  # whether the file has these pages is known once it has been opened
        except Rejected as error:
            raise HTTPException(error.status, error.message) from error
    reason = documents.unavailable(model, task)
    if reason:
        raise HTTPException(503, reason)
    store = documents.store
    upload, size, sha, kind = await asyncio.to_thread(save, file.file, store.incoming, documents.max_bytes)
    asked = f"{sha}:{model}:{task}:{dpi}" + ("" if pages is None else f":{pages}")
    fingerprint = hashlib.sha256(asked.encode()).hexdigest()
    try:
        # a replay is answered even when the caller is at the limit: it adds no work
        job = store.replay(caller.owner, idempotency_key, fingerprint) if idempotency_key else None
        created = False
        if not job:
            if store.active(caller.owner) >= documents.max_active or store.active() >= documents.max_queued:
                raise HTTPException(429, "too many unfinished documents, retry later", {"Retry-After": "30"})
            lane = "full" if documents.full_model(model, task) else "dual" if model == "hybrid-ocr" else "fast"
            name = "".join(c for c in os.path.basename(file.filename or "") if c.isprintable())[:255] or "upload"
            job, created = store.create(caller.owner, upload, lane=lane, model=model, task=task, dpi=dpi,
                                        filename=name, media_type=kind, size=size, sha256=sha,
                                        fingerprint=fingerprint,
                                        idempotency_key=idempotency_key, page_selection=pages)
    except IdempotencyConflict:
        raise HTTPException(422, "this Idempotency-Key was used for a different request") from None
    finally:
        upload.unlink(missing_ok=True)  # gone already when the store took it over
    documents.scheduler.wake()
    response.headers["Location"] = f"{PATH}/{job['id']}"
    if not created:
        response.headers["Idempotent-Replayed"] = "true"
    if job["status"] not in (COMPLETED, FAILED):
        response.headers["Retry-After"] = str(POLL_AFTER)
    return view(documents, job)


@router.get("/{document_id}", response_model=Document, summary="Progress and state of every page",
            responses={200: {"headers": {"Retry-After": {
                "description": "Seconds to wait before asking again; only while the document is queued or processing",
                "schema": {"type": "integer"}}}}, **errors(401, 403, 404, 503)})
async def get_document(document_id: str, response: Response, caller: Caller = Depends(current_caller),
                       documents: Documents = Depends(service)):
    job = find(documents, document_id, caller)
    if job["status"] not in (COMPLETED, FAILED):
        response.headers["Retry-After"] = str(POLL_AFTER)
    return view(documents, job)


def event(name: str, data: dict, number: int | None = None) -> str:
    head = f"id: {number}\n" if number is not None else ""
    return f"{head}event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def follow(documents: Documents, document_id: str, owner: str, heartbeat: float = HEARTBEAT):
    """page: one finished page. progress: the counts changed. done: the final state; the stream ends.
    A new connection first replays what has happened so far, so nothing is lost on reconnect."""
    reported: set[int] = set()
    last = None
    yield "retry: 3000\n\n"
    while True:
        changed = documents.scheduler.changed(document_id)
        job = documents.store.get(document_id, owner)
        if not job:
            yield event("deleted", {"id": document_id})
            return
        state = view(documents, job)
        for page in state["page_status"]:
            if page["status"] in ("completed", "failed") and page["page"] not in reported:
                reported.add(page["page"])
                yield event("page", page)
        progress = {key: state[key] for key in ("id", "status", "pages", "review_lines")}
        if progress != last:
            last = progress
            yield event("progress", progress, len(reported))
        if job["status"] in (COMPLETED, FAILED):
            yield event("done", state)
            return
        try:
            await asyncio.wait_for(changed.wait(), heartbeat)
        except TimeoutError:
            yield ": keepalive\n\n"


@router.get("/{document_id}/events", summary="Progress as Server-Sent Events", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}},
                             "description": "Events page, progress, done and deleted"},
                       **errors(401, 403, 404, 503)})
async def document_events(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    find(documents, document_id, caller)  # answer 404 before the stream starts
    return StreamingResponse(follow(documents, document_id, caller.owner), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{document_id}/result", summary="The recognised text",
            responses={200: {"model": DocumentResult, "description": "JSON, plain text or Markdown, by `format`",
                             "content": {"text/plain": {"schema": {"type": "string"}},
                                         "text/markdown": {"schema": {"type": "string"}}}},
                       **errors(401, 403, 404, 409, 422, 503)})
async def document_result(document_id: str, format: Literal["json", "text", "markdown", "document.v1"] = "json",
                          caller: Caller = Depends(current_caller), documents: Documents = Depends(service)):
    job = find(documents, document_id, caller)
    if job["status"] not in (COMPLETED, FAILED):
        raise HTTPException(409, "the document is not finished; poll it or follow its events")
    pages = documents.store.pages(document_id)
    if not pages:  # it failed before any page: an empty result would look like an empty document
        raise HTTPException(409, f"nothing was read: {job['error']}")
    if format == "text":
        return PlainTextResponse(as_text(pages))
    if format == "markdown":
        return PlainTextResponse(as_markdown(job, pages), media_type="text/markdown; charset=utf-8")
    if format == "document.v1":
        return JSONResponse(document_v1.of_job(job, pages))
    return JSONResponse(as_json(job, pages))


@router.delete("/{document_id}", response_model=Deleted, summary="Cancel and delete",
               responses=errors(401, 403, 404, 500, 503))
async def delete_document(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    """Stops the remaining pages and removes the file and every result. Confirmed only when the file is gone,
    and then answered with the signed record of it."""
    try:
        found = documents.store.delete(document_id, caller.owner)
    except NotDeleted:
        documents.scheduler.cancel(document_id)
        raise HTTPException(500, "the results are deleted, but the file could not be; the service tries again every "
                                 "minute, and repeating this request tells whether it is gone") from None
    if not found:
        raise HTTPException(404, "no such document")
    documents.scheduler.cancel(document_id)
    record, statement = None, documents.store.record(document_id, caller.owner)
    if statement:
        try:
            record = await asyncio.to_thread(signed, documents, statement)
        except SigningError as error:  # the deletion happened all the same
            log.error("the record of document %s could not be signed: %s", document_id, error)
    return {"id": document_id, "object": "document", "deleted": True, "record": record}


@router.get("/{document_id}/deletion-record", response_model=DeletionRecord, summary="Signed record of a deletion",
            responses=errors(401, 403, 404, 409, 503))
async def deletion_record(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    """What was done to a document that is gone, deleted by a caller or expired, signed by this server."""
    statement = documents.store.record(document_id, caller.owner)
    if statement is None:
        if documents.store.pending_deletion(document_id, caller.owner):
            raise HTTPException(409, "the document has not been deleted; there is no record yet")
        raise HTTPException(404, "no such document")
    try:
        return await asyncio.to_thread(signed, documents, statement)
    except SigningError as error:
        log.error("the record of document %s could not be signed: %s", document_id, error)
        raise HTTPException(503, "the record could not be signed, retry later") from None


class DocumentsRouteOnly:
    """The gateway's documents route forwards without a key check, so through it only /v1/documents is
    served, however the path was spelled. The gateway adds the header; a caller cannot remove it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and "x-gateway-route" in Headers(scope=scope):
            path = scope["path"]
            if not (path == PATH or path.startswith(PATH + "/")):
                refusal = {"error": {"message": "not found", "type": "invalid_request_error"}}
                return await JSONResponse(refusal, 404)(scope, receive, send)
        await self.app(scope, receive, send)


class GuardUpload:
    """Check the key and the size while an upload arrives, before anything of it is parsed or stored."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != PATH or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        received, checked = 0, False

        async def refuse(message, error: HTTPException):
            # read the rest first: answering early only shows the caller a broken pipe
            while message.get("more_body"):
                message = await receive()
            raise error

        async def guarded():
            nonlocal received, checked
            message = await receive()
            if not checked:
                checked = True
                try:
                    await scope["app"].state.documents.gateway.identify(Headers(scope=scope))
                except HTTPException as error:
                    await refuse(message, error)
            received += len(message.get("body", b""))
            if received > self.limit:
                await refuse(message, HTTPException(413, f"upload larger than {self.limit // 1024 // 1024} MB"))
            return message

        await self.app(scope, guarded, send)
