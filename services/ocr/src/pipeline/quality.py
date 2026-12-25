"""How good a page is to read from. Measured with no model, on the page as it came and on the lines found on it.

The defects are the ones OCR services name for a scan or a photo (Google Document AI's image quality: blurry, noisy,
dark, faint, text too small, text cut off). Nothing here changes a page or a reading: the numbers go into the result,
so that a caller can ask for a better scan instead of trusting what was read from a poor one.

Every measure is taken where the writing is, because that is what has to be read: a page of sharp print beside a
blurred photograph is a sharp page. A page on which no line was found is measured as a whole, and a sheet with
nothing on it has no quality.

LIMITS holds, for each measure, the value at which nothing is lost yet and the value at which reading has clearly
suffered. They are those of the engine that reads the page: Apple Vision draws its boxes higher around the same
writing than the detector does, and loses more to blur and to noise. How they were found:
docs/en/ocr-evaluation.md, "Image quality".
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import cv2
import numpy as np

MOST_LINES = 48  # lines looked at, spread evenly over the page
WIDEST = 1024  # pixels of a line looked at, from its middle
EDGE = 0.98  # the share of a line's pixels that change less from one to the next than its edges do
SHARP = 2.0  # pixels the sharpest edge takes, as it is measured here
USUAL = 32.0  # pixels: the line height the limit of the noise is for
ENDS = (0.0005, 0.9995)  # the shares of a page's pixels taken for its darkest and its lightest level
FLAT = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.int16)  # what is left of this is noise (Immerkaer 1996)
DARK = 0.5  # of the whole range: where the paper is darker, too little contrast is called dark and not faint

# measure: the defect it shows
DEFECTS = {"text_height": "text_too_small", "blur": "blurry", "contrast": "faint", "noise": "noisy",
           "cut_off": "text_cut_off"}
# engine: measure: (no loss up to here, clearly worse from here on), with the corrections of pipeline/preprocess/stages/lighting.py made
#   text_height  pixels, of the median line
#   blur         what widens an edge beyond SHARP, as a share of the height of its line
#   contrast     between writing and paper, of the whole range
#   noise        its standard deviation, as a share of the contrast, for lines USUAL high: larger writing bears
#                more of it in proportion, and smaller writing less
#   cut_off      share of the lines that run out of the image; chosen, not measured
LIMITS: dict[str, dict[str, tuple[float, float]]] = {
    "pp-ocr": {"text_height": (12.0, 9.0), "blur": (0.07, 0.11), "contrast": (0.07, 0.03), "noise": (0.12, 0.24),
               "cut_off": (0.0, 0.2)},  # hybrid-ocr finds and reads its lines the same way
    "apple-vision": {"text_height": (22.0, 15.0), "blur": (0.04, 0.08), "contrast": (0.06, 0.02),
                     "noise": (0.09, 0.20), "cut_off": (0.0, 0.2)},
}
# engine: the limits of the contrast where a page is read as it came (preprocess.full_range turned off): what the
# detector and Apple Vision make of a faded page by themselves
AS_IT_CAME: dict[str, tuple[float, float]] = {"pp-ocr": (0.28, 0.15), "apple-vision": (0.10, 0.05)}


def limits_for(engine: str, spread: bool = True) -> dict[str, tuple[float, float]]:
    """The limits a page read by this engine is graded by. spread: whether a faded page has its levels spread out
    before it is read, without which it takes far more contrast to read one."""
    return LIMITS[engine] if spread else {**LIMITS[engine], "contrast": AS_IT_CAME[engine]}


def _levels(values: np.ndarray, *shares: float) -> list[float]:
    """Percentiles of 8 bit values, by counting: sorting every line costs more than reading it."""
    counted = np.cumsum(np.bincount(values.reshape(-1), minlength=256))
    return [float(np.searchsorted(counted, share * counted[-1], side="left")) for share in shares]


def _box(line: Mapping[str, Any], width: int, height: int) -> tuple[int, int, int, int] | None:
    x0, y0, x1, y1 = (int(round(float(value))) for value in line["bbox"])
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width, x1), min(height, y1)
    return (x0, y0, x1, y1) if x1 - x0 >= 4 and y1 - y0 >= 4 else None


def _height(line: Mapping[str, Any]) -> float:
    """The height of the writing: the short side of the line's polygon, or of its box."""
    polygon = line.get("polygon")
    if polygon is not None and len(polygon) == 4:
        points = np.asarray(polygon, np.float64)
        sides = np.linalg.norm(points - np.roll(points, -1, axis=0), axis=1)
        return float(min((sides[0] + sides[2]) / 2, (sides[1] + sides[3]) / 2))
    x0, y0, x1, y1 = line["bbox"]
    return float(min(x1 - x0, y1 - y0))


