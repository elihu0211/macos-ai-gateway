"""The full SikaDeer-OCR: vision encoder, projector and Barbet 1B decoder.

It generates text token by token, so it can write what a sentence ought to say instead of what is on
the paper. The cascade therefore gives it only the lines the CTC readers dispute, and marks its
reading unless one of them agrees. Page-level reading is for layout and field extraction.
"""
from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, cast

import numpy as np
import torch
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read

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

    def read(self, image: np.ndarray, task: str = "text") -> dict:
        """RGB page -> {text, stop, status?}."""
        with self._job():
            if task == "text":
                # not read(task="text"): on white paper it re-checks line by line and splits widely
                # spaced handwriting into single characters
                text, info = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [image], "text"))[0]
                return {"text": text, "stop": info["stop"]}
            result = read(self.model, self.charset, image, task=task)
        output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
        if "status" in result:
            output["status"] = result["status"]
        return output
