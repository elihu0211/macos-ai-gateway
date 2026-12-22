"""Reader A: PP-OCRv6 recognition (CTC) with ONNX Runtime on the CPU, or with `coreml` enabled on the GPU.
Input height 48, dynamic width."""
from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from config import Coreml
from pipeline.fixed_shapes import on_gpu
from pipeline.detector import cpu_session, infer, read_yaml, split_wide
from pipeline.versions import version_of
from recognizers.base import LineRead, banned_indices, frames_to_text, is_simplified


class PPOCRv6Reader:
    name = "pp_ocrv6"

    def __init__(self, folder: Path, threads: int, height: int = 48, max_ratio: float = 40.0, batch: int = 8,
                 traditional_only: bool = False, coreml: Coreml | None = None):
        characters = read_yaml(folder / "inference.yml")["PostProcess"]["character_dict"]
        self.table = [""] + [str(c) for c in characters] + [" "]
        self.height, self.max_ratio, self.batch = height, max_ratio, batch
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)
        # The GPU takes `rec_batch` lines a call, at one of the widths, so that it sees a handful of shapes only. Core ML
        # keeps buffers for every shape that grow with the batch, and a larger batch hardly reads a line any faster.
        self.gpu_batch = coreml.rec_batch if coreml else batch
        self.gpu = on_gpu(folder / "inference.onnx", self.session,
                          [(self.gpu_batch, 3, height, w) for w in coreml.rec_widths], coreml) if coreml else None
        # the model is multilingual and writes Simplified forms on poor Traditional pages
        self.banned = [i for i, c in enumerate(self.table) if traditional_only and len(c) == 1 and is_simplified(c)]
        self.requested: dict[str, list[int]] = {}  # classes of the characters a caller banned, by the string it sent

    def classes(self, banned: str) -> list[int]:
        """Classes that never win: Simplified forms (when configured) and the characters of this request."""
        if not banned:
            return self.banned
        if banned not in self.requested:
            if len(self.requested) >= 16:  # callers send one list; a stream of different ones is not worth keeping
                self.requested.clear()
            self.requested[banned] = sorted({*self.banned, *banned_indices(self.table, banned)})
        return self.requested[banned]

    def probabilities(self, tensor: np.ndarray) -> np.ndarray:
        """Per frame class probabilities of a (lines, 3, height, canvas) batch, as many frames as the canvas gives."""
        lines, canvas = tensor.shape[0], tensor.shape[3]
        bucket = self.gpu.fit((self.gpu_batch, *tensor.shape[1:])) if self.gpu and lines <= self.gpu_batch else None
        if self.gpu and bucket:
            padded = np.zeros(bucket, np.float32)
            padded[:lines, :, :, :canvas] = tensor
            out = self.gpu.run(padded)
            return out[:lines, :math.ceil(out.shape[1] * canvas / bucket[3])]
        return infer(self.session, {self.session.get_inputs()[0].name: tensor})[0]

    def read(self, lines: Sequence[np.ndarray], banned: str = "") -> list[LineRead]:
        """Horizontal RGB line images -> one reading each. Lines of similar width share a batch.
        banned: characters this call may not write, on top of the configured ones."""
        pieces = [(owner, piece) for owner, line in enumerate(lines) for piece in split_wide(line, self.max_ratio)]
        widths = [max(16, math.ceil(self.height * p.shape[1] / p.shape[0])) for _, p in pieces]
        order = sorted(range(len(pieces)), key=widths.__getitem__)
        read: list[LineRead] = [LineRead()] * len(pieces)
        # a line is padded to the widest of its batch, and padding lowers the confidence: the GPU's small batches pad less
        size = self.gpu_batch if self.gpu else self.batch
        for start in range(0, len(order), size):
            part = order[start:start + size]
            canvas = max(320, max(widths[k] for k in part))
            tensor = np.zeros((len(part), 3, self.height, canvas), np.float32)
            for row, k in enumerate(part):
                resized = cv2.resize(pieces[k][1][:, :, ::-1], (widths[k], self.height))  # the model expects BGR
                tensor[row, :, :, :widths[k]] = (resized.astype(np.float32) / 255 - 0.5).transpose(2, 0, 1) / 0.5
            probabilities = self.probabilities(tensor)
            probabilities[:, :, self.classes(banned)] = 0  # these classes never win
            for row, k in enumerate(part):
                frames = probabilities[row][:math.ceil(probabilities.shape[1] * widths[k] / canvas)]
                best = frames.argmax(1)
                read[k] = frames_to_text(best.tolist(), frames[np.arange(len(best)), best].tolist(), self.table)
        out = [LineRead() for _ in lines]
        spans: list[list[tuple[float, float]]] = [[] for _ in lines]
        offsets = [0] * len(lines)  # pixels of the line already laid out
        for (owner, line), piece in zip(pieces, read):
            width = line.shape[1]
            spans[owner].extend((offsets[owner] + low * width, offsets[owner] + high * width)
                                for low, high in piece.spans)
            offsets[owner] += width
            out[owner] = out[owner] + piece
        whole = []
        for reading, found, total in zip(out, spans, offsets):
            shares = tuple((low / total, high / total) for low, high in found) if total else ()
            whole.append(LineRead(reading.text, reading.confidences, shares if len(shares) == len(reading.text) else ()))
        return whole
