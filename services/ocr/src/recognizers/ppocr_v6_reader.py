"""Reader A: PP-OCRv6 recognition (CTC) with ONNX Runtime on the CPU, or with `coreml` enabled on the GPU.
Input height 48, dynamic width."""
from __future__ import annotations

import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from config import Coreml
from pipeline.detector import cpu_session, infer, read_yaml, split_wide
from pipeline.fixed_shapes import best_frames
from pipeline.inference import on_gpu
from pipeline.versions import version_of
from recognizers.base import LineRead, banned_indices, frames_to_text, simplified_indices

NARROWEST = 320  # the width PP-OCRv6 pads a shorter line to
# for cv2.LUT: what (level / 255 - 0.5) / 0.5 gives for each of the 256 levels of a pixel, to the last bit
LEVELS = (np.arange(256, dtype=np.float32) / 255 - 0.5) / 0.5


class PPOCRv6Reader:
    name = "pp_ocrv6"

    def __init__(self, folder: Path, threads: int, height: int = 48, max_ratio: float = 40.0, batch: int = 1,
                 traditional_only: bool = False, coreml: Coreml | None = None):
        characters = read_yaml(folder / "inference.yml")["PostProcess"]["character_dict"]
        self.table = [""] + [str(c) for c in characters] + [" "]
        self.height, self.max_ratio, self.batch, self.threads = height, max_ratio, batch, max(1, threads)
        self.version = version_of(folder / "inference.onnx")
        # One thread a call and several calls at once, like reader B: a line is too small to share out among its
        # threads, and this model takes several times as long for a line in a batch as for a line alone. So a call
        # is one line (`a_batch`) with one thread, and as many calls run at once as there are threads
        # (docs/en/architecture.md, "Inference")
        self.session = cpu_session(folder / "inference.onnx", 1)
        self.lanes = ThreadPoolExecutor(self.threads, thread_name_prefix="reader-a")
        # The GPU takes `rec_batch` lines a call, at one of the widths, so that it sees a handful of shapes only. Core ML
        # keeps buffers for every shape that grow with the batch, and a larger batch hardly reads a line any faster.
        self.gpu_batch = coreml.rec_batch if coreml else batch
        self.gpu = on_gpu(folder / "inference.onnx", self.session,
                          [(self.gpu_batch, 3, height, w) for w in coreml.rec_widths], coreml) if coreml else None
        # the model is multilingual and writes Simplified forms on poor Traditional pages
        self.banned = simplified_indices(self.table) if traditional_only else []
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

    def frames(self, tensor: np.ndarray, banned: list[int]) -> tuple[np.ndarray, np.ndarray]:
        """The winning class of every frame of a (lines, 3, height, canvas) batch and its probability, (lines, frames)
        each, as many frames as the canvas gives. The classes in `banned` never win."""
        read = self.gpu.read(tensor, banned) if self.gpu else None
        if read is not None:
            return read
        return best_frames(infer(self.session, {self.session.get_inputs()[0].name: tensor})[0], banned)

    def for_gpu(self, canvas: int) -> bool:
        """Whether the GPU reads lines of this canvas; the CPU reads the others."""
        return bool(self.gpu and self.gpu.fit((1, 3, self.height, canvas)))

    def canvas(self, width: int) -> int:
        """How wide the input for a line of this width is: its own width, at least NARROWEST, and with the GPU the
        width of the shape that holds it. The other lines have no say in it: padding changes what the model reads."""
        own = max(NARROWEST, width)
        bucket = self.gpu.fit((self.gpu_batch, 3, self.height, own)) if self.gpu else None
        return bucket[3] if bucket else own

    def calls(self, same: list[int]) -> list[list[int]]:
        """Lines of one canvas width -> the lines of each call: `batch` on the CPU, `rec_batch` on the GPU."""
        size = self.gpu_batch if self.gpu else max(1, self.batch)
        return [same[start:start + size] for start in range(0, len(same), size)]

    def read(self, lines: Sequence[np.ndarray], banned: str = "") -> list[LineRead]:
        """Horizontal RGB line images -> one reading each, whatever other lines are read with it: only lines with
        a canvas of the same width share a batch.
        banned: characters this call may not write, on top of the configured ones."""
        pieces = [(owner, piece) for owner, line in enumerate(lines) for piece in split_wide(line, self.max_ratio)]
        widths = [max(16, math.ceil(self.height * p.shape[1] / p.shape[0])) for _, p in pieces]
        by_canvas: dict[int, list[int]] = {}
        for k, width in enumerate(widths):
            by_canvas.setdefault(self.canvas(width), []).append(k)
        never = self.classes(banned)

        def read_together(call: tuple[int, list[int]]) -> list[LineRead]:
            canvas, part = call
            tensor = np.zeros((len(part), 3, self.height, canvas), np.float32)
            for row, k in enumerate(part):
                resized = cv2.LUT(cv2.resize(pieces[k][1], (widths[k], self.height)), LEVELS)
                tensor[row, :, :, :widths[k]] = resized[:, :, ::-1].transpose(2, 0, 1)  # the model expects BGR
            best, score = self.frames(tensor, never)
            found = []
            for row, k in enumerate(part):
                end = math.ceil(best.shape[1] * widths[k] / canvas)
                found.append(frames_to_text(best[row, :end].tolist(), score[row, :end].tolist(), self.table))
            return found

        calls = [(canvas, part) for canvas, same in sorted(by_canvas.items()) for part in self.calls(same)]
        on_gpu = [call for call in calls if self.for_gpu(call[0])]
        # the widest first: they take longest, and the threads then end closer together
        on_cpu = sorted((call for call in calls if call not in on_gpu), key=lambda call: -call[0])
        waiting = self.lanes.map(read_together, on_cpu)  # under way from here on
        read: list[LineRead] = [LineRead()] * len(pieces)
        # the GPU takes one call at a time: Core ML keeps buffers for each call that is under way
        for (_, part), found in (*zip(on_gpu, map(read_together, on_gpu)), *zip(on_cpu, waiting)):
            for k, reading in zip(part, found):
                read[k] = reading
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
