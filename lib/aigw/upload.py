"""A file sent to a service: as multipart/form-data, or inline in JSON as a base64 data URI.

Takes headers and the ASGI scope, not a Request: lib/ is type-checked against another environment's Starlette.
"""
from __future__ import annotations

import base64
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.requests import Request


def is_multipart(headers: Mapping[str, str]) -> bool:
    return headers.get("content-type", "").startswith("multipart/form-data")


async def read_form(scope: MutableMapping[str, Any], body: bytes,
                    lists: Sequence[str] = ()) -> tuple[dict[str, object], bytes]:
    """A multipart body, already read within the size limit -> (the other fields, the bytes of `file`).
    A field named in `lists` may be repeated, or given once with commas between its values."""
    async def replay() -> dict[str, object]:
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(scope, replay).form(max_files=1, max_fields=64)
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "file: a file is required")
        fields: dict[str, object] = {name: value for name, value in form.items() if name != "file"}
        for name in lists:
            if name in fields:
                fields[name] = [part.strip() for value in form.getlist(name) if isinstance(value, str)
                                for part in value.split(",") if part.strip()]
        return fields, await upload.read()
    finally:
        await form.close()


def decode_uri(uri: str) -> bytes:
    head, _, payload = uri.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise HTTPException(400, "file must be an inline data:...;base64, URI, or a multipart upload")
    try:
        return base64.b64decode(payload, validate=True)
    except ValueError as error:  # binascii.Error is one; text that is not ASCII raises another
        raise HTTPException(400, f"cannot decode file: {error}") from error