def _line(gray: np.ndarray) -> tuple[float, float, float]:
    """A line cut from the grey page -> (the level of its paper, of its writing, the width of an edge in pixels)."""
    low, paper, high = _levels(gray, 0.05, 0.5, 0.95)  # most of a line is paper, whichever of the two is the lighter
    ink = low if paper - low >= high - paper else high
    # from one pixel to the next but one, halved: a sharp edge between two pixels gives half the contrast, so its
    # width comes out as 2, and one that takes 6 pixels to get from paper to ink as 6
    across = cv2.absdiff(gray[:, 2:], gray[:, :-2])
    down = cv2.absdiff(gray[2:, :], gray[:-2, :])
    steepest = max(_levels(across, EDGE)[0], _levels(down, EDGE)[0]) / 2
    return paper, ink, abs(paper - ink) / steepest if steepest > 0 else float("inf")


def _runs_out(gray: np.ndarray, box: tuple[int, int, int, int], paper: float, contrast: float) -> bool:
    """Whether the writing of a line goes on to the edge of the image, where the rest of it is missing. The box of
    a line near the edge reaches it too, so the two outermost rows of pixels have to have ink in them."""
    height, width = gray.shape
    x0, y0, x1, y1 = box
    strips = [gray[y0:y1, :2]] * (x0 <= 1) + [gray[y0:y1, -2:]] * (x1 >= width - 1) + [
        gray[:2, x0:x1]] * (y0 <= 1) + [gray[-2:, x0:x1]] * (y1 >= height - 1)
    return contrast >= 16 and any(
        np.count_nonzero(np.abs(strip.astype(np.int16) - paper) > contrast / 2) >= 2 for strip in strips)


