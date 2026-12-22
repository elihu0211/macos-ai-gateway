"""The lines of a table: what a form is drawn with, and what erasing a field must not cut.

A ruling is a long, thin, straight stroke of ink. Long and thin tell it from a glyph and from a block of dark;
straight from a signature. Red ink is left out, so that the frame of a stamp is not taken for a line.

Two things are done with them, both only for text. A box that is grown around a value stops at a ruling instead of
going over it into the next cell (`fence`). And a ruling that runs on beyond a box at both ends is not erased where
the box crosses it (`protected`): it is the table's. One that begins or ends inside the box, such as the stroke of a
large character, is not: it is part of what is being erased.
"""
from __future__ import annotations

from typing import NamedTuple

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from redaction.color import red_ink
from redaction.shapes import Box, Mask

MIN_LENGTH = 0.03  # a ruling is at least this share of the longer side of the page long...
MIN_LENGTH_PIXELS = 24  # ...and never less than this
MAX_THICKNESS = 0.004  # and at most this share thick: more is a bar or a block, not a line
MIN_THICKNESS_PIXELS = 3
CONTRAST = 30  # ink is this much darker than the paper beside it, in brightness: a light grey line counts
SPAN = 0.5  # a ruling fences a box in when it runs along at least this share of the box
WINDOW = 8  # the paper is looked for in a window this many times as wide as the thickest line


class Rulings(NamedTuple):
    """The pixels of the lines that run across the page and of those that run down it, each with the paper pixels
    that touch it, which are the soft edge of its stroke."""
    horizontal: Mask
    vertical: Mask

    @property
    def both(self) -> Mask:
        return self.horizontal | self.vertical


def rulings(image: Image.Image) -> Rulings:
    """The table lines of the page."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    gray = np.asarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), dtype=np.uint8)
    height, width = gray.shape
    longest = max(height, width)
    length = max(MIN_LENGTH_PIXELS, round(MIN_LENGTH * longest))
    thick = max(MIN_THICKNESS_PIXELS, round(MAX_THICKNESS * longest))
    # the paper as it would be without the ink: a closing fills every dark stroke thinner than its window. The window
    # is much wider than a line is thick, so that a line that runs through heavy type or a block of ink is still dark
    window = np.ones((WINDOW * thick + 1,) * 2, np.uint8)
    paper = np.asarray(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, window), dtype=np.int16)
    dark = (paper - gray.astype(np.int16)) > CONTRAST
    red = red_ink(np.asarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), dtype=np.uint8)) > 0
    ink: NDArray[np.uint8] = (dark & ~red).astype(np.uint8)

    def along(strip: tuple[int, int], block: tuple[int, int]) -> Mask:
        """Where ink forms a strip as long as `strip` says, and is not part of a block as thick as `block` says."""
        kernel = cv2.getStructuringElement
        strokes = np.asarray(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel(cv2.MORPH_RECT, strip)), dtype=np.uint8)
        blocks = np.asarray(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel(cv2.MORPH_RECT, block)), dtype=np.uint8)
        lines = strokes & (1 - blocks)
        edge = np.asarray(cv2.dilate(lines, np.ones((3, 3), np.uint8)), dtype=np.uint8) & (1 - ink)
        return (lines | edge).astype(bool)

    return Rulings(horizontal=along((length, 1), (length, thick + 1)), vertical=along((1, length), (thick + 1, length)))


def fence(core: Box, grown: Box, lines: Rulings) -> Box:
    """`grown`, a box that was made by adding margin to `core`, with each side held back where a ruling that runs
    along that side lies in the margin. The margin is there so that a stroke is not cut short; it is not there to be
    painted over the next cell."""
    cx0, cy0, cx1, cy1 = core
    gx0, gy0, gx1, gy1 = grown
    both = lines.both

    def ruled(band: Mask) -> bool:
        return band.size > 0 and float(band.mean()) >= SPAN

    x0, y0, x1, y1 = gx0, gy0, gx1, gy1
    for y in range(cy0 - 1, gy0 - 1, -1):  # upwards from the core, a row at a time
        if ruled(both[y:y + 1, cx0:cx1]):
            y0 = y + 1
            break
    for y in range(cy1, gy1):
        if ruled(both[y:y + 1, cx0:cx1]):
            y1 = y
            break
    for x in range(cx0 - 1, gx0 - 1, -1):
        if ruled(both[cy0:cy1, x:x + 1]):
            x0 = x + 1
            break
    for x in range(cx1, gx1):
        if ruled(both[cy0:cy1, x:x + 1]):
            x1 = x
            break
    return x0, y0, x1, y1


def protected(lines: Rulings, boxes: list[Box]) -> Mask:
    """The pixels inside the boxes that belong to a ruling that goes on beyond the box at both ends."""
    keep = np.zeros(lines.horizontal.shape, dtype=bool)
    for mask, horizontal in ((lines.horizontal, True), (lines.vertical, False)):
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        if count <= 1:
            continue
        found = np.asarray(labels)
        sizes = np.asarray(stats, dtype=np.int64)
        for x0, y0, x1, y1 in boxes:
            inside = found[y0:y1, x0:x1]
            for label in np.unique(inside):
                if label == 0:
                    continue
                x, y, w, h = (int(v) for v in sizes[label][:4])
                beyond = (x < x0 and x + w > x1) if horizontal else (y < y0 and y + h > y1)
                if beyond:
                    keep[y0:y1, x0:x1] |= inside == label
    return keep
