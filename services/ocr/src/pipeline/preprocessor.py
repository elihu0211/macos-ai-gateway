"""Stage 1: resolution, noise, skew and (optionally) binarisation. CPU only, OpenCV.

Every step can be switched off in the config. The returned matrix maps coordinates on the prepared
page back to the original image, so that results are reported where the caller sees them.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from config import Preprocess
from pipeline.quality import ENDS, noise, stands_out

# full_range: a page whose levels lie closer together than FEW of the range is spread over all of it. Its darkest and
# its lightest level are those of quality.ENDS: few enough pixels for a page with one line of writing on it, and
# more than the specks of dust on a scanner's glass
FEW = 0.35
STEP = 2  # every second pixel of every second row is enough to find the levels
# enlargement: no more than MOST times, where there is nothing left to gain, and not for less than WORTH, which is
# not worth looking at the page a second time
MOST, WORTH = 3.0, 1.25
# straighter: a page whose lines still run this many degrees off is turned by what they say. Below that nothing was
# lost on photographs, and from 5 degrees on a quarter of the characters, read in the wrong order
# (docs/en/ocr-evaluation.md, "Image quality"); fewer lines than A_PAGE have no order to lose
SLANTED, A_PAGE = 3.0, 3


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


def full_range(image: np.ndarray) -> np.ndarray:
    """An RGB page that uses few of the 256 levels (a faded copy, a photo taken with too little light) -> the same
    page with its darkest level at 0 and its lightest at 255. Any other page is returned as it is, the same array.

    The models were taught on pages that use the whole range, and where a page uses less than about a seventh of
    it the detector finds no line at all (docs/en/ocr-evaluation.md, "Image quality"). A sheet with nothing on it is
    left alone: what little its levels differ by is its noise, and spread out that would look like writing."""
    if min(image.shape[:2]) < 2 * STEP:  # nothing to read on it, and nothing to take every second pixel of
        return image
    gray = cv2.cvtColor(cv2.resize(image, None, fx=1 / STEP, fy=1 / STEP, interpolation=cv2.INTER_NEAREST),
                        cv2.COLOR_RGB2GRAY)
    counted = np.cumsum(cv2.calcHist([gray], [0], None, [256], [0, 256]))
    darkest, lightest = (int(np.searchsorted(counted, share * counted[-1])) for share in ENDS)
    spread = lightest - darkest
    if spread >= FEW * 255 or not stands_out(spread, noise(gray)):
        return image
    table = np.clip((np.arange(256, dtype=np.float32) - darkest) * (255 / spread), 0, 255).round().astype(np.uint8)
    return cv2.LUT(image, table)


def line_height(lines: list[np.ndarray]) -> float:
    """The height of the lines (4 corners each) found on a page: the shorter side of the median one. 0 with none."""
    if not lines:
        return 0.0
    sides = np.linalg.norm(np.asarray(lines) - np.roll(np.asarray(lines), -1, axis=1), axis=2)  # (lines, 4)
    return float(np.median(np.minimum(sides[:, 0] + sides[:, 2], sides[:, 1] + sides[:, 3]) / 2))


def closer(height: float, seen: float, longest: int, options: Preprocess) -> tuple[float, float | None]:
    """Lines `height` pixels high on a prepared page whose longer side is `longest`, of which the detector looked at
    `seen` of its size -> how many times larger the page is to be prepared, and how large the detector is to look
    at that. (1, None), which leaves both as they are, unless the detector saw the lines lower than
    `enlarge_below` pixels.

    A page larger than the detector takes is made smaller for it, and the writing with it, so such a page is first
    looked at less reduced, and only one that is looked at in full is made larger. Of lines 14 pixels high 5.5% of
    the characters came out wrong, of lines of 10 pixels 9.4% and of lines of 9 pixels 19.2%; read again enlarged,
    5.9% and 9.7% (docs/en/ocr-evaluation.md, "Image quality")."""
    found = height * seen
    if not options.enlarge_below or found <= 0 or found >= options.enlarge_below:
        return 1.0, None
    gain = min(options.enlarge_to / found, MOST)
    if gain < WORTH:
        return 1.0, None
    wanted = gain * seen  # of the size the page is prepared at now
    larger = min(wanted, options.max_side / longest)
    larger = larger if larger >= WORTH else 1.0
    return larger, min(1.0, wanted / larger)


def slant(lines: list[np.ndarray]) -> float:
    """Degrees the lines (4 corners each) found on a page run off its rows or its columns: what the page is to be
    turned by, counterclockwise, for them to run straight. Between -45 and 45, the median, a line counting for as
    much as it is long. 0 with no lines."""
    if not lines:
        return 0.0
    sides = np.asarray(lines, np.float64) - np.roll(np.asarray(lines, np.float64), -1, axis=1)  # (lines, 4, 2)
    lengths = np.linalg.norm(sides, axis=2)
    wide = (lengths[:, 0] + lengths[:, 2] >= lengths[:, 1] + lengths[:, 3])[:, None]
    along = np.where(wide, sides[:, 0] - sides[:, 2], sides[:, 1] - sides[:, 3])  # opposite sides run opposite ways
    angles = (np.degrees(np.arctan2(along[:, 1], along[:, 0])) + 45) % 90 - 45  # a column is a row turned by 90
    order = np.argsort(angles)
    counted = np.cumsum(np.linalg.norm(along, axis=1)[order])
    return float(angles[order][np.searchsorted(counted, counted[-1] / 2)])


def straighter(lines: list[np.ndarray], angle: float, options: Preprocess) -> float | None:
    """The angle to prepare a page with, going by the lines found on it when it was prepared with `angle`; None where
    they run straight enough. The lines tell it for a page turned any way, and for a photograph, where what lies
    around the sheet misleads estimate_skew(): that looks no further than `deskew_max_angle`."""
    if not options.deskew or len(lines) < A_PAGE:
        return None
    left = slant(lines)
    return angle + left if abs(left) >= SLANTED else None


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


def prepare(image: np.ndarray, options: Preprocess, turn: int = 0, enlarge: float = 1.0,
            angle: float | None = None) -> PreparedPage:
    """RGB uint8 page -> prepared page. turn: quarter turns (in degrees) that make it upright. enlarge: how many
    times larger than it would be prepared otherwise, as closer() says; never beyond `max_side`. angle: degrees
    to turn it counterclockwise so that its lines run straight, as straighter() says; estimated where not given."""
    matrix = quarter_turn(turn, image.shape[1], image.shape[0])
    if turn:
        image = np.ascontiguousarray(np.rot90(image, turn // 90))
    longest, shortest = max(image.shape[:2]), min(image.shape[:2])
    factor = 1.0
    if longest > options.max_side:
        factor = options.max_side / longest
    elif shortest < options.min_side:
        factor = min(options.min_side / shortest, options.max_side / longest)
    if enlarge > 1.0:
        factor = max(factor, min(factor * enlarge, options.max_side / longest))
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

    if angle is None:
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
