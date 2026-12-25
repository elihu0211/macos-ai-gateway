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
    applied: tuple[str, ...] = ()  # preprocessing stages that modified the page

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


def trim_borders(
    image: np.ndarray,
    *,
    max_ratio: float = 0.08,
    dark_threshold: float = 40.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Trim thick dark flatbed/ADF scanner borders around the outer edges of a page.

    Returns (trimmed_image, shift_3x3) where shift_3x3 maps original -> trimmed coordinates.
    Returns (image, I) for clean scans or dark-mode pages.
    """
    identity = np.eye(3, dtype=np.float64)
    height, width = image.shape[:2]
    if min(height, width) < 128:
        return image, identity
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    center = gray[height // 4 : (height * 3) // 4, width // 4 : (width * 3) // 4]
    if float(np.median(center)) < 100.0:
        return image, identity

    max_y = int(height * max_ratio)
    max_x = int(width * max_ratio)

    def _edge_strip(lines: np.ndarray) -> int:
        # lines shape: (N, length); count consecutive leading dark lines
        dark_ratio = (lines < dark_threshold).mean(axis=1)
        count = 0
        for ratio in dark_ratio:
            if ratio >= 0.90:
                count += 1
            else:
                break
        return count if count >= 4 else 0

    top = _edge_strip(gray[:max_y, :]) if max_y >= 4 else 0
    bottom = _edge_strip(gray[height - max_y :, :][::-1, :]) if max_y >= 4 else 0
    left = _edge_strip(gray[:, :max_x].T) if max_x >= 4 else 0
    right = _edge_strip(gray[:, width - max_x :][:, ::-1].T) if max_x >= 4 else 0

    if (height - top - bottom) < 64 or (width - left - right) < 64:
        return image, identity
    if (top, bottom, left, right) == (0, 0, 0, 0):
        return image, identity

    cropped = np.ascontiguousarray(image[top : height - bottom, left : width - right])
    shift = np.array(
        [[1.0, 0.0, -float(left)], [0.0, 1.0, -float(top)], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    return cropped, shift


def boost_contrast(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Apply gentle LAB L-channel CLAHE on faint low-contrast pages only.

    Returns the original array untouched for crisp printed scans or blank sheets when `force=False`.
    """
    if min(image.shape[:2]) < 64:
        return image
    gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
    p1, p99 = float(np.percentile(gray, 1)), float(np.percentile(gray, 99))
    spread = p99 - p1
    if not force:
        if not stands_out(spread, noise(gray)) or spread >= 140.0:
            return image
    lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_low, l_high = float(np.percentile(l_channel[::2, ::2], 1)), float(np.percentile(l_channel[::2, ::2], 99))
    if l_high - l_low > 1.0:
        # Gently stretch low-contrast L channel before local CLAHE so bimodal faint scans actually separate.
        l_stretched = np.clip((l_channel.astype(np.float32) - l_low) * (225.0 / (l_high - l_low)) + 20.0, 0.0, 255.0)
        l_channel = l_stretched.round().astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_boosted = clahe.apply(l_channel)
    return cv2.cvtColor(cv2.merge((l_boosted, a_channel, b_channel)), cv2.COLOR_LAB2RGB)


def normalize_illumination(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Flatten uneven lighting, mobile camera shadows, or spine shading with pure OpenCV.

    On clean flat scans (low background variance) or dark-mode pages it returns the original array untouched when
    `force=False`, so there is zero risk of degrading clean printed documents.
    """
    height, width = image.shape[:2]
    if min(height, width) < 64:
        return image
    scale = min(1.0, 320.0 / max(height, width))
    small = _scale(image, scale) if scale < 1.0 else image
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    bg_small = cv2.GaussianBlur(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel), (21, 21), 0)
    bg_range = float(np.percentile(bg_small, 98) - np.percentile(bg_small, 2))
    bg_std = float(bg_small.std())
    bg_median = float(np.median(bg_small))
    if not force and (bg_median < 80.0 or bg_range < 35.0 or bg_std < 12.0):
        return image
    target = float(np.clip(np.percentile(bg_small, 95), 220.0, 250.0))
    bg_full = cv2.resize(bg_small.astype(np.float32), (width, height), interpolation=cv2.INTER_LINEAR)
    bg_full = np.maximum(bg_full, 16.0)
    corrected = image.astype(np.float32) * (target / bg_full[:, :, None])
    return np.clip(corrected, 0.0, 255.0).round().astype(np.uint8)


def _order_quad(points: np.ndarray) -> np.ndarray:
    """Order 4 points as [top-left, top-right, bottom-right, bottom-left]."""
    pts = points.reshape(4, 2).astype(np.float64)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).reshape(4)
    return np.array([
        pts[int(np.argmin(sums))],
        pts[int(np.argmin(diffs))],
        pts[int(np.argmax(sums))],
        pts[int(np.argmax(diffs))],
    ], dtype=np.float64)


def _is_skewed_quad(quad: np.ndarray) -> bool:
    """True when at least one corner deviates from 90 degrees by >= 3 degrees or opposite sides differ significantly."""
    for i in range(4):
        prev_pt, cur_pt, next_pt = quad[(i - 1) % 4], quad[i], quad[(i + 1) % 4]
        v1 = prev_pt - cur_pt
        v2 = next_pt - cur_pt
        denom = float(np.linalg.norm(v1) * np.linalg.norm(v2))
        if denom < 1e-6:
            return False
        cos_angle = float(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0))
        angle = float(np.degrees(np.arccos(cos_angle)))
        if abs(angle - 90.0) >= 3.0:
            return True
    widths = (float(np.linalg.norm(quad[1] - quad[0])), float(np.linalg.norm(quad[2] - quad[3])))
    heights = (float(np.linalg.norm(quad[3] - quad[0])), float(np.linalg.norm(quad[2] - quad[1])))
    return (max(widths) / max(min(widths), 1.0) > 1.05) or (max(heights) / max(min(heights), 1.0) > 1.05)


def unwarp_perspective(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Detect a 4-corner photographed document sheet and dewarp it via homography.

    Returns (warped_image, homography_3x3) where homography maps original -> warped coordinates.
    Returns (image, I) when no confident skewed document boundary is found.
    """
    identity = np.eye(3, dtype=np.float64)
    height, width = image.shape[:2]
    if min(height, width) < 128:
        return image, identity
    scale = min(1.0, 640.0 / max(height, width))
    small = _scale(image, scale) if scale < 1.0 else image
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return image, identity
    page_area = float(small.shape[0] * small.shape[1])
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = cv2.contourArea(contour)
        if not (0.20 * page_area <= area <= 0.92 * page_area):
            continue
        peri = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.02 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        quad_small = _order_quad(approx)
        if not _is_skewed_quad(quad_small):
            continue
        src = quad_small / scale
        out_w = int(round(max(float(np.linalg.norm(src[1] - src[0])), float(np.linalg.norm(src[2] - src[3])))))
        out_h = int(round(max(float(np.linalg.norm(src[3] - src[0])), float(np.linalg.norm(src[2] - src[1])))))
        if out_w < 64 or out_h < 64:
            continue
        dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float64)
        homography = cv2.getPerspectiveTransform(src.astype(np.float32), dst.astype(np.float32)).astype(np.float64)
        warped = cv2.warpPerspective(
            image, homography, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
        )
        return warped, homography
    return image, identity


def is_blank_page(image: np.ndarray) -> bool:
    """Fast (< 2 ms) blank-page detector for skipping empty scan backsides without touching text or dark pages."""
    if min(image.shape[:2]) < 16:
        small = image
    else:
        small = image[::4, ::4]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    p1, p99 = float(np.percentile(gray, 1)), float(np.percentile(gray, 99))
    return p99 >= 180.0 and not stands_out(p99 - p1, noise(gray))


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

    applied: list[str] = []

    if options.border_trim == "auto":
        trimmed, shift = trim_borders(image)
        if trimmed is not image:
            image = trimmed
            matrix = shift @ matrix
            applied.append("border_trim")
    elif options.border_trim != "none":
        raise ValueError(f"unknown border_trim method {options.border_trim}")

    if options.perspective == "auto":
        warped, homography = unwarp_perspective(image)
        if warped is not image:
            image = warped
            matrix = homography @ matrix
            applied.append("perspective")
    elif options.perspective != "none":
        raise ValueError(f"unknown perspective method {options.perspective}")

    if options.illumination in ("auto", "force"):
        lit = normalize_illumination(image, force=(options.illumination == "force"))
        if lit is not image:
            image = lit
            applied.append("illumination")
    elif options.illumination != "none":
        raise ValueError(f"unknown illumination method {options.illumination}")

    if options.contrast_boost in ("auto", "force"):
        boosted = boost_contrast(image, force=(options.contrast_boost == "force"))
        if boosted is not image:
            image = boosted
            applied.append("contrast_boost")
    elif options.contrast_boost != "none":
        raise ValueError(f"unknown contrast_boost method {options.contrast_boost}")

    if options.denoise == "median":
        image = cv2.medianBlur(image, 3)
        applied.append("denoise")
    elif options.denoise == "nlmeans":
        image = cv2.fastNlMeansDenoisingColored(image, None, 5, 5, 7, 21)
        applied.append("denoise")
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
        applied.append("deskew")
    else:
        angle = 0.0

    if options.binarize == "adaptive":
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        block = max(15, (min(gray.shape) // 30) | 1)
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 15)
        image = cv2.cvtColor(binary, cv2.COLOR_GRAY2RGB)
        applied.append("binarize")
    elif options.binarize != "none":
        raise ValueError(f"unknown binarize method {options.binarize}")

    return PreparedPage(image=image, to_original=np.linalg.inv(matrix), angle=angle, applied=tuple(applied))
