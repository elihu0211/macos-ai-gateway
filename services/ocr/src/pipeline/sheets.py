"""Papers that lie on one another: a receipt scanned on top of a bill. Found by the edge of the upper paper, with no
model, so that the lines of the one do not end up in the rows of the other.

The edge of a paper shows in a scan as a faint, unbroken, straight line, or as a small step where two papers differ in
tone. The rulings of a table look much the same, so an edge alone proves nothing. An upper sheet is a rectangle whose
sides are such edges or the border of the image, with an upright and a level edge that meet in a corner, and with the
writing of the lower paper cut off along them: the writing outside a table never runs into its frame. Beside an edge
the paper is flat. A wrinkle, a crease, the stripes of a photographed screen or the grain of a table can look like an
edge too, but there lines like it are everywhere, and one of them proves nothing.

What this misses costs nothing: the page is then read as one sheet, as every page without such an edge is.
"""
from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from itertools import product

import cv2
import numpy as np

LIGHT = 0.8  # of the paper's tone: anything darker is a ruling or writing
STEP = 1.5  # grey levels, averaged along the edge: less is noise even on a clean scan
SLANT = 0.05  # across per along, 3 degrees: the lower paper was straightened, the upper one lies as it lies
SHORTEST = 0.1  # share of the shorter side of the page: a shorter edge is a crease
LONGEST_GAP = 0.08  # share of the longer side: writing that crosses an edge hides it for a while
COVERED = 0.7  # share of a side of the rectangle that shows an edge, where no writing hides it
CLEAR = 0.4  # share of a side that no writing may hide
STRETCHES, SOMEWHERE = 5, 0.4  # of each of these parts of a side this share shows it: a table's frame ends before the page
MOST_EDGES = 10  # in each direction, the longest ones
SMALLEST, LARGEST = 0.02, 0.7  # share of the page an upper sheet takes
CUT_LINES = 2  # lines of writing that end at the edges
DARK = 0.6  # of the paper's tone: writing
PAPER = 0.72  # share of an upper sheet that is as light as the page: a picture in a frame is not a sheet
FAINT = 12  # grey levels: a paper edge is this close to the paper; a printed frame is darker
BESIDE = range(8, 56, 4)  # how far from an edge, to either side, its paper is looked at, in pixels
# share of the blank paper there, along all edges of a rectangle together, that may show marks of its own. On a flat
# sheet few do: beside sheets pasted onto scans 3 in 100 (median), 25 at the 99th of 100. On the 11 photographs of
# MDPBench where a wrinkle, a screen or a crease passed for an edge, no rectangle had fewer than 27 in 100
BUSY = 0.2

Box = tuple[int, int, int, int]  # x0, y0, x1, y1


def _marks(gray: np.ndarray, paper: float) -> tuple[np.ndarray, np.ndarray]:
    """Where a faint upright edge shows, and where one could: 1 or 0 for every pixel. Next to ink nothing can be told,
    for the rim of every stroke is as faint as an edge. Turn the image to find the level edges."""
    along = cv2.blur(gray.astype(np.float32), (1, 21))
    middle = cv2.erode(along, np.ones((1, 3), np.uint8))
    beside = cv2.blur(along, (3, 1))
    padded = cv2.copyMakeBorder(beside, 0, 0, 5, 5, cv2.BORDER_REPLICATE)
    left, right = padded[:, :-10], padded[:, 10:]  # what is 5 pixels to either side
    dip, step = np.minimum(left, right) - middle, cv2.absdiff(left, right)
    clear = cv2.erode(gray, np.ones((9, 25), np.uint8)) > LIGHT * paper
    # the grain of the scan, from places where nothing is
    nothing = np.flatnonzero(clear)[::97]
    grain = float(np.median(np.abs(along.ravel()[nothing] - beside.ravel()[nothing]))) if len(nothing) else 0.0
    least = max(STEP, 6 * grain)
    return (clear & (np.maximum(dip, step) > least)).view(np.uint8), clear.view(np.uint8)


