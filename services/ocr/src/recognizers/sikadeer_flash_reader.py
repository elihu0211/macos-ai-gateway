"""Reader B: SikaDeer-Flash-OCR, the vision encoder and CTC head only, on the CPU.

No language model: nothing is generated token by token, so the reader cannot write words that are not
on the paper. Two backends give the same per-line result:

- onnx:  onnx/flash.int8.onnx with ONNX Runtime (CPUExecutionProvider), one line per call, several
         lines in parallel. Needs no PyTorch.
- torch: model.safetensors with PyTorch on the CPU, lines in padded batches. Use it for fine-tuned
         weights (trainer_ctc.py). Only encoder.* and ctc.* tensors are ever read.
"""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from config import Coreml
from pipeline.detector import cpu_session, infer, split_wide
from pipeline.inference import flash_on_gpu
from pipeline.versions import version_of
from recognizers.base import LineRead, banned_indices, frames_to_text, simplified_indices

BACKENDS = ("onnx", "torch")
MAX_SIDE, MIN_SIDE = 1280, 48  # the resize rule the model was trained with
# Attention takes memory with the square of the pixels of a piece: 0.3 GB at 512 x 512, 1.3 GB at 768 x 768, 10 GB at
# 1280 x 1280 (measured). Lines of text stay below both; what goes over is mostly a box around part of a picture.
MAX_AREA = 768 * 768  # a larger piece is scaled down to this
LARGE_AREA = 512 * 512  # pieces above this are read one at a time


def read_json(folder: Path, name: str) -> Any:
    if not (folder / name).is_file():
        raise FileNotFoundError(f"{name} not found in {folder}")
    return json.loads((folder / name).read_text(encoding="utf-8"))


