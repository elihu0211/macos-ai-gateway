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
# A line read with less confidence than this is for a person to check. Measured on pp-ocr, see "Low confidence" in
# docs/en/ocr-evaluation.md. Apple Vision has a scale of its own (0.3, 0.5, 1) and is left out.
LOW_CONFIDENCE = 0.5
_WITH_LIMIT = ("pp-ocr", "hybrid-ocr")
_MARK = re.compile(r"⟦([^⟦⟧|]*)\|([^⟦⟧]*)⟧")


def _source(kind: str, data: bytes, pages: int) -> dict[str, Any]:
    return {"media_type": kind, "sha256": hashlib.sha256(data).hexdigest(), "page_count": pages}


def _source_of(uri: str, pages: int) -> dict[str, Any]:
    head, _, payload = uri.partition(",")
    try:
        data = base64.b64decode(payload)
    except (binascii.Error, ValueError):
        data = b""
    return _source(head.removeprefix("data:").removesuffix(";base64"), data, pages)


def _document(model: str, source: dict[str, Any], pages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "id": None, "status": "completed", "model": model, "source": source, "pages": pages,
            "review": [], "redactions": [], "output": None, "warnings": [], **extra}


def _page(number: int, width: int, height: int, **extra: Any) -> dict[str, Any]:
    return {"page": number, "status": "ok", "width": width, "height": height, "rotation": 0, "quality": None,
            "text": None, "markdown": None, "lines": [], "blocks": [], "fields": [], "model_versions": {},
            "error": None, **extra}


def _inside(box: Sequence[float], region: Sequence[float]) -> float:
    """The share of `box` that lies in `region`."""
    across = min(box[2], region[2]) - max(box[0], region[0])
    down = min(box[3], region[3]) - max(box[1], region[1])
    area = (box[2] - box[0]) * (box[3] - box[1])
    return across * down / area if across > 0 and down > 0 and area > 0 else 0.0


def _sheet(part: Mapping[str, Any]) -> dict[str, int]:
    """Which sheet something is on, where sheets of paper lie on one another."""
    return {"sheet": part["sheet"]} if part.get("sheet") else {}


def _reason(line: Mapping[str, Any]) -> str:
    """Why a person has to look at a line. What covers it comes first: no reader can know what is underneath."""
    if line.get("stamp") == "over":
        return "under_stamp"
    if line.get("cut_off"):
        return "cut_off"
    return "readers_disagree" if line.get("status") == "review" else line["contradicted"]


