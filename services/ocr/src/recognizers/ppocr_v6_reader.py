"""Reader A: PP-OCRv6 recognition (CTC) with ONNX Runtime on the CPU. Input height 48, dynamic width."""
from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np
import yaml

from pipeline.detector import cpu_session, split_wide
from recognizers.base import LineRead, frames_to_text, is_simplified


class PPOCRv6Reader:
    name = "pp_ocrv6"

    def __init__(self, folder: Path, threads: int, height: int = 48, max_ratio: float = 40.0, batch: int = 8,
                 traditional_only: bool = False):
        characters = yaml.safe_load((folder / "inference.yml").read_text(encoding="utf-8"))["PostProcess"]["character_dict"]
        self.table = [""] + [str(c) for c in characters] + [" "]
        self.height, self.max_ratio, self.batch = height, max_ratio, batch
        self.session = cpu_session(folder / "inference.onnx", threads)
        # the model is multilingual and writes Simplified forms on poor Traditional pages
        self.banned = [i for i, c in enumerate(self.table) if traditional_only and len(c) == 1 and is_simplified(c)]

    def read(self, lines: Sequence[np.ndarray]) -> list[LineRead]:
        """Horizontal RGB line images -> one reading each. Lines of similar width share a batch."""
        pieces = [(owner, piece) for owner, line in enumerate(lines) for piece in split_wide(line, self.max_ratio)]
        widths = [max(16, math.ceil(self.height * p.shape[1] / p.shape[0])) for _, p in pieces]
        order = sorted(range(len(pieces)), key=widths.__getitem__)
        read: list[LineRead] = [LineRead()] * len(pieces)
        for start in range(0, len(order), self.batch):
            part = order[start:start + self.batch]
            canvas = max(320, max(widths[k] for k in part))
            tensor = np.zeros((len(part), 3, self.height, canvas), np.float32)
            for row, k in enumerate(part):
                resized = cv2.resize(pieces[k][1][:, :, ::-1], (widths[k], self.height))  # the model expects BGR
                tensor[row, :, :, :widths[k]] = (resized.astype(np.float32) / 255 - 0.5).transpose(2, 0, 1) / 0.5
            probabilities = self.session.run(None, {self.session.get_inputs()[0].name: tensor})[0]
            probabilities[:, :, self.banned] = 0  # these classes never win
            for row, k in enumerate(part):
                frames = probabilities[row][:math.ceil(probabilities.shape[1] * widths[k] / canvas)]
                best = frames.argmax(1)
                read[k] = frames_to_text(best.tolist(), frames[np.arange(len(best)), best].tolist(), self.table)
        out = [LineRead() for _ in lines]
        for (owner, _), piece in zip(pieces, read):
            out[owner] = out[owner] + piece
        return out
