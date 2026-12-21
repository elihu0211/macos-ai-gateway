"""Erase a box so that it looks like blank paper: what is under it is replaced by what is around it.

Nothing of the old pixels is kept, and nothing of them is used to make the new ones: the paper is sampled from a
margin around the box, leaving out every box that is being erased, so a neighbouring field is never smeared in.
Flat paper is filled with its own colour; a textured or shaded background is filled by OpenCV's Telea inpainting,
which carries the surroundings inwards. A black box tells the next reader of the page that something was removed
and where; this does not, and it leaves a form's lines and cells for the OCR that follows to read around.

Two things are done so that nothing shows where the box was. The faint ripple that a JPEG leaves around a stroke
reaches a few pixels beyond any box that fits the stroke, and as a shadow of the characters it would stay: the
pixels around a box that are a little off the paper's brightness, and are reached from the box without crossing
ink, are made paper too. And the table lines that go across a box are not touched: the caller says which they are.
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from redaction.shapes import Box, Mask

RING = 8  # pixels of margin sampled around a box
MIN_SAMPLE = 24  # fewer paper pixels than this around a box and the whole page is sampled instead
FLAT = 3  # the paper counts as flat up to this spread (interquartile range) of its brightness
INK = 40  # a pixel this much darker or lighter than the paper is ink, not paper
RADIUS = 5  # neighbourhood of Telea inpainting, in pixels
LARGE = 200_000  # a hole bigger than this many pixels is filled flat, as inpainting a photo smears it anyway
FRINGE = 4  # how far beyond a box the ripple of a stroke is taken out, in pixels
FAINT = 8  # a pixel this far off the paper, and less than INK, is ripple; and at least this many times the grain...
GRAIN = 3.0  # ...(standard deviations of the paper's brightness), so that the paper's own texture is left as it is
SHIELD = 2  # pixels around ink that are not taken for ripple: they are the soft edge of that ink


def fringe(bright: np.ndarray, hole: Mask, box: Box, level: float, limit: float, lines: Mask | None) -> Mask:
    """The pixels within FRINGE of `box` that are ripple: off the paper's brightness by more than `limit`, but not ink
    (or the edge of it), and reached from the box without going through ink. `box` is in the coordinates of the arrays,
    which are a window of the page; `hole` has every box that is being erased, this one too."""
    height, width = bright.shape
    x0, y0, x1, y1 = box
    off = np.abs(bright.astype(np.int16) - level)
    ink = ((off > INK) & ~hole) | (lines if lines is not None else False)
    shield = cv2.dilate(ink.astype(np.uint8), np.ones((2 * SHIELD + 1,) * 2, np.uint8)).astype(bool)
    near = np.zeros((height, width), bool)
    near[max(0, y0 - FRINGE):min(height, y1 + FRINGE), max(0, x0 - FRINGE):min(width, x1 + FRINGE)] = True
    inside = np.zeros((height, width), bool)
    inside[y0:y1, x0:x1] = True
    open_ground = (near & ~shield & ~hole) | inside
    _, labels = cv2.connectedComponents(open_ground.astype(np.uint8), connectivity=4)
    touching = np.unique(labels[inside])
    reached = np.isin(labels, touching[touching > 0])  # the ground that is joined to the box
    return reached & ~inside & (off > limit) & (off <= INK)


def erase(image: Image.Image, boxes: list[Box], table: Mask | None = None, lines: Mask | None = None) -> Image.Image:
    """A new image with the boxes made to look like the paper around them. Built from pixels alone, as `paint` is.
    The pixels `table` marks, the table lines that cross a box, are not changed; `lines` are all the table lines of
    the page, which the ripple around a box is not taken out of."""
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
        sample = bright[ry0:ry1, rx0:rx1][keep]
        low, high = np.percentile(sample, (25, 75))
        level = float(np.median(sample))
        # the ripple around the box, which is made paper as well (and is never what a table line is made of)
        ripple = fringe(bright[ry0:ry1, rx0:rx1], hole[ry0:ry1, rx0:rx1], (x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0),
                        level, max(FAINT, GRAIN * float(high - low) / 1.349),
                        None if lines is None else lines[ry0:ry1, rx0:rx1])
        if high - low <= FLAT or (x1 - x0) * (y1 - y0) > LARGE:
            out[y0:y1, x0:x1] = np.median(around, axis=0)
            out[ry0:ry1, rx0:rx1][ripple] = np.median(around, axis=0)
            continue
        # textured paper: inpaint from the margin. Every box is a hole so that no erased pixel is used, and so is every
        # stroke of ink in the margin, such as the line of a table, which would otherwise be carried into the hole
        margin = RING + RADIUS
        cx0, cy0, cx1, cy1 = max(0, x0 - margin), max(0, y0 - margin), min(width, x1 + margin), min(height, y1 + margin)
        crop_bright = bright[cy0:cy1, cx0:cx1].astype(np.int16)
        ink = np.abs(crop_bright - int(level)) > INK
        mask = hole[cy0:cy1, cx0:cx1] | cv2.dilate(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        mask[ry0 - cy0:ry1 - cy0, rx0 - cx0:rx1 - cx0] |= ripple
        patch = cv2.inpaint(np.ascontiguousarray(source[cy0:cy1, cx0:cx1]), mask.astype(np.uint8) * 255, RADIUS,
                            cv2.INPAINT_TELEA)
        out[y0:y1, x0:x1] = patch[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0]
        out[ry0:ry1, rx0:rx1][ripple] = patch[ry0 - cy0:ry1 - cy0, rx0 - cx0:rx1 - cx0][ripple]
    if table is not None:
        out[table] = source[table]
    return Image.fromarray(out)