def fit(image: np.ndarray, area: float = math.inf) -> np.ndarray:
    """Bound the long side and the area, lift tiny crops."""
    height, width = image.shape[:2]
    factor = 1.0
    if max(height, width) > MAX_SIDE:
        factor = MAX_SIDE / max(height, width)
    elif min(height, width) < MIN_SIDE:
        factor = min(MIN_SIDE / min(height, width), MAX_SIDE / max(height, width))
    factor = min(factor, math.sqrt(area / (height * width)))
    if factor == 1.0:
        return image
    size = (max(8, round(width * factor)), max(8, round(height * factor)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)


def to_tensor(pieces: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """RGB crops -> (B, 3, H, W) in [-1, 1] padded with white to multiples of 32, and their (h, w)."""
    sizes = np.array([p.shape[:2] for p in pieces], np.int64)
    height, width = (int(math.ceil(side / 32) * 32) for side in sizes.max(0))
    tensor = np.ones((len(pieces), 3, height, width), np.float32)
    for row, piece in enumerate(pieces):
        tensor[row, :, :piece.shape[0], :piece.shape[1]] = piece.transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
    return tensor, sizes


class SikaDeerFlashReader:
    name = "sikadeer_flash"

    def __init__(self, folder: Path, threads: int, backend: str = "onnx", height: int = 0,
                 max_ratio: float = 25.0, batch: int = 16, traditional_only: bool = False,
                 coreml: Coreml | None = None, full_folder: Path | None = None):
        if backend not in BACKENDS:
            raise ValueError(f"b_backend must be one of {', '.join(BACKENDS)}")
        self.table = [""] + list(read_json(folder, "charset.json"))
        self.backend, self.height, self.max_ratio, self.batch = backend, height, max_ratio, batch
        self.banned = simplified_indices(self.table) if traditional_only else []
        self.requested: dict[str, list[int]] = {}  # classes of the characters a caller banned, by the string it sent
        self.version = version_of(folder / ("onnx/flash.int8.onnx" if backend == "onnx" else "model.safetensors"))
        self.gpu = None
        if backend == "onnx":
            # one thread per call and several calls at once scales better than splitting one small line
            self.session = cpu_session(folder / "onnx" / "flash.int8.onnx", 1)
            self.lanes = ThreadPoolExecutor(threads, thread_name_prefix="reader-b")
            if coreml is not None and coreml.enabled:
                self.gpu = flash_on_gpu(folder, full_folder, len(self.table), coreml)
        else:
            import torch

            torch.set_num_threads(threads)
            self.model = load_torch(folder, len(self.table))

    def prepare(self, piece: np.ndarray, vertical: bool) -> np.ndarray:
        """Optionally bring the short side to `height`, then apply the model's own size limits and MAX_AREA."""
        if self.height:
            factor = self.height / (piece.shape[1] if vertical else piece.shape[0])
            size = (max(8, round(piece.shape[1] * factor)), max(8, round(piece.shape[0] * factor)))
            piece = cv2.resize(piece, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)
        return fit(piece, MAX_AREA)

    def pieces(self, lines: Sequence[np.ndarray], vertical: Sequence[bool]) -> list[tuple[int, np.ndarray, bool]]:
        out = []
        for owner, (line, upright) in enumerate(zip(lines, vertical)):
            if upright:  # cut along the height: transpose, cut, transpose back
                cuts = [p.transpose(1, 0, 2) for p in split_wide(line.transpose(1, 0, 2), self.max_ratio)]
            else:
                cuts = split_wide(line, self.max_ratio)
            out.extend((owner, self.prepare(np.ascontiguousarray(cut), upright), upright) for cut in cuts)
        return out

    def classes(self, banned: str) -> list[int]:
        """Classes that never win: Simplified forms (when configured) and the characters of this request."""
        if not banned:
            return self.banned
        if banned not in self.requested:
            if len(self.requested) >= 16:
                self.requested.clear()
            self.requested[banned] = sorted({*self.banned, *banned_indices(self.table, banned)})
        return self.requested[banned]

    def read(self, lines: Sequence[np.ndarray], vertical: Sequence[bool], banned: str = "") -> list[LineRead]:
        """RGB line images (columns stay upright, flagged in `vertical`) -> one reading each.
        banned: characters this call may not write."""
        pieces = self.pieces(lines, vertical)
        never = self.classes(banned)
        if self.backend == "onnx":
            read = self._read_gpu(pieces, never) if self.gpu is not None else None
            if read is None:
                read = self._read_onnx([(p, v, never) for _, p, v in pieces])
        else:
            read = self._run_torch(pieces, never)
        out = [LineRead() for _ in lines]
        for (owner, _, _), piece in zip(pieces, read):
            out[owner] = out[owner] + piece
        return out

    def _decode(self, log_probs: np.ndarray, never: list[int]) -> LineRead:
        if never:  # these classes never win; the probability of the winner stays what the model gave it
            log_probs = log_probs.copy()
            log_probs[:, never] = -np.inf
        best = log_probs.argmax(1)
        return frames_to_text(best.tolist(), np.exp(log_probs[np.arange(len(best)), best]).tolist(), self.table)

    def _read_onnx(self, jobs: list[tuple[np.ndarray, bool, list[int]]]) -> list[LineRead]:
        """Several at once, then the large ones alone and in this thread: a thread keeps the largest buffer it needed."""
        large = {k for k, (piece, _, _) in enumerate(jobs) if piece.shape[0] * piece.shape[1] > LARGE_AREA}
        small = [k for k in range(len(jobs)) if k not in large]
        read = dict(zip(small, self.lanes.map(self._run_onnx, [jobs[k] for k in small])))
        for k in sorted(large):
            read[k] = self._run_onnx(jobs[k])
        return [read[k] for k in range(len(jobs))]

    def _run_onnx(self, job: tuple[np.ndarray, bool, list[int]]) -> LineRead:
        piece, upright, never = job
        tensor, sizes = to_tensor([piece])
        horizontal, column = infer(self.session, {"image": tensor, "size": sizes[0]})[:2]
        frames = 2 * math.ceil(piece.shape[0 if upright else 1] / 16)  # two frames per 16 px of the long axis
        return self._decode((column if upright else horizontal)[0, :frames], never)

    def _read_gpu(self, pieces: list[tuple[int, np.ndarray, bool]], never: list[int]) -> list[LineRead] | None:
        """Batch similarly sized pieces on the Apple GPU (MPS BF16). Large pieces run alone; returns None on fallback."""
        if not pieces:
            return []
        assert self.gpu is not None
        large = [k for k, (_, piece, _) in enumerate(pieces) if piece.shape[0] * piece.shape[1] > LARGE_AREA]
        small = sorted(
            (k for k in range(len(pieces)) if pieces[k][1].shape[0] * pieces[k][1].shape[1] <= LARGE_AREA),
            key=lambda k: (pieces[k][1].shape[0] // 32, pieces[k][1].shape[1]),
        )
        batches: list[list[int]] = []
        start = 0
        while start < len(small):
            part: list[int] = []
            height, width = 0, 0
            for k in small[start:start + self.batch]:
                h, w = (math.ceil(side / 32) * 32 for side in pieces[k][1].shape[:2])
                if part and (len(part) + 1) * max(height, h) * max(width, w) > 16 * 64 * 1280:
                    break
                part.append(k)
                height, width = max(height, h), max(width, w)
            start += len(part)
            batches.append(part)
        batches.extend([k] for k in large)
        never_arr = np.asarray(never, np.int32)
        read: list[LineRead] = [LineRead()] * len(pieces)
        for part in batches:
            tensor, sizes = to_tensor([pieces[k][1] for k in part])
            vert = np.array([pieces[k][2] for k in part], np.bool_)
            answer = self.gpu.read(tensor, sizes, vert, never_arr)
            if answer is None:
                return None
            best, score, lengths = answer
            for row, k in enumerate(part):
                length = int(lengths[row])
                read[k] = frames_to_text(best[row, :length].tolist(), score[row, :length].tolist(), self.table)
        return read

    def _run_torch(self, pieces: list[tuple[int, np.ndarray, bool]], never: list[int]) -> list[LineRead]:
        import torch

        # similar sizes together, so that one tall or long piece does not pad all the others
        order = sorted(range(len(pieces)), key=lambda k: (pieces[k][1].shape[0] // 32, pieces[k][1].shape[1]))
        read: list[LineRead] = [LineRead()] * len(pieces)
        start = 0
        while start < len(order):
            part, height, width = [], 0, 0
            for k in order[start:start + self.batch]:
                h, w = (math.ceil(side / 32) * 32 for side in pieces[k][1].shape[:2])
                if part and (len(part) + 1) * max(height, h) * max(width, w) > 16 * 64 * 1280:
                    break
                part.append(k)
                height, width = max(height, h), max(width, w)
            start += len(part)
            tensor, sizes = to_tensor([pieces[k][1] for k in part])
            with torch.inference_mode():
                log_probs, lengths = self.model(torch.from_numpy(tensor), torch.from_numpy(sizes),
                                                torch.tensor([pieces[k][2] for k in part]))
            for row, k in enumerate(part):
                read[k] = self._decode(log_probs[:int(lengths[row]), row].numpy(), never)
        return read


def load_torch(folder: Path, vocabulary: int, fallback: Path | None = None):
    """The PyTorch model in FP32 on the CPU, filled with encoder.* and ctc.* only.
    Uses folder/model.safetensors if present, else fallback/model.safetensors (e.g. the full SikaDeer-OCR)."""
    from safetensors import safe_open
    from sikadeer_flash.encoder import EncoderConfig
    from sikadeer_flash.model import FlashOCR

    weights_path = folder / "model.safetensors"
    if not weights_path.is_file():
        if fallback is not None and (fallback / "model.safetensors").is_file():
            weights_path = fallback / "model.safetensors"
        else:
            raise FileNotFoundError(f"model.safetensors not found in {folder}" + (f" or {fallback}" if fallback else ""))
    model = FlashOCR(vocabulary, EncoderConfig(**read_json(folder, "config.json").get("encoder", {})))
    with safe_open(str(weights_path), framework="pt", device="cpu") as weights:
        state = {key: weights.get_tensor(key).float() for key in weights.keys() if key.startswith(("encoder.", "ctc."))}
    model.load_state_dict(state, strict=True)
    return model.eval()