def _blocks(at: int, regions: Sequence[Mapping[str, Any]],
            lines: Sequence[Mapping[str, Any]], found: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`found`: the same lines as the engine gave them."""
    blocks: list[dict[str, Any]] = [{"id": f"p{at}-b{number}", "type": region["type"], "bbox": region["bbox"],
                                     "line_ids": [], "html": region.get("html"), **_sheet(region)}
                                    for number, region in enumerate(regions, 1)]
    for line, read in zip(lines, found):
        # a note lies over a block of its sheet, and an upper sheet over one of the lowest: the place alone does not tell
        shares = [_inside(line["bbox"], block["bbox"])
                  if (block["type"] == "note") == bool(read.get("note")) and _sheet(block) == _sheet(line) else 0.0
                  for block in blocks]
        if shares and max(shares) >= 0.5:
            blocks[shares.index(max(shares))]["line_ids"].append(line["id"])
    return blocks


def _fields(text: str, width: int, height: int, turned: bool) -> list[dict[str, Any]] | None:
    """The fields of `task=kv`, None when the model's output cannot be taken apart. Their boxes run from 0 to 999 on
    the upright page, so a turned page has none here."""
    try:
        found: list[Mapping[str, Any]] = json.loads(text)["fields"]
        out: list[dict[str, Any]] = []
        for field in found:
            value = str(field["value"])
            unsure = _MARK.fullmatch(value)
            box: Any = field.get("bbox")
            scaled = None if turned or not box else [round(box[0] * width / 999), round(box[1] * height / 999),
                                                     round(box[2] * width / 999), round(box[3] * height / 999)]
            out.append({"key": field["key"], "value": unsure[1] if unsure else value, "confidence": None,
                        "bbox": scaled, "review": unsure is not None})
        return out
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def ocr(results: Sequence[Mapping[str, Any]], kind: str, data: bytes, task: str,
        numbers: Sequence[int] | None = None, count: int | None = None,
        stamp_fields: Sequence[str] = ()) -> dict[str, Any]:
    """The readings of the pages of one file, each as the `json_object` content of the chat endpoint -> a document.
    `numbers` and `count`: which pages of the file they are, and how many it has; omitted: all of them.
    `stamp_fields`: the places that were looked at for a stamp; with any, the document has `stamps` and `stamp_checks`."""
    numbers = numbers or range(1, len(results) + 1)
    read = [_read_page(at, result, task) for at, result in zip(numbers, results)]
    stamps = _stamps(numbers, results, stamp_fields) if stamp_fields else {}
    return _document(results[0]["engine"], _source(kind, data, count or len(read)), [page for page, _, _ in read],
                     review=[entry for _, review, _ in read for entry in review],
                     warnings=[entry for _, _, warnings in read for entry in warnings], **stamps)


def _stamps(numbers: Sequence[int], results: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> dict[str, Any]:
    """Every stamp found, and one check for each field. A label found in several places, also on several pages, stands
    for all of them: the check is that of the first one without a stamp."""
    found = [{"id": f"p{at}-s{number}", "page": at, "bbox": stamp["bbox"], "color": stamp["color"],
              "confidence": None}
             for at, result in zip(numbers, results) for number, stamp in enumerate(result.get("stamps", []), 1)]
    checks: list[dict[str, Any]] = []
    for field in dict.fromkeys(fields):
        places: list[Mapping[str, Any]] = [{**place, "page": at} for at, result in zip(numbers, results)
                                           for place in result.get("stamp_places", []) if place["field"] == field]
        surest = min((place["way"] for place in places), default=0)
        places = [place for place in places if place["way"] == surest]
        if not places:
            checks.append({"field": field, "status": "unknown", "page": None, "label": None, "bbox": None,
                           "stamp_ids": [], "review": True})
            continue
        place = min(places, key=lambda place: ("missing", "unknown", "stamped").index(place["status"]))
        checks.append({"field": field, "status": place["status"], "page": place["page"], "label": place["label"],
                       "bbox": place["bbox"], "stamp_ids": [f"p{place['page']}-s{at + 1}" for at in place["stamps"]],
                       "review": place["status"] != "stamped"})
    return {"stamps": found, "stamp_checks": checks}


def _doubtful(engine: str | None, read: Mapping[str, Any]) -> bool:
    """Whether the confidence of a line or a field alone is reason enough to have it checked."""
    confidence = read.get("confidence")
    return engine in _WITH_LIMIT and confidence is not None and confidence < LOW_CONFIDENCE


def _read_page(at: int, result: Mapping[str, Any],
               task: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """(the page, its review entries, its warnings)"""
    width, height = result["width"], result["height"]
    read: Sequence[Mapping[str, Any]] = result.get("lines", [])
    lines: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    for number, line in enumerate(read, 1):
        disputed = line.get("status") == "review" or "contradicted" in line
        doubtful = not disputed and _doubtful(result.get("engine"), line)
        # how the two readers compare: pp-ocr has one, and gives a line under a stamp the status `review` all the same
        status = line.get("status") if "readings" in line else None
        lines.append({"id": f"p{at}-l{number}", "text": line["text"], "confidence": line.get("confidence"),
                      "status": status, "review": disputed or doubtful, "bbox": line["bbox"],
                      "polygon": line.get("polygon"), "writing": None,
                      **({"chars": line["chars"]} if "chars" in line else {}), **_sheet(line)})
        if disputed:
            review.append({"page": at, "line_id": f"p{at}-l{number}",
                           "reason": _reason(line),
                           "alternatives": [{"text": reading["text"], "source": source}
                                            for source, reading in line.get("readings", {}).items()]})
        elif doubtful:
            review.append({"page": at, "line_id": f"p{at}-l{number}", "reason": "low_confidence", "alternatives": []})
    content: str = result["text"]
    if "lines" in result:
        text = "\n".join(line["text"] for line in lines)
    else:  # the full model: no lines, and its doubts are marks in the text
        text = _MARK.sub(r"\1", content)
        review += [{"page": at, "line_id": None, "reason": "readers_disagree",
                    "alternatives": [{"text": found[1], "source": None}, {"text": found[2], "source": None}]}
                   for found in _MARK.finditer(content)]
    warnings = [{"page": at, "code": "truncated"}] if result.get("stop", "eos") != "eos" else []
    warnings += [{"page": at, **warning} for warning in result.get("warnings", [])]
    if result.get("decoder") in ("busy", "failed", "absent"):
        warnings.append({"page": at, "code": f"decoder_{result['decoder']}"})
    # markdown and json bring theirs along; kv has them in its text
    fields = _fields(content, width, height, bool(result.get("rotation"))) if task == "kv" else [
        {**field, "review": field["review"] or _doubtful(result.get("engine"), field)} for field in result.get("fields", [])]
    if fields is None:
        warnings.append({"page": at, "code": "fields_unreadable"})
    page = _page(at, width, height, rotation=result.get("rotation", 0), quality=result.get("quality"),
                 text=None if task == "kv" else text,
                 markdown=content if task == "markdown" else None, lines=lines,
                 blocks=_blocks(at, result.get("regions", []), lines, read),
                 fields=fields or [],
                 model_versions=result.get("model_versions", {}))
    return page, review, warnings


def of_job(job: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A finished job of the documents API and its stored pages -> a document. A page that failed has no size."""
    pages: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for row in rows:
        if row["status"] == "completed" and row["result"]:
            page, doubts, noted = _read_page(row["number"], json.loads(row["result"]), job["task"])
            review += doubts
            warnings += noted
        else:
            error = {"type": "server_error", "code": "page_failed", "message": row["error"] or "not read",
                     "retryable": False, "retry_after": None}
            page = {**_page(row["number"], 0, 0), "status": "failed", "width": None, "height": None, "error": error}
        pages.append(page)
    source = {"media_type": job["media_type"], "sha256": job["sha256"], "page_count": job["pages"]}
    return {**_document(job["model"], source, pages, review=review, warnings=warnings),
            "id": job["id"], "status": job["status"]}


def redacted(result: Mapping[str, Any], uri: str) -> dict[str, Any]:
    """The answer of the de-identification service -> a document. Places only: nothing that was read is in it."""
    reports: list[Mapping[str, Any]] = result["pages"] or [{"page": 1, "width": result["width"],
                                                            "height": result["height"], "review": result["review"],
                                                            "truncated": result["truncated"],
                                                            "name_model": result.get("name_model")}]
    warnings = [{"page": report["page"], "code": code} for report in reports
                for code, holds in (("truncated", report["truncated"]), ("unsettled_lines", report["review"] > 0),
                                    ("names_unchecked", report.get("name_model") is False))
                if holds]
    produced: str | None = result["image"] or result["pdf"]
    output = None
    if produced is not None:
        output = {"media_type": "image/png" if result["image"] else "application/pdf", "data": produced}
    return _document(
        "redact", _source_of(uri, len(reports)), [_page(r["page"], r["width"], r["height"]) for r in reports],
        redactions=[{"page": f.get("page", 1), "type": f["type"], "source": f["source"], "bbox": f["box"]}
                    for f in result["findings"]],
        output=output, warnings=warnings)
