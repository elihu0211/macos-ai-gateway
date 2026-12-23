"""Sticky notes on a page: patches of one light, clear colour with straight sides. What is written on one belongs to
no row, table or field of the paper under it.

Found by colour and shape alone, with no model. Coloured paper is no note, for it is the whole page; nor is a table
header with a coloured ground, which has rulings around it or several cells in it; nor a stroke of a marker pen, which
is as high as one line of print; nor a pale seal of solid ink, whose characters are bare paper. A printed highlight, a tinted button and a photograph are no note either: the patch
of a note is its own light colour almost throughout, and that colour stays clear even where it is palest.
"""
from __future__ import annotations

import cv2
import numpy as np

from pipeline.detector import crop_line, order_corners

WORKING_SIDE = 1600  # the longer side the page is shrunk to for the search
MIN_SATURATION, MIN_VALUE = 26, 140  # of 255, on white paper: a pastel, and light enough to write on
HUE_SPREAD = 9  # of 180: the paper of a note has one colour
SHORT_SIDE, LONG_SIDE = 0.022, 0.4  # shares of the longer side of the page
FILLED = 0.9  # share of its rectangle that the patch fills
PAPER = 0.8  # share of the patch that is the note's own light colour
EVEN = 30  # of 255: saturation at the 20th percentile; print, a pale wash and a photograph fall below
VIVID = 110  # of 255: median saturation; a printed bar is stronger than the paper of a note
INK = 0.08  # share of the patch that is dark: a QR code, not the writing on a note
CARVED = 0.05  # share of the inside that is as light as the rest with less than half its colour: characters cut out of a seal
RULED = 0.5  # share of a side with a dark ruling along it: the ground of a cell
DARK = 110  # of 255: a ruling or writing
CELLS = 3  # its writing falls apart into this many pieces side by side: a header
MARGIN = 5  # pixels around the patch in which a ruling still belongs to it


def _ruled(dark: np.ndarray) -> bool:
    """Whether a dark line runs along a side of the patch or right through it. A note that lies over a table hides
    the rulings; they end at its sides."""
    for ink in (dark, np.ascontiguousarray(dark.T)):
        length = ink.shape[1] - 2 * MARGIN
        piece = max(8, length // 5)
        ink = np.pad(ink, ((0, 0), (piece, piece)))  # OpenCV takes what is outside an image for ink
        across = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, piece), np.uint8))
        if cv2.dilate(across, np.ones((5, 1), np.uint8)).sum(1).max() >= RULED * length:
            return True
    return False


def _cells(dark: np.ndarray) -> int:
    """Pieces of writing side by side, further apart than the patch is high: the labels of a header."""
    inside = dark[2 * MARGIN:-2 * MARGIN, 2 * MARGIN:-2 * MARGIN]
    ink = inside.any(0).astype(np.uint8)[None]
    gap = max(3, inside.shape[0])
    joined = cv2.morphologyEx(np.pad(ink, ((0, 0), (gap, gap))), cv2.MORPH_CLOSE, np.ones((1, gap), np.uint8))[0]
    return int(np.count_nonzero(np.diff(joined.astype(np.int8)) == 1))


def find(image: np.ndarray) -> list[np.ndarray]:
    """The sticky notes on a straightened RGB page, as four-point polygons in its pixels, from top to bottom."""
    height, width = image.shape[:2]
    shrink = min(1.0, WORKING_SIDE / max(height, width))
    small = image if shrink == 1 else cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                                                 interpolation=cv2.INTER_AREA)
    hue, saturation, value = cv2.split(cv2.cvtColor(small, cv2.COLOR_RGB2HSV))
    coloured = ((saturation >= MIN_SATURATION) & (value >= MIN_VALUE)).astype(np.uint8)
    longest = max(small.shape[:2])
    if not coloured.any() or coloured.mean() > 0.5:  # coloured paper
        return []
    coloured = cv2.morphologyEx(coloured, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    size = max(3, round(0.008 * longest))  # over the writing on a note
    joined = cv2.morphologyEx(coloured, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
    found: list[np.ndarray] = []
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        centre, sides, angle = cv2.minAreaRect(contour)
        if not (min(sides) >= SHORT_SIDE * longest and max(sides) <= LONG_SIDE * longest):
            continue
        if cv2.contourArea(contour) < FILLED * sides[0] * sides[1]:
            continue
        x, y, across, down = cv2.boundingRect(contour)
        tones = hue[y:y + down, x:x + across][coloured[y:y + down, x:x + across] > 0].astype(np.int16)
        apart = np.abs((tones - int(np.median(tones)) + 90) % 180 - 90)  # hue is a circle
        if float(np.percentile(apart, 80)) > HUE_SPREAD:
            continue
        wider = order_corners(cv2.boxPoints((centre, (sides[0] + 2 * MARGIN, sides[1] + 2 * MARGIN), angle)))
        around = (cv2.cvtColor(crop_line(small, wider), cv2.COLOR_RGB2GRAY) < DARK).astype(np.uint8)
        if not _ruled(around) and _cells(around) < CELLS:
            polygon = order_corners(cv2.boxPoints((centre, sides, angle))) / np.float32(shrink)
            # rulings that survive the shrink can vanish; look again on the page itself
            wide = order_corners(cv2.boxPoints(((centre[0] / shrink, centre[1] / shrink),
                                                (sides[0] / shrink + 2 * MARGIN, sides[1] / shrink + 2 * MARGIN), angle)))
            full = (cv2.cvtColor(crop_line(image, wide), cv2.COLOR_RGB2GRAY) < DARK).astype(np.uint8)
            if not _ruled(full) and _paper(image, polygon):
                found.append(polygon)
    return sorted(found, key=lambda polygon: (float(polygon[:, 1].min()), float(polygon[:, 0].min())))


def _paper(image: np.ndarray, polygon: np.ndarray) -> bool:
    """Whether the patch is one light colour, not a highlight with gaps, a pale button, a seal or a photograph."""
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.round(polygon).astype(np.int32), 1)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    pixels = hsv[mask > 0]
    if not len(pixels):
        return False
    rim = 2 * round(0.06 * float(min(np.linalg.norm(polygon[0] - polygon[1]), np.linalg.norm(polygon[1] - polygon[2])))) + 1
    inside = hsv[cv2.erode(mask, np.ones((rim, rim), np.uint8)) > 0].astype(np.int16)
    _, colour, light = np.median(inside, axis=0) if len(inside) else (0, 0, 0)
    if np.count_nonzero((inside[:, 1] < 0.5 * colour) & (inside[:, 2] >= light - 5)) > CARVED * len(inside):
        return False
    coloured = (pixels[:, 1] >= MIN_SATURATION) & (pixels[:, 2] >= MIN_VALUE)
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)[mask > 0]
    return bool(coloured.mean() >= PAPER and float(np.percentile(pixels[:, 1], 20)) >= EVEN
                and float(np.median(pixels[:, 1])) <= VIVID and float((gray < DARK).mean()) <= INK)