def noise(gray: np.ndarray) -> float:
    """The standard deviation of the noise, in grey levels. Half of a page and more is flat paper, where anything
    that is left of FLAT is noise, so the median is taken: the edges of the writing do not count."""
    height, width = gray.shape
    part = gray[max(0, height // 2 - 512):height // 2 + 512, max(0, width // 2 - 512):width // 2 + 512]
    if min(part.shape) < 8:
        return 0.0
    left = np.abs(cv2.filter2D(part, cv2.CV_16S, FLAT, borderType=cv2.BORDER_REFLECT))
    counted = np.cumsum(cv2.calcHist([left.astype(np.uint16)], [0], None, [2041], [0, 2041]))  # 8 * 255 at most
    return float(np.searchsorted(counted, counted[-1] / 2)) / (6 * 0.6745)


def stands_out(spread: float, grain: float) -> bool:
    """Whether levels that far apart are more than the noise of a sheet with nothing on it."""
    return spread > 8 + 8 * grain


def _good(value: float, fine: float, poor: float) -> float:
    """1 at `fine` and beyond, 0 at `poor` and beyond, a straight line between them."""
    return float(np.clip((value - poor) / (fine - poor), 0.0, 1.0))


def _graded(measures: dict[str, float | None], limits: Mapping[str, tuple[float, float]]) -> dict[str, Any]:
    felt = dict(measures)
    if felt["noise"] is not None:
        felt["noise"] *= USUAL / (felt["text_height"] or USUAL)
    goodness = {name: _good(value, fine, poor) for name, (fine, poor) in limits.items()
                if (value := felt[name]) is not None}
    defects = [DEFECTS[name] for name, good in goodness.items() if good < 0.5]
    brightness = measures["brightness"]
    if "faint" in defects and brightness is not None and brightness < DARK:
        defects[defects.index("faint")] = "dark"  # the same loss, and another thing to do about it
    return {"score": round(min(goodness.values()), 2), "defects": defects, **measures}


def _without_lines(gray: np.ndarray, limits: Mapping[str, tuple[float, float]]) -> dict[str, Any] | None:
    """A page on which no line was found, as a whole: what is on it still stands out from its paper. None for a
    sheet with nothing on it; a sheet too dark for anything to stand out on it is dark, written on or not."""
    darkest, paper, lightest = _levels(gray[::2, ::2], ENDS[0], 0.5, ENDS[1])
    ink = darkest if paper - darkest >= lightest - paper else lightest
    contrast, grain = abs(paper - ink), noise(gray)
    measures = {"text_height": None, "blur": None, "contrast": round(contrast / 255, 3),
                "brightness": round(max(paper, ink) / 255, 3), "noise": round(grain / max(contrast, 1.0), 3),
                "cut_off": None}
    if stands_out(contrast, grain):
        return _graded(measures, limits)
    if measures["brightness"] >= limits["contrast"][0]:  # light enough for writing to have shown on it
        return None
    return {"score": 0.0, "defects": ["dark"], **measures}


def measure(pixels: np.ndarray, lines: Sequence[Mapping[str, Any]], engine: str = "pp-ocr",
            spread: bool = True) -> dict[str, Any] | None:
    """An RGB page and the lines read on it (`bbox`, and `polygon` where there is one, in the pixels of the page) ->
    `score` from 0 to 1, the `defects` that pull it below a half, and the measures themselves. None for a page with
    nothing on it. engine and spread: whose limits the page is graded by, as limits_for() gives them.

    The score is that of the worst measure: a sharp page that is too dark to read is not half good."""
    height, width = pixels.shape[:2]
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    boxes = [(line, box) for line in lines if (box := _box(line, width, height))]
    limits = limits_for(engine, spread)
    if not boxes:
        return _without_lines(gray, limits)
    step = max(1, -(-len(boxes) // MOST_LINES))
    lights, contrasts, blurs, cut = [], [], [], 0
    for line, (x0, y0, x1, y1) in boxes[::step]:
        middle = (x0 + x1) // 2  # of a long line the middle is enough
        part = gray[y0:y1, max(x0, middle - WIDEST // 2):min(x1, middle + WIDEST // 2)]
        paper, ink, edge = _line(part)
        cut += _runs_out(gray, (x0, y0, x1, y1), paper, abs(paper - ink))
        lights.append(max(paper, ink))  # the paper, or on a dark ground the writing: how much light there is
        contrasts.append(abs(paper - ink))
        # widths add up as squares: the edge of a sharp page, and what blur made of it
        blurs.append(math.sqrt(max(0.0, edge * edge - SHARP * SHARP)) / max(1.0, _height(line)))
    contrast = float(np.median(contrasts))
    blur = float(np.median(blurs))
    return _graded(limits=limits, measures={
        "text_height": round(float(np.median([_height(line) for line, _ in boxes])), 1),
        # without an edge anywhere, nothing in these boxes can be told from the paper
        "blur": round(blur, 3) if np.isfinite(blur) else 1.0,
        "contrast": round(contrast / 255, 3),
        "brightness": round(float(np.median(lights)) / 255, 3),
        "noise": round(noise(gray) / max(contrast, 1.0), 3),
        "cut_off": round(cut / len(lights), 3),
    })
