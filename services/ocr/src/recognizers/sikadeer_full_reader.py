"""The full SikaDeer-OCR: vision encoder, projector and Barbet 1B decoder.

It generates text token by token, so it can write what a sentence ought to say instead of what is on
the paper. The cascade therefore gives it only the lines the CTC readers dispute, and marks its
reading unless one of them agrees. Page-level reading is for layout and field extraction.
"""
from __future__ import annotations

import contextlib
import json
import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np
import torch
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read, read_page_lines
from sikadeer_ocr.tasks import SCHEMA_VERSION, parse_structured

from pipeline.versions import version_of

DEVICES = ("auto", "cpu", "mps")


class SikaDeerFullReader:
    name = "sikadeer_full"

    def __init__(self, folder: Path, device: str = "cpu", threads: int = 8):
        if device not in DEVICES:
            raise ValueError(f"full.device must be one of {', '.join(DEVICES)}")
        if device == "auto":
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.device = device
        if device == "cpu":
            torch.set_num_threads(threads)
        # on the Apple GPU BF16 needs less memory and time than FP32; on the CPU it is the other way round
        self.dtype = torch.bfloat16 if device == "mps" else torch.float32
        self.version = version_of(folder / "model.safetensors")  # every weight of the release is in this one file
        self.model, self.charset = load(str(folder), device=device, dtype=self.dtype)

    @contextlib.contextmanager
    def _job(self):
        """Around every call of the model. Images arrive as FP32, so BF16 weights need autocast; and PyTorch keeps the
        GPU buffers of every size it has used, so without giving them back the process grows with each new page."""
        if self.device != "mps":
            yield
            return
        try:
            with torch.autocast("mps", dtype=self.dtype):
                yield
        finally:
            torch.mps.empty_cache()

    def read_lines(self, crops: list[np.ndarray]) -> list[str]:
        """Third reader for disputed line crops; crops of the same size share a batch.
        "" where the decoder ran into its limit or looped."""
        with self._job():
            results = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [np.ascontiguousarray(crop) for crop in crops], "text"))
        return [text.strip() if info["stop"] == "eos" else "" for text, info in results]

    def read_kv_fast(self, image: np.ndarray) -> dict:
        """Form fields without the slow line-by-line LLM reread. Caller verifies values with verify_kv()."""
        with self._job():
            text, info = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [image], "kv"))[0]
        obj, status = parse_structured("kv", text)
        if status == "invalid":
            try:
                listed = [field for field in json.loads(text)["fields"] if "value" in field]
            except (ValueError, KeyError, TypeError):
                listed = []
            if listed:
                repaired, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
                if repaired and repaired["fields"]:
                    obj, status = repaired, "repaired"
        return {"text": json.dumps(obj, ensure_ascii=False) if obj is not None else text,
                "stop": info["stop"], "status": status}

    def read(self, image: np.ndarray, task: str = "text") -> dict:
        """RGB page -> {text, stop, status?}."""
        with self._job():
            if task == "text":
                # not read(task="text"): on white paper it re-checks line by line and splits widely
                # spaced handwriting into single characters
                text, info = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [image], "text"))[0]
                return {"text": text, "stop": info["stop"]}
            result = read(self.model, self.charset, image, task=task)
            if task == "kv" and result.get("status") == "invalid":
                result = self._keep_whole_fields(result, image)
        output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
        if "status" in result:
            output["status"] = result["status"]
        return output

    def _keep_whole_fields(self, result: dict, image: np.ndarray) -> dict:
        """The model also lists lines that have no value, and the package then refuses every field with them, before it
        has checked any. Leave those lines out, and mark the values that the page read line by line does not have."""
        try:
            listed = [field for field in json.loads(result["text"])["fields"] if "value" in field]
        except (ValueError, KeyError, TypeError):
            return result
        found, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
        if not found or not found["fields"]:
            return result
        written = _bare(str(read_page_lines(self.model, image, self.charset)["text"]))
        for field in found["fields"]:
            field["source"] = "unknown"  # as the package does: its handwritten or printed is not reliable
            if _bare(field["value"]) not in written:
                field["value"] = f"⟦{field['value']}|?⟧"
        return {**result, "text": json.dumps(found, ensure_ascii=False), "status": "repaired"}


def _bare(text: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = curr
    return prev[-1]


def verify_kv(result: dict, reference_lines: Sequence[str]) -> dict:
    """Verify kv fields against reference OCR lines (e.g. from PP-OCRv6).
    Repairs invalid-with-valueless-entries outputs if possible; flags unconfirmed values with ⟦value|?⟧."""
    text = result.get("text", "")
    status = result.get("status", "valid")
    obj = None
    if status == "invalid":
        try:
            listed = [field for field in json.loads(text)["fields"] if "value" in field]
        except (ValueError, KeyError, TypeError):
            return result
        if not listed:
            return result
        repaired, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
        if not repaired or not repaired["fields"]:
            return result
        obj, status = repaired, "repaired"
    else:
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return result
        if not isinstance(obj, dict) or not isinstance(obj.get("fields"), list):
            return result
    norm_lines = [_bare(str(line)) for line in reference_lines]
    page_text = "".join(norm_lines)
    for field in obj["fields"]:
        field["source"] = "unknown"
        value = field.get("value", "")
        v = _bare(str(value))
        if v and v not in page_text and not any(
            v in ln or (ln and _edit_distance(v, ln) <= len(v) // 6) for ln in norm_lines
        ):
            field["value"] = f"⟦{value}|?⟧"
    return {**result, "text": json.dumps(obj, ensure_ascii=False), "status": status}