class _Edge:
    """A straight edge that runs down the image: where it is at each height, and how much of it shows."""

    def __init__(self, at: float, slant: float, marks: np.ndarray):
        height, width = marks.shape
        self.rows = np.arange(height)
        self.columns = np.clip(np.round(at + slant * self.rows), 0, width - 1).astype(int)
        self.marked = marks[self.rows, self.columns] > 0
        self.length = int(np.count_nonzero(self.marked))
        self.middle = float(self.columns[height // 2])

    def survey(self, marks: np.ndarray, clear: np.ndarray) -> _Edge:
        """Counts, down to each height, the rows that show the edge and those that could. Hough finds a thousand
        lines on a page and ten of them are kept: only those are counted, and as plain numbers, for runs() asks for
        single ones many thousand times a page."""
        could = self.marked | (clear[self.rows, self.columns] > 0)
        self.shown, self.could = ([0, *np.cumsum(rows).tolist()] for rows in (self.marked, could))
        self.maps = marks, clear
        return self

    @cached_property
    def _beside(self) -> tuple[list[int], list[int]]:
        """Counts, down to each height, the marked and the blank pixels beside the edge. Made only when asked for:
        on most pages no edge goes far enough to be the side of anything."""
        clear = self.maps[1]
        columns = self.columns[:, None] + np.array([side * off for side in (-1, 1) for off in BESIDE])
        inside = (columns >= 0) & (columns < clear.shape[1])
        rows, columns = self.rows[:, None], np.clip(columns, 0, clear.shape[1] - 1)
        marked, blank = ([0, *np.cumsum(((image[rows, columns] > 0) & inside).sum(1)).tolist()] for image in self.maps)
        return marked, blank

    def beside(self, start: int, end: int) -> tuple[int, int]:
        """(marked pixels, blank pixels) on the paper beside the edge, between two heights."""
        marked, blank = self._beside
        return marked[end] - marked[start], blank[end] - blank[start]

    def _share(self, start: int, end: int) -> float | None:
        """The share of a stretch that shows the edge, of what is free of writing; None when most of it is not."""
        could = self.could[end] - self.could[start]
        return (self.shown[end] - self.shown[start]) / could if could >= CLEAR * (end - start) > 0 else None

    def runs(self, start: int, end: int) -> bool:
        """Whether the edge goes all the way from one height to another."""
        if (self._share(start, end) or 0.0) < COVERED:
            return False
        at = np.linspace(start, end, STRETCHES + 1).astype(int).tolist()
        parts = (self._share(first, last) for first, last in zip(at, at[1:]))
        return all(part is None or part >= SOMEWHERE for part in parts)


def _edges(gray: np.ndarray, paper: float, shortest: int, gap: int) -> list[_Edge]:
    """The longest upright edges, from left to right."""
    marks, clear = _marks(gray, paper)
    solid = cv2.morphologyEx(marks, cv2.MORPH_OPEN, np.ones((15, 1), np.uint8))
    found = cv2.HoughLinesP(solid, 1, np.pi / 720, threshold=shortest // 2, minLineLength=shortest, maxLineGap=gap)
    wide = cv2.dilate(solid, np.ones((1, 5), np.uint8))
    edges: list[_Edge] = []
    for x0, y0, x1, y1 in ([] if found is None else found.reshape(-1, 4).astype(float)):
        if abs(x1 - x0) <= SLANT * abs(y1 - y0):
            slant = (x1 - x0) / (y1 - y0)
            edges.append(_Edge(x0 - slant * y0, slant, wide))
    kept: list[_Edge] = []
    for edge in sorted(edges, key=lambda edge: -edge.length):
        if len(kept) == MOST_EDGES:
            break
        if all(abs(edge.middle - other.middle) > 12 for other in kept):
            kept.append(edge.survey(solid, clear))
    return sorted(kept, key=lambda edge: edge.middle)


def _touching(writing: np.ndarray, edge: _Edge, rows: np.ndarray, side: int) -> np.ndarray:
    """At which of these heights there is writing right beside the edge, on its left (-1) or its right (1)."""
    touched = np.zeros(len(rows), np.uint8)
    for off in range(3, 9):
        columns = edge.columns[rows] + side * off
        inside = (columns >= 0) & (columns < writing.shape[1])
        touched[inside] |= writing[rows[inside], columns[inside]]
    # the strokes of one line are a few pixels apart, two lines are further
    return cv2.morphologyEx(touched[:, None], cv2.MORPH_CLOSE, np.ones((9, 1), np.uint8))[:, 0]


def _cut(writing: np.ndarray, edge: _Edge, start: int, end: int, outward: int) -> int:
    """How many lines of writing run into the edge from outside and stop there, between two heights."""
    rows = np.arange(start, end)
    outside, within = (_touching(writing, edge, rows, side) for side in (outward, -outward))
    starts = np.flatnonzero(np.diff(np.concatenate([[0], outside]).astype(np.int8)) == 1)
    ends = np.flatnonzero(np.diff(np.concatenate([outside, [0]]).astype(np.int8)) == -1) + 1
    return sum(int(finish - begin >= 4 and not within[begin:finish].any()) for begin, finish in zip(starts, ends))


def find(image: np.ndarray) -> list[Box]:
    """The sheets that lie on top of a straightened RGB page, as rectangles in its pixels; [] for a plain page."""
    height, width = image.shape[:2]
    if min(height, width) < 300:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    paper = float(np.percentile(gray[::7, ::7], 80))
    shortest, gap = round(SHORTEST * min(height, width)), round(LONGEST_GAP * max(height, width))
    upright = _edges(gray, paper, shortest, gap)
    level = _edges(cv2.transpose(gray), paper, shortest, gap) if upright else []
    if not level:
        return []
    dark = (gray < DARK * paper).astype(np.uint8)
    # a ruling that runs into the edge is no writing
    rulings = cv2.max(cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, shortest // 2), np.uint8)),
                      cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((shortest // 2, 1), np.uint8)))
    writing = np.where(cv2.dilate(rulings, np.ones((5, 5), np.uint8)) > 0, 0, dark).astype(np.uint8)

    light: np.ndarray | None = None  # how many pixels as light as paper lie above and to the left of each place
    found: list[tuple[int, Box]] = []
    columns: list[_Edge | None] = [None, *upright]
    rows: list[_Edge | None] = [None, *level]
    for left, right, top, bottom in product(columns, columns, rows, rows):
        if (left is None and right is None) or (top is None and bottom is None):
            continue
        x0, x1 = round(left.middle) if left else 0, round(right.middle) if right else width
        y0, y1 = round(top.middle) if top else 0, round(bottom.middle) if bottom else height
        if x1 <= x0 or y1 <= y0:
            continue
        across, down = (x0 + x1) // 2, (y0 + y1) // 2  # an edge slants: its place is the one beside this rectangle
        x0, x1 = int(left.columns[down]) if left else 0, int(right.columns[down]) if right else width
        y0, y1 = int(top.columns[across]) if top else 0, int(bottom.columns[across]) if bottom else height
        if x1 - x0 < shortest or y1 - y0 < shortest or not SMALLEST <= (x1 - x0) * (y1 - y0) / (width * height) <= LARGEST:
            continue
        sides = [(edge, start, end) for edge, start, end in ((left, y0, y1), (right, y0, y1), (top, x0, x1),
                                                             (bottom, x0, x1)) if edge]
        if not all(edge.runs(start, end) for edge, start, end in sides):
            continue
        marked, blank = map(sum, zip(*(edge.beside(start, end) for edge, start, end in sides)))
        if marked > BUSY * blank:
            continue  # lines like these edges are all around them
        if light is None:  # few pages get this far, and the rectangles of one that does are many and large
            light = cv2.integral((gray > LIGHT * paper).view(np.uint8))
        if (light[y1, x1] - light[y0, x1] - light[y1, x0] + light[y0, x0]) / ((y1 - y0) * (x1 - x0)) < PAPER:
            continue  # a printed panel of pictures and colour, not a sheet of paper
        faint = paper - FAINT
        drawn = [gray[y0:y1, x] for x, edge in ((x0, left), (max(0, x1 - 1), right)) if edge and 0 < x < width - 1]
        drawn += [gray[y, x0:x1] for y, edge in ((y0, top), (max(0, y1 - 1), bottom)) if edge and 0 < y < height - 1]
        if any(float(np.median(side)) < faint for side in drawn if len(side)):
            continue  # a printed frame, not the faint edge of a sheet
        # only at an upright side: what stands just above a level line is a row of a table, and not cut off
        if sum(_cut(writing, edge, y0, y1, side) for edge, side in ((left, -1), (right, 1)) if edge) >= CUT_LINES:
            found.append(((x1 - x0) * (y1 - y0), (x0, y0, x1, y1)))
    kept: list[Box] = []
    # the largest first: a line printed across a receipt passes for an edge too, and its real one is further out
    for _, box in sorted(found, reverse=True):
        if all(min(box[2], other[2]) <= max(box[0], other[0]) or min(box[3], other[3]) <= max(box[1], other[1])
               for other in kept):
            kept.append(box)
    return sorted(kept, key=lambda box: (box[1], box[0]))


def corners(box: Box) -> np.ndarray:
    """A rectangle as a four-point polygon."""
    x0, y0, x1, y1 = box
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32)


def without(image: np.ndarray, polygons: Sequence[np.ndarray]) -> np.ndarray:
    """The page with these places painted in the colour of the paper around them; the same page when there are none."""
    if not polygons:
        return image
    page = image.copy()
    height, width = image.shape[:2]
    for polygon in polygons:
        (x0, y0), (x1, y1) = np.floor(polygon.min(0)).astype(int) - 12, np.ceil(polygon.max(0)).astype(int) + 12
        at = np.s_[max(0, y0):min(height, y1), max(0, x0):min(width, x1)]
        place = np.zeros(image[at].shape[:2], np.uint8)
        cv2.fillConvexPoly(place, np.round(polygon - (max(0, x0), max(0, y0))).astype(np.int32), 1)
        place = cv2.dilate(place, np.ones((7, 7), np.uint8))  # with its shadow
        around = image[at][place == 0].astype(np.int32)
        light = around[around.sum(1) >= np.percentile(around.sum(1), 60)] if len(around) else np.full((1, 3), 255)
        page[at][place > 0] = np.median(light, axis=0).astype(np.uint8)
    return page
