"""Erase a box so that it looks like blank paper: what is under it is replaced by what is around it.

Nothing of the old pixels is kept, and nothing of them is used to make the new ones: the paper is sampled from a
margin around the box, leaving out every box that is being erased, so a neighbouring field is never smeared in.
Flat paper is filled with its own colour; a textured or shaded background is filled by OpenCV's Telea inpainting,
which carries the surroundings inwards. A black box tells the next reader of the page that something was removed
and where; this does not, and it leaves a form's lines and cells for the OCR that follows to read around.
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from redaction.shapes import Box

RING = 8  # pixels of margin sampled around a box
MIN_SAMPLE = 24  # fewer paper pixels than this around a box and the whole page is sampled instead
FLAT = 3  # the paper counts as flat up to this spread (interquartile range) of its brightness
INK = 40  # a pixel this much darker or lighter than the paper is ink, not paper
RADIUS = 5  # neighbourhood of Telea inpainting, in pixels
LARGE = 200_000  # a hole bigger than this many pixels is filled flat, as inpainting a photo smears it anyway


def erase(image: Image.Image, boxes: list[Box]) -> Image.Image:
    """A new image with the boxes made to look like the paper around them. Built from pixels alone, as `paint` is."""
    source = np.asarray(image.convert("RGB"))
    height, width = source.shape[:2]
    clipped = [(max(0, x0), max(0, y0), min(width, x1), min(height, y1)) for x0, y0, x1, y1 in boxes]
    clipped = [box for box in clipped if box[0] < box[2] and box[1] < box[3]]
    hole = np.zeros((height, width), bool)
    for x0, y0, x1, y1 in clipped:
        hole[y0:y1, x0:x1] = True
    out = source.copy()
    if not clipped:
        return Image.fromarray(out)

    bright = cv2.cvtColor(source, cv2.COLOR_RGB2GRAY)
    page = source[~hole]  # every pixel that is not going to be erased, for a box with no paper around it
    page_colour = np.median(page, axis=0) if len(page) else np.array([255, 255, 255])

    for x0, y0, x1, y1 in clipped:
        rx0, ry0, rx1, ry1 = max(0, x0 - RING), max(0, y0 - RING), min(width, x1 + RING), min(height, y1 + RING)
        keep = ~hole[ry0:ry1, rx0:rx1]
        around = source[ry0:ry1, rx0:rx1][keep]
        if len(around) < MIN_SAMPLE:
            out[y0:y1, x0:x1] = page_colour
            continue
        low, high = np.percentile(bright[ry0:ry1, rx0:rx1][keep], (25, 75))
        if high - low <= FLAT or (x1 - x0) * (y1 - y0) > LARGE:
            out[y0:y1, x0:x1] = np.median(around, axis=0)
            continue
        # textured paper: inpaint from the margin. Every box is a hole so that no erased pixel is used, and so is every
        # stroke of ink in the margin, such as the line of a table, which would otherwise be carried into the hole
        margin = RING + RADIUS
        cx0, cy0, cx1, cy1 = max(0, x0 - margin), max(0, y0 - margin), min(width, x1 + margin), min(height, y1 + margin)
        crop_bright = bright[cy0:cy1, cx0:cx1].astype(np.int16)
        ink = np.abs(crop_bright - int(np.median(bright[ry0:ry1, rx0:rx1][keep]))) > INK
        mask = (hole[cy0:cy1, cx0:cx1] | cv2.dilate(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool))
        patch = cv2.inpaint(np.ascontiguousarray(source[cy0:cy1, cx0:cx1]), mask.astype(np.uint8) * 255, RADIUS,
                            cv2.INPAINT_TELEA)
        out[y0:y1, x0:x1] = patch[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0]
    return Image.fromarray(out)
