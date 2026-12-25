"""Scaling, orientation helpers, skew estimation, and deskew stage."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.native import estimate_skew_native
from pipeline.preprocess.registry import register

MOST, WORTH = 3.0, 1.25
SLANTED, A_PAGE = 3.0, 3


def _scale(image: np.ndarray, factor: float) -> np.ndarray:
    height, width = image.shape[:2]
    size = (max(1, round(width * factor)), max(1, round(height * factor)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)


def line_height(lines: list[np.ndarray]) -> float:
    """The height of the lines (4 corners each) found on a page: the shorter side of the median one."""
    if not lines:
        return 0.0
    sides = np.linalg.norm(np.asarray(lines) - np.roll(np.asarray(lines), -1, axis=1), axis=2)
    return float(np.median(np.minimum(sides[:, 0] + sides[:, 2], sides[:, 1] + sides[:, 3]) / 2))


def closer(height: float, seen: float, longest: int, options: Preprocess) -> tuple[float, float | None]:
    """Decide whether to enlarge or look closer when detected lines are shorter than `enlarge_below`."""
    found = height * seen
    if not options.enlarge_below or found <= 0 or found >= options.enlarge_below:
        return 1.0, None
    gain = min(options.enlarge_to / found, MOST)
    if gain < WORTH:
        return 1.0, None
    wanted = gain * seen
    larger = min(wanted, options.max_side / longest)
    larger = larger if larger >= WORTH else 1.0
    return larger, min(1.0, wanted / larger)


def slant(lines: list[np.ndarray]) -> float:
    """Degrees the lines found on a page run off its rows or columns (weighted median by line length)."""
    if not lines:
        return 0.0
    sides = np.asarray(lines, np.float64) - np.roll(np.asarray(lines, np.float64), -1, axis=1)
    lengths = np.linalg.norm(sides, axis=2)
    wide = (lengths[:, 0] + lengths[:, 2] >= lengths[:, 1] + lengths[:, 3])[:, None]
    along = np.where(wide, sides[:, 0] - sides[:, 2], sides[:, 1] - sides[:, 3])
    angles = (np.degrees(np.arctan2(along[:, 1], along[:, 0])) + 45) % 90 - 45
    order = np.argsort(angles)
    counted = np.cumsum(np.linalg.norm(along, axis=1)[order])
    return float(angles[order][np.searchsorted(counted, counted[-1] / 2)])


def straighter(lines: list[np.ndarray], angle: float, options: Preprocess) -> float | None:
    """Correction angle based on detected lines; None where they already run straight enough."""
    if not options.deskew or len(lines) < A_PAGE:
        return None
    left = slant(lines)
    return angle + left if abs(left) >= SLANTED else None


def estimate_skew(image: np.ndarray, max_angle: float) -> float:
    """Projection profile: at the right angle the rows (or columns) of ink are sharpest."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    if max(gray.shape) > 800:
        gray = _scale(gray, 800 / max(gray.shape))
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    if ink.mean() > 127:
        ink = 255 - ink
    native_angle = estimate_skew_native(ink, max_angle)
    if native_angle is not None:
        return native_angle
    side = int(np.hypot(*ink.shape)) + 2
    canvas = np.zeros((side, side), np.uint8)
    top, left = (side - ink.shape[0]) // 2, (side - ink.shape[1]) // 2
    canvas[top : top + ink.shape[0], left : left + ink.shape[1]] = ink

    def sharpness(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((side / 2, side / 2), angle, 1.0)
        turned = cv2.warpAffine(canvas, matrix, (side, side), flags=cv2.INTER_NEAREST).astype(np.float32)
        return float(max(np.square(np.diff(turned.sum(axis))).sum() for axis in (0, 1)))

    best = max(np.arange(-max_angle, max_angle + 0.5, 1.0), key=sharpness)
    best = max(np.arange(best - 0.8, best + 0.9, 0.2), key=sharpness)
    return float(best) if sharpness(best) > 1.1 * sharpness(0.0) else 0.0


def quarter_turn(turn: int, width: int, height: int) -> np.ndarray:
    """3x3 matrix taking a point of a width x height page to the page turned `turn` degrees counterclockwise."""
    return np.array(
        {
            0: [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            90: [[0, 1, 0], [-1, 0, width - 1], [0, 0, 1]],
            180: [[-1, 0, width - 1], [0, -1, height - 1], [0, 0, 1]],
            270: [[0, -1, height - 1], [1, 0, 0], [0, 0, 1]],
        }[turn],
        np.float64,
    )


class DeskewStage:
    name = "deskew"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        angle = ctx.requested_angle
        if angle is None:
            angle = estimate_skew(ctx.image, options.deskew_max_angle) if options.deskew else 0.0
        if abs(angle) < 0.7:
            return ctx
        height, width = ctx.image.shape[:2]
        rotation = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        cos, sin = abs(rotation[0, 0]), abs(rotation[0, 1])
        size = (int(height * sin + width * cos), int(height * cos + width * sin))
        rotation[0, 2] += (size[0] - width) / 2
        rotation[1, 2] += (size[1] - height) / 2
        turned = cv2.warpAffine(ctx.image, rotation, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        homography = np.vstack([rotation, [0, 0, 1]])
        return ctx.updated(turned, stage=self.name, homography=homography, angle=angle)


register(DeskewStage())
