"""Stage 2: PP-OCRv6 text line detection, perspective crops, and the guards around them.

The detector finds whole lines as four-point polygons, which keeps joined handwriting and uneven
spacing together where projection-profile segmentation would break it apart.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import cv2
import numpy as np
import onnxruntime
import yaml

from config import Coreml, Detector as DetectorOptions
from pipeline.inference import on_gpu
from pipeline.versions import version_of

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
# For cv2.LUT: what (level / 255 - MEAN) / STD gives for each of the 256 levels of a pixel, so that a page is gone over
# once and not four times. The same numbers to the last bit. The channels are those of an RGB image; the model takes
# BGR, so the result is read with its channels the other way round
LEVELS = np.ascontiguousarray(((np.arange(256, dtype=np.float32)[:, None] / 255 - MEAN) / STD)[:, None, ::-1])

# Where the lines stand as close as the characters in them, the detector cannot tell rows from columns: its patches run
# both ways and grow together. Pressed together from the sides, the characters of a row are closer than the rows
TANGLED = 2.5  # times as wide as its own strokes: a line is as wide as its stroke, two joined lines three times
SQUEEZE = (0.5, 0.4)  # of the width of the page (of the height, among columns): looked at again until none is left
CUT = 0.6  # the probability that parts lines still joined then: what joins them is less sure than they are
SOLVED = 0.7  # of the tangled area may be left by another look, or what was there stands
# A page looked at larger than the detector takes at once is looked at in pieces, which share this many pixels: what
# the model makes of a pixel depends on those around it, and next to an edge some of them are missing
SHARED = 128

Side = Literal["width", "height"]


@dataclass(frozen=True)
class Patch:
    """A connected patch of the probability map."""

    outline: np.ndarray  # contour, in page coordinates
    polygon: np.ndarray  # the line it stands for, in page coordinates
    line: bool  # sure enough to be a line
    tangled: bool  # rows and columns grown together, not a line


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
        self.last: tuple[bytes, list[np.ndarray]] | None = None  # the page asked about last, and what was found on it

    def probability_map(self, pixels: np.ndarray) -> np.ndarray:
        """The probability map of a normalised (height, width, 3) page, as large as the page. A page with a side
        beyond `max_side` is looked at piece by piece, so that it takes no more memory than any other."""
        most = -(-self.max_side // 32) * 32
        if max(pixels.shape[:2]) <= most:
            return self.looked_at(pixels)
        whole = np.empty(pixels.shape[:2], np.float32)
        for top, bottom, upper, lower in pieces(pixels.shape[0], most):
            for left, right, first, last in pieces(pixels.shape[1], most):
                part = self.looked_at(np.ascontiguousarray(pixels[top:bottom, left:right]))
                whole[upper:lower, first:last] = part[upper - top:lower - top, first - left:last - left]
        return whole

    def looked_at(self, pixels: np.ndarray) -> np.ndarray:
        """The probability map of what the model takes at once."""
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

    def __call__(self, image: np.ndarray, look: float | None = None) -> list[np.ndarray]:
        """RGB page -> polygons (4, 2) in page coordinates, in no particular order. look: how large the page is
        looked at, of its own size, where that is to be larger than reduction() makes it: the writing on a large
        page may be too small to be found on it otherwise.

        The page asked about last is not looked at twice. Whoever checks which way up a page stands asks about the
        same pixels as the reading that follows, unless the page is then scaled or straightened, and a look takes a
        second. Its pixels are not kept for this, only what tells them from any others."""
        scale = reduction(image.shape, self.max_side) if look is None else min(1.0, look)
        page = hashlib.sha256(np.ascontiguousarray(image)).digest() + repr((image.shape, scale)).encode()
        if self.last is None or self.last[0] != page:
            patches = self.patches(image, scale=scale)
            side = direction(patches)
            for squeeze in SQUEEZE:
                if any(patch.tangled for patch in patches):
                    patches = untangled(patches, self.patches(image, side, squeeze, scale), image.shape)
            self.last = (page, [patch.polygon for patch in patches if patch.line])
        return [polygon.copy() for polygon in self.last[1]]  # a caller may do with them what it likes

    def patches(self, image: np.ndarray, side: Side = "width", squeeze: float = 1,
                scale: float | None = None) -> list[Patch]:
        """What the detector finds on the page with one side pressed together."""
        height, width = image.shape[:2]
        scale = reduction(image.shape, self.max_side) if scale is None else scale
        across, down = (scale * (squeeze if side == pressed else 1) for pressed in ("width", "height"))
        size = (max(32, round(width * across / 32) * 32), max(32, round(height * down / 32) * 32))
        pixels = cv2.LUT(cv2.resize(image, size), LEVELS)[:, :, ::-1]  # normalised, and BGR as the model expects
        probability = self.probability_map(pixels)
        to_page = np.array([width / size[0], height / size[1]], np.float32)
        mask = (probability > self.threshold).astype(np.uint8)
        found = self.outlined(probability, mask, to_page)
        joined = [np.round(patch.outline / to_page).astype(np.int32) for patch in found if patch.tangled]
        if joined and squeeze < 1:
            within = cv2.fillPoly(np.zeros_like(mask), joined, 1)
            found = self.outlined(probability, mask & ((within == 0) | (probability > CUT)), to_page)
        return found

    def outlined(self, probability: np.ndarray, mask: np.ndarray, to_page: np.ndarray) -> list[Patch]:
        """The patches of a mask over the probability map."""
        depth = cv2.distanceTransform(mask, cv2.DIST_L2, 3)  # half the width of a stroke, in its middle
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        found = []
        for contour in contours[:self.max_candidates]:
            center, (w, h), angle = cv2.minAreaRect(contour)
            if min(w, h) < 3:
                continue
            x, y, box_width, box_height = cv2.boundingRect(contour)
            at = np.s_[y:y + box_height, x:x + box_width]
            inside = np.zeros((box_height, box_width), np.uint8)
            cv2.fillPoly(inside, [contour - (x, y)], 1)
            line = cv2.mean(probability[at], inside)[0] >= self.box_threshold
            tangled = min(w, h) > TANGLED * 2 * cv2.minMaxLoc(depth[at], inside)[1]
            if not (line or tangled):
                continue
            grow = w * h * self.unclip / (2 * (w + h))  # DB "unclip": area * ratio / perimeter
            points = cv2.boxPoints((center, (w + 2 * grow, h + 2 * grow), angle))
            outline = (contour[:, 0] * to_page).astype(np.float32)
            found.append(Patch(outline, order_corners(points * to_page), line, tangled))
        return found


def reduction(shape: tuple[int, ...], most: int) -> float:
    """How large a page of this shape is looked at, of its own size, by a detector that takes `most` pixels a side
    and is told nothing else."""
    return min(1.0, most / max(shape[:2]))


def pieces(length: int, most: int) -> list[tuple[int, int, int, int]]:
    """A side of `length` pixels in pieces of `most` at the most, each sharing SHARED with the next -> for every
    piece where it starts and ends, and the part of it that is kept: up to the middle of what it shares. All of
    them multiples of 32, as the sides are."""
    if length <= most:
        return [(0, length, 0, length)]
    count = -(-(length - SHARED) // (most - SHARED))
    size = min(most, -(-(length + (count - 1) * SHARED) // (count * 32)) * 32)
    starts = [round(at * (length - size) / (count - 1) / 32) * 32 for at in range(count)]
    cuts = [0, *((starts[at] + size + starts[at + 1]) // 2 for at in range(count - 1)), length]
    return [(start, start + size, cuts[at], cuts[at + 1]) for at, start in enumerate(starts)]


def direction(patches: list[Patch]) -> Side:
    """The side of a page to press together: its width, unless what stands clear of the tangles on it is columns."""
    tangles = [(patch.outline.min(0), patch.outline.max(0)) for patch in patches if patch.tangled]
    wide = tall = 0.0
    for patch in patches:
        low, high = patch.outline.min(0), patch.outline.max(0)
        reach = 2 * (high - low).min()  # the lines beside a tangle may run the wrong way too
        if patch.line and not any((low - reach < t_high).all() and (high + reach > t_low).all()
                                  for t_low, t_high in tangles):
            wide, tall = wide + float(high[0] - low[0]), tall + float(high[1] - low[1])
    return "height" if tall > wide else "width"


def untangled(first: list[Patch], second: list[Patch], shape: tuple[int, ...]) -> list[Patch]:
    """The first look; what is tangled in it, and all that touches that, from the second where that is better."""
    ground = np.zeros(shape[:2], np.uint8)
    for patch in first + second:
        cv2.fillPoly(ground, [np.round(patch.outline).astype(np.int32)], 1)
    groups = cv2.connectedComponents(ground)[1]

    def group(patch: Patch) -> int:
        x, y = np.round(patch.outline[0]).astype(int)
        return int(groups[min(y, shape[0] - 1), min(x, shape[1] - 1)])

    def tangled(patches: list[Patch]) -> dict[int, float]:
        """The area that is tangled in each group."""
        areas: dict[int, float] = {}
        for patch in patches:
            if patch.tangled:
                areas[group(patch)] = areas.get(group(patch), 0) + cv2.contourArea(patch.outline)
        return areas

    lines = {group(patch) for patch in second if patch.line and not patch.tangled}
    left = tangled(second)
    solved = {key for key, area in tangled(first).items() if key in lines and left.get(key, 0) <= SOLVED * area}
    return [patch for patch in first if group(patch) not in solved] + [
        patch for patch in second if group(patch) in solved]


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
