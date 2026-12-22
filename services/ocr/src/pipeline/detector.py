"""Stage 2: PP-OCRv6 text line detection, perspective crops, and the guards around them.

The detector finds whole lines as four-point polygons, which keeps joined handwriting and uneven
spacing together where projection-profile segmentation would break it apart.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import cv2
import numpy as np
import onnxruntime
import yaml

from config import Coreml, Detector as DetectorOptions
from pipeline.fixed_shapes import on_gpu
from pipeline.versions import version_of

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)


def cpu_session(model: Path, threads: int) -> onnxruntime.InferenceSession:
    """An ONNX Runtime session bound to the CPU, tuned for several processes side by side."""
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.enable_cpu_mem_arena = False  # otherwise one large page keeps its memory until restart
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # idle threads must not burn cores
    return onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])


def read_yaml(path: Path) -> dict[str, Any]:
    """A model's inference.yml. It is a mapping; anything else is not a model's file."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a mapping")
    return cast("dict[str, Any]", data)


def infer(session: onnxruntime.InferenceSession, feed: dict[str, Any]) -> list[np.ndarray]:
    """The outputs of one run as arrays. ONNX Runtime types an output as an array, a list, a dict or a sparse
    tensor, and the models here give arrays; this is the one place that says so."""
    return [np.asarray(output) for output in session.run(None, feed)]


class TextDetector:
    """DB detector: probability map -> rotated boxes."""

    def __init__(self, folder: Path, options: DetectorOptions, threads: int, coreml: Coreml | None = None):
        shipped = read_yaml(folder / "inference.yml")["PostProcess"]
        self.threshold = options.threshold if options.threshold is not None else shipped["thresh"]
        self.box_threshold = options.box_threshold if options.box_threshold is not None else shipped["box_thresh"]
        self.unclip = options.unclip_ratio if options.unclip_ratio is not None else shipped["unclip_ratio"]
        self.max_candidates = shipped.get("max_candidates", 3000)
        self.max_side = options.max_side
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)
        # a page is padded up to one of a few sizes, and the GPU reads it; larger pages and the rest stay on the CPU
        self.gpu = on_gpu(folder / "inference.onnx", self.session, [(1, 3, h, w) for h, w in coreml.det_shapes],
                          coreml) if coreml else None

    def probability_map(self, pixels: np.ndarray) -> np.ndarray:
        """The probability map of a normalised (height, width, 3) page, as large as the page."""
        height, width = pixels.shape[:2]
        tensor = pixels.transpose(2, 0, 1)[None]
        # a bucket more than 4 times the page costs the GPU more than the CPU saves
        bucket = self.gpu.fit(tensor.shape, waste=4.0) if self.gpu else None
        if self.gpu and bucket:
            # zero, the mean colour, goes into the padding. Repeating the last row and column moved the boxes less on
            # rendered pages, but a phone photo has a dark edge, and drawn out over the padding it made small text vanish
            # with no error (measured)
            padded = np.pad(tensor, ((0, 0), (0, 0), (0, bucket[2] - height), (0, bucket[3] - width)))
            return self.gpu.run(padded)[0, 0, :height, :width]
        return infer(self.session, {self.session.get_inputs()[0].name: tensor})[0][0, 0]

    def __call__(self, image: np.ndarray) -> list[np.ndarray]:
        """RGB page -> polygons (4, 2) in page coordinates, in no particular order."""
        height, width = image.shape[:2]
        scale = min(1.0, self.max_side / max(height, width))
        size = (max(32, round(width * scale / 32) * 32), max(32, round(height * scale / 32) * 32))
        pixels = (cv2.resize(image[:, :, ::-1], size).astype(np.float32) / 255 - MEAN) / STD
        probability = self.probability_map(pixels)
        mask = (probability > self.threshold).astype(np.uint8)
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        polygons = []
        for contour in contours[:self.max_candidates]:
            center, (w, h), angle = cv2.minAreaRect(contour)
            if min(w, h) < 3:
                continue
            x, y, box_width, box_height = cv2.boundingRect(contour)
            inside = np.zeros((box_height, box_width), np.uint8)
            cv2.fillPoly(inside, [contour - (x, y)], 1)
            if cv2.mean(probability[y:y + box_height, x:x + box_width], inside)[0] < self.box_threshold:
                continue
            grow = w * h * self.unclip / (2 * (w + h))  # DB "unclip": area * ratio / perimeter
            points = cv2.boxPoints((center, (w + 2 * grow, h + 2 * grow), angle))
            polygons.append(order_corners(points * np.array([width / size[0], height / size[1]], np.float32)))
        return polygons


def order_corners(points: np.ndarray) -> np.ndarray:
    """Top left, top right, bottom right, bottom left."""
    total, difference = points.sum(1), np.diff(points, axis=1)[:, 0]
    return np.array([points[total.argmin()], points[difference.argmin()],
                     points[total.argmax()], points[difference.argmax()]], np.float32)


def crop_line(image: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """Perspective transform: the polygon straightened into an upright rectangle."""
    top, right, bottom, left = (np.linalg.norm(polygon[i] - polygon[(i + 1) % 4]) for i in range(4))
    width, height = max(1, int(max(top, bottom))), max(1, int(max(left, right)))
    target = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
    return cv2.warpPerspective(image, cv2.getPerspectiveTransform(polygon, target), (width, height),
                               borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)


def is_blank(crop: np.ndarray) -> bool:
    """A box with no strokes in it: flat, or with next to no dark-on-light (or light-on-dark) pixels."""
    if min(crop.shape[:2]) < 4:
        return True
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.int16)
    return float((np.abs(gray - int(np.median(gray))) > 40).mean()) < 0.005


def is_vertical(crop: np.ndarray) -> bool:
    return crop.shape[0] >= 1.5 * crop.shape[1]


def split_wide(line: np.ndarray, max_ratio: float) -> list[np.ndarray]:
    """Cut a horizontal line wider than max_ratio * height into pieces.

    Each cut goes through the column with the least ink near the target position, so that it falls
    between characters. Without this a very long line is squeezed until its strokes merge.
    """
    height, width = line.shape[:2]
    limit = max(1, int(height * max_ratio))
    if width <= limit:
        return [line]
    gray = cv2.cvtColor(line, cv2.COLOR_RGB2GRAY).astype(np.int16)
    ink = (np.abs(gray - int(np.median(gray))) > 40).sum(axis=0)
    pieces, start = [], 0
    while width - start > limit:
        low, high = start + max(1, int(limit * 0.7)), start + limit
        window = ink[low:high + 1]
        candidates = np.flatnonzero(window == window.min()) + low
        cut = int(candidates[-1])
        pieces.append(line[:, start:cut])
        start = cut
    pieces.append(line[:, start:])
    return pieces
