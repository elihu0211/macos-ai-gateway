"""The OCR API of Mistral, which is what the gateway's own /v1/ocr speaks: LiteLLM turns an upload into a `document`,
counts its pages from 0, and wants `index`, `markdown` and `usage_info` back. The answer stays a document.v1 object
with those fields added, so callers of either API read the same lines, boxes and doubts.

An option this service does not have is refused when the answer would lack a whole part, and otherwise named in
`warnings`; none is dropped in silence.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from annotation import Annotation

_INDEXES = re.compile(r"\s*\d{1,9}(\s*-\s*\d{1,9})?\s*(,\s*\d{1,9}(\s*-\s*\d{1,9})?\s*)*")
# what a language model would write about a picture; nothing here makes up text
DESCRIPTIONS = "bbox_annotation_format"
# `blocks` are in every answer that has a layout, and `id` only names the request
KEPT = ("include_blocks", "id")


class Source(BaseModel):
    """`document`: the file as a data URI, in the field its type names."""
    type: Literal["document_url", "image_url"]
    document_url: str | None = Field(default=None, description=(
        "data:application/pdf;base64,... for a PDF. No http(s) address"))
    image_url: str | None = Field(default=None, description=(
        "data:image/png;base64,... for an image. No http(s) address"))

    def uri(self) -> str:
        uri = self.document_url if self.type == "document_url" else self.image_url
        if not uri:
            raise HTTPException(422, f"document.{self.type}: a data URI is required")
        return uri


def one_based(pages: str | int | list[int] | None) -> str | None:
    """Mistral's page indexes, counted from 0 -> the same pages as this service writes them: [0, 2], "0-2,4" or 3."""
    if pages is None:
        return None
    if isinstance(pages, int):
        pages = [pages]
    spec = pages if isinstance(pages, str) else ",".join(map(str, pages))
    if not _INDEXES.fullmatch(spec):
        raise HTTPException(400, 'with `document`, pages are indexes and ranges from 0, such as "0-2,4" or [0, 1]')
    return re.sub(r"\d+", lambda index: str(int(index[0]) + 1), re.sub(r"\s", "", spec))


def without_effect(options: Mapping[str, Any]) -> list[str]:
    """The options of a request this service does not have. A default counts as not given."""
    asked = [name for name, value in options.items() if value and name not in KEPT and value != {"type": "text"}]
    if DESCRIPTIONS in asked:
        raise HTTPException(400, f"{DESCRIPTIONS} is not supported: pictures are not described; "
                                 "document_annotation_format returns the fields of a form")
    return asked


def _block(block: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, Any]:
    left, top, right, bottom = (round(at) for at in block["bbox"])
    return {**block, "top_left_x": left, "top_left_y": top, "bottom_right_x": right, "bottom_right_y": bottom,
            "content": block["html"] or "\n".join(texts[line] for line in block["line_ids"]),
            **({"image_id": block["id"]} if block["type"] == "image" else {})}


def answer(document: Mapping[str, Any], dpi: int, size: int, ignored: Sequence[str],
           annotation: Annotation | None = None) -> dict[str, Any]:
    """`document.v1` with the fields of Mistral's answer; `ignored` are the options that had no effect."""
    read: Sequence[Mapping[str, Any]] = document["pages"]
    pages: list[dict[str, Any]] = []
    for page in read:
        texts = {line["id"]: line["text"] for line in page["lines"]}
        pages.append({**page, "index": page["page"] - 1, "images": [],
                      # never null there: a task without Markdown gives the plain text
                      "markdown": page["markdown"] if page["markdown"] is not None else page["text"] or "",
                      "blocks": [_block(block, texts) for block in page["blocks"]],
                      "dimensions": {"dpi": dpi, "width": page["width"], "height": page["height"]}})
    warnings = [*document["warnings"], *({"page": read[0]["page"], "code": f"ignored_{name}"} for name in ignored)]
    annotated = None
    if annotation:
        filled, noted = annotation.fill(read)
        annotated = json.dumps(filled, ensure_ascii=False)  # a string there too
        warnings += noted
    return {**document, "pages": pages, "warnings": warnings, "document_annotation": annotated,
            "usage_info": {"pages_processed": len(pages), "doc_size_bytes": size}}
