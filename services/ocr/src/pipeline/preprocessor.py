"""Stage 1: resolution, noise, skew and (optionally) binarisation. CPU only, OpenCV.

Every step can be switched off in the config. The returned matrix maps coordinates on the prepared
page back to the original image, so that results are reported where the caller sees them.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from config import Preprocess


@dataclass(frozen=True)
class PreparedPage:
    image: np.ndarray  # RGB uint8
    to_original: np.ndarray  # 3x3, prepared -> original
    angle: float  # degrees of skew that were removed

    def original_points(self, points: np.ndarray) -> np.ndarray:
        """(N, 2) points on the prepared page -> the same points on the original image."""
        return cv2.perspectiveTransform(points.reshape(-1, 1, 2).astype(np.float64), self.to_original).reshape(-1, 2)


def _scale(image: np.ndarray, factor: float) -> np.ndarray:
    height, width = image.shape[:2]
    size = (max(1, round(width * factor)), max(1, round(height * factor)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)


def estimate_skew(image: np.ndarray, max_angle: float) -> float:
    """Projection profile: at the right angle the rows (or columns, for vertical text) of ink are sharpest."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    if max(gray.shape) > 800:
        gray = _scale(gray, 800 / max(gray.shape))
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    if ink.mean() > 127:  # light text on dark paper
        ink = 255 - ink
    side = int(np.hypot(*ink.shape)) + 2
    canvas = np.zeros((side, side), np.uint8)
    top, left = (side - ink.shape[0]) // 2, (side - ink.shape[1]) // 2
    canvas[top:top + ink.shape[0], left:left + ink.shape[1]] = ink

    def sharpness(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((side / 2, side / 2), angle, 1.0)
        turned = cv2.warpAffine(canvas, matrix, (side, side), flags=cv2.INTER_NEAREST).astype(np.float32)
        return float(max(np.square(np.diff(turned.sum(axis))).sum() for axis in (0, 1)))

    best = max(np.arange(-max_angle, max_angle + 0.5, 1.0), key=sharpness)
    best = max(np.arange(best - 0.8, best + 0.9, 0.2), key=sharpness)
    # too small a gain means there are no lines to align with
    return float(best) if sharpness(best) > 1.1 * sharpness(0.0) else 0.0


def quarter_turn(turn: int, width: int, height: int) -> np.ndarray:
    """3x3 matrix taking a point of a width x height page to the page turned `turn` degrees counterclockwise."""
    return np.array({0: [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                     90: [[0, 1, 0], [-1, 0, width - 1], [0, 0, 1]],
                     180: [[-1, 0, width - 1], [0, -1, height - 1], [0, 0, 1]],
                     270: [[0, -1, height - 1], [1, 0, 0], [0, 0, 1]]}[turn], np.float64)


def prepare(image: np.ndarray, options: Preprocess, turn: int = 0) -> PreparedPage:
    """RGB uint8 page -> prepared page. turn: quarter turns (in degrees) that make it upright."""
    matrix = quarter_turn(turn, image.shape[1], image.shape[0])
    if turn:
        image = np.ascontiguousarray(np.rot90(image, turn // 90))
    longest, shortest = max(image.shape[:2]), min(image.shape[:2])
    factor = 1.0
    if longest > options.max_side:
        factor = options.max_side / longest
    elif shortest < options.min_side:
        factor = min(options.min_side / shortest, options.max_side / longest)
    if factor != 1.0:
        height, width = image.shape[:2]
        image = _scale(image, factor)
        matrix = np.diag([image.shape[1] / width, image.shape[0] / height, 1.0]) @ matrix

    if options.denoise == "median":
        image = cv2.medianBlur(image, 3)
    elif options.denoise == "nlmeans":
        image = cv2.fastNlMeansDenoisingColored(image, None, 5, 5, 7, 21)
    elif options.denoise != "none":
        raise ValueError(f"unknown denoise method {options.denoise}")

    angle = estimate_skew(image, options.deskew_max_angle) if options.deskew else 0.0
    if abs(angle) >= 0.7:
        height, width = image.shape[:2]
        rotation = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        cos, sin = abs(rotation[0, 0]), abs(rotation[0, 1])
        size = (int(height * sin + width * cos), int(height * cos + width * sin))
        rotation[0, 2] += (size[0] - width) / 2
        rotation[1, 2] += (size[1] - height) / 2
        image = cv2.warpAffine(image, rotation, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        matrix = np.vstack([rotation, [0, 0, 1]]) @ matrix
    else:
        angle = 0.0

    if options.binarize == "adaptive":
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        block = max(15, (min(gray.shape) // 30) | 1)
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 15)
        image = cv2.cvtColor(binary, cv2.COLOR_GRAY2RGB)
    elif options.binarize != "none":
        raise ValueError(f"unknown binarize method {options.binarize}")

    return PreparedPage(image=image, to_original=np.linalg.inv(matrix), angle=angle)
