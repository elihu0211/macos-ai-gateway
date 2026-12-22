"""Red ink: the stamps and seals that are red.

Found by colour alone, with no model: a Taiwan company or personal seal is nearly always red, and the layout
model does not recognise every one of them. What is found is a compact patch of red that is large enough to be
a stamp. That also catches a red logo or a block of red text; it does not catch a blue or a black stamp.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from redaction.shapes import Box, Ink

# OpenCV hue runs 0 to 179, and red wraps around its ends, so the window is the first 8 and the last 7 steps:
# within 16 degrees of pure red. Wider takes in the orange and brown of skin and wood. A faded stamp is still red but
# pale, so the saturation floor is not high; the value floor keeps shadows out.
HUE_LOW, HUE_HIGH = 8, 172
MIN_SATURATION, MIN_VALUE = 100, 60

WORKING_SIDE = 1000  # the longer side the page is shrunk to for the search: it is the shape that matters
MIN_SIDE = 0.03  # a stamp is at least this share of the shorter side of the page, in both directions
MAX_ELONGATION = 4  # and no more than this much longer than wide: a red line of text is much more
MIN_INK = 0.04  # share of the patch that is red ink: the strokes of a seal are sparse, but not that sparse
MAX_AREA = 0.5  # share of the page: a page that is red all over has no stamp on it


def red_ink(hsv: NDArray[np.uint8]) -> Ink:
    """255 where the pixel (in HSV, as OpenCV has it) is red enough to be a stamp's ink, 0 elsewhere."""
    low = cv2.inRange(hsv, (0, MIN_SATURATION, MIN_VALUE), (HUE_LOW, 255, 255))
    high = cv2.inRange(hsv, (HUE_HIGH, MIN_SATURATION, MIN_VALUE), (179, 255, 255))
    return np.asarray(cv2.bitwise_or(low, high), dtype=np.uint8)


def red_boxes(image: Image.Image) -> list[Box]:
    """Boxes, in pixels of `image`, of the compact patches of red ink on it that are large enough to be a stamp."""
    width, height = image.size
    shrink = min(1.0, WORKING_SIDE / max(width, height))
    small = image.convert("RGB")
    if shrink < 1:
        small = small.resize((max(1, round(width * shrink)), max(1, round(height * shrink))), Image.Resampling.BOX)
    red = red_ink(np.asarray(cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2HSV), dtype=np.uint8))

    h, w = red.shape
    # the ring, the characters and the star of one seal are apart: join them across a gap of about 1.5% of the page
    gap = max(2, round(0.015 * min(h, w)))
    joined = cv2.morphologyEx(red, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * gap + 1,) * 2))
    count, _, found_stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    stats = np.asarray(found_stats, dtype=np.int64)  # one row per patch: x, y, width, height, area

    found: list[Box] = []
    for i in range(1, count):
        x, y, bw, bh, _ = (int(v) for v in stats[i])
        if min(bw, bh) < MIN_SIDE * min(h, w) or max(bw, bh) > MAX_ELONGATION * min(bw, bh):
            continue
        if bw * bh > MAX_AREA * h * w:
            continue
        if cv2.countNonZero(red[y:y + bh, x:x + bw]) < MIN_INK * bw * bh:
            continue
        # back to the pixels of the page, rounded outwards; the closing did not grow the patch beyond its ink
        found.append((max(0, math.floor(x / shrink)), max(0, math.floor(y / shrink)),
                      min(width, math.ceil((x + bw) / shrink)), min(height, math.ceil((y + bh) / shrink))))
    # a patch inside another one (a star in a ring that the closing did not reach) is painted with its ring anyway
    found = [box for box in found if not any(other != box and other[0] <= box[0] and other[1] <= box[1]
                                             and other[2] >= box[2] and other[3] >= box[3] for other in found)]
    return sorted(found, key=lambda box: (box[1], box[0]))
