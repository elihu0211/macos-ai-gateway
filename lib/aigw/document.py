"""`document.v1`: one structure for what was read on a page and for what was painted out of it, see
docs/en/document-format.md. Built from the results the services already make; standard library only."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

SCHEMA = "document.v1"
_MARK = re.compile(r"⟦([^⟦⟧|]*)\|([^⟦⟧]*)⟧")


def _source(uri: str, pages: int) -> dict[str, Any]:
    head, _, payload = uri.partition(",")
    try:
        digest = hashlib.sha256(base64.b64decode(payload)).hexdigest()
    except (binascii.Error, ValueError):
        digest = None
    return {"media_type": head.removeprefix("data:").removesuffix(";base64"), "sha256": digest, "page_count": pages}


def _document(model: str, source: dict[str, Any], pages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "id": None, "status": "completed", "model": model, "source": source, "pages": pages,
            "review": [], "redactions": [], "output": None, "warnings": [], **extra}


def _page(number: int, width: int, height: int, **extra: Any) -> dict[str, Any]:
    return {"page": number, "status": "ok", "width": width, "height": height, "rotation": 0, "text": None,
            "markdown": None, "lines": [], "blocks": [], "fields": [], "model_versions": {}, "error": None, **extra}


def _inside(box: Sequence[float], region: Sequence[float]) -> float:
    """The share of `box` that lies in `region`."""
    across = min(box[2], region[2]) - max(box[0], region[0])
    down = min(box[3], region[3]) - max(box[1], region[1])
    area = (box[2] - box[0]) * (box[3] - box[1])
    return across * down / area if across > 0 and down > 0 and area > 0 else 0.0


def _blocks(regions: Sequence[Mapping[str, Any]], lines: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{"id": f"p1-b{number}", "type": region["type"], "bbox": region["bbox"],
                                     "line_ids": [], "html": region.get("html")}
                                    for number, region in enumerate(regions, 1)]
    for line in lines:
        shares = [_inside(line["bbox"], block["bbox"]) for block in blocks]
        if shares and max(shares) >= 0.5:
            blocks[shares.index(max(shares))]["line_ids"].append(line["id"])
    return blocks


def _fields(text: str, width: int, height: int, turned: bool) -> list[dict[str, Any]]:
    """The fields of `task=kv`. Their boxes run from 0 to 999 on the upright page, so a turned page has none here."""
    try:
        found: list[Mapping[str, Any]] = json.loads(text)["fields"]
        out: list[dict[str, Any]] = []
        for field in found:
            value = str(field["value"])
            unsure = _MARK.fullmatch(value)
            box: Any = field.get("bbox")
            scaled = None if turned or not box else [round(box[0] * width / 999), round(box[1] * height / 999),
                                                     round(box[2] * width / 999), round(box[3] * height / 999)]
            out.append({"key": field["key"], "value": unsure[1] if unsure else value, "bbox": scaled,
                        "review": unsure is not None})
        return out
    except (ValueError, KeyError, TypeError, IndexError):
        return []


def ocr(result: Mapping[str, Any], uri: str, task: str) -> dict[str, Any]:
    """The `json_object` content of an OCR reading of one image -> a document."""
    width, height = result["width"], result["height"]
    read: Sequence[Mapping[str, Any]] = result.get("lines", [])
    lines: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    for number, line in enumerate(read, 1):
        disputed = line.get("status") == "review"
        lines.append({"id": f"p1-l{number}", "text": line["text"], "confidence": line.get("confidence"),
                      "review": disputed, "bbox": line["bbox"], "polygon": line.get("polygon"), "writing": None,
                      **({"chars": line["chars"]} if "chars" in line else {})})
        if disputed:
            review.append({"page": 1, "line_id": f"p1-l{number}", "reason": "readers_disagree",
                           "alternatives": [{"text": reading["text"], "source": source}
                                            for source, reading in line.get("readings", {}).items()]})
    content: str = result["text"]
    if "lines" in result:
        text = "\n".join(line["text"] for line in lines)
    else:  # the full model: no lines, and its doubts are marks in the text
        text = _MARK.sub(r"\1", content)
        review += [{"page": 1, "line_id": None, "reason": "readers_disagree",
                    "alternatives": [{"text": found[1], "source": None}, {"text": found[2], "source": None}]}
                   for found in _MARK.finditer(content)]
    warnings = [{"page": 1, "code": "truncated"}] if result.get("stop", "eos") != "eos" else []
    if result.get("decoder") in ("busy", "failed", "absent"):
        warnings.append({"page": 1, "code": f"decoder_{result['decoder']}"})
    page = _page(1, width, height, rotation=result.get("rotation", 0), text=None if task == "kv" else text,
                 markdown=content if task == "markdown" else None, lines=lines,
                 blocks=_blocks(result.get("regions", []), lines),
                 fields=_fields(content, width, height, bool(result.get("rotation"))) if task == "kv" else [],
                 model_versions=result.get("model_versions", {}))
    return _document(result["engine"], _source(uri, 1), [page], review=review, warnings=warnings)


def redacted(result: Mapping[str, Any], uri: str) -> dict[str, Any]:
    """The answer of the de-identification service -> a document. Places only: nothing that was read is in it."""
    reports: list[Mapping[str, Any]] = result["pages"] or [{"page": 1, "width": result["width"],
                                                            "height": result["height"], "review": result["review"],
                                                            "truncated": result["truncated"]}]
    warnings = [{"page": report["page"], "code": code} for report in reports
                for code, holds in (("truncated", report["truncated"]), ("unsettled_lines", report["review"] > 0))
                if holds]
    produced: str | None = result["image"] or result["pdf"]
    output = None
    if produced is not None:
        output = {"media_type": "image/png" if result["image"] else "application/pdf", "data": produced}
    return _document(
        "redact", _source(uri, len(reports)), [_page(r["page"], r["width"], r["height"]) for r in reports],
        redactions=[{"page": f.get("page", 1), "type": f["type"], "source": f["source"], "bbox": f["box"]}
                    for f in result["findings"]],
        output=output, warnings=warnings)
