"""Red and blue stamps over dark writing: find them, take a red stamp's ink off so that the writing can be read, and
mark the lines under either; and find every such stamp, for the places of a form that should carry one.

Dark ink under a red stamp stays dark in the red channel, where the stamp is nearly as light as the paper, so the ink
of a red stamp that lies over dark writing is taken off. A blue stamp is not taken off: a scan blends it into the
writing, and the writing under it takes the stamp's colour, so taking the blue off takes the writing with it. The lines
under a blue stamp are still marked for a person. A stamp on empty paper, coloured printing and what somebody wrote in
red or blue stay as they are. Blue is also the colour of most pens, so a blue patch has to have the closed outline of a
stamp. A blue block of printing, such as a banner, is filled with ink; a stamp is a ring and its characters, and most of
it is paper. A scan blends a blue stamp into the writing, so that writing is no longer dark in the blue channel: what
is dark in every channel, and not the stamp's own colour, is the writing.

A stamp also misleads the text detector, which cuts the writing where the ring crosses it or joins it to the
characters of the stamp. So the lines under a stamp are looked for again on the page without its ink, and only those
lines are exchanged: every other line keeps its box and its pixels.

Found by colour and shape alone, with no model. The de-identification service looks for red seals in the same way
(services/redact/src/redaction/color.py), to paint them over whether something is written there or not.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, NamedTuple

import cv2
import numpy as np


@dataclass(frozen=True)
class Colour:
    """The ink of a stamp. OpenCV hue runs 0 to 179, and red lies around 0. Saturation and value are those of the ink on
    white paper, 0 to 255: a faint stamp is pale, and dark ink can have a tint too."""

    name: Literal["red", "blue"]
    channel: int  # of RGB, the one in which this ink is nearly as light as paper
    hues: tuple[tuple[int, int], ...]
    min_saturation: int
    min_value: int
    closed: bool  # only a patch with a closed outline is a stamp: pens have this colour too


RED = Colour("red", 0, ((0, 10), (170, 179)), 38, 128, False)
BLUE = Colour("blue", 2, ((95, 130),), 60, 60, True)
OUTLINE, FULL = 0.85, 0.75  # a closed outline: ink along this share of it, and a patch that fills this share of it
PAPER = 0.2  # of the longer side: the paper is the brightest within half of this
WORKING_SIDE = 1000  # the longer side the page is shrunk to for the search
RULING = 0.08  # share of the longer side: a straight red line this long belongs to a form
GAP = 0.015  # share of the shorter side: ink closer than this belongs to the same stamp
MIN_SIDE = 0.02  # share of the shorter side: anything smaller is a tick or a dot
MIN_SOLID = 0.6  # share of its convex outline that a patch in a corner of the image fills
DARK = 0.6  # of the stamp's own ink in its channel: what is darker is writing
NEUTRAL = 48  # channels this close are not the stamp's own ink
UNDER = 0.63  # of the paper: writing under a blue stamp is this dark in every channel
MIN_DARK = 0.01  # share of the stamp's area
MIN_APART = 0.04  # share of the stamp's area
MIN_PAPER = 0.65  # share of what lies around the stamp
WHITE = 0.78  # of the stamp's ink in its channel: this and lighter becomes paper
MIN_TOUCH = 0.01  # writing under a stamp, in squares of the line's height, that makes it a line under that stamp
MIN_WRITING = 0.05  # the same, for a line of writing: less is a stroke that crosses the characters of the stamp
MOST = 0.6  # share of a line, or of its writing, that makes the line part of another one
TALLER = 2  # times as high as any other line on the page, and higher than the stamp: this is not a line
MOST_LINES = 20  # whole lines within a stamp: around more of them it is a coloured frame
COLOURED_LINE = 0.1  # share of a line that is ink of this colour: such a line is printed or written in it
RING = 0.5  # share of a blue stamp that its ink may fill: more, and the patch is a printed block
INNER = 0.05  # share of the inside of a blue stamp that is its own ink: a printed ring has black text, not blue
# of a stamp that is looked for whether it lies over writing or not
SMALLEST = 0.035  # share of the shorter side of the page: 7 mm on A4, larger than print and smaller than a seal
MAX_ELONGATION = 4  # times as long as wide
MAX_SIDE = 0.5  # share of the shorter side of the page
BORDER = 0.05  # of the stamp's width: ink this close to its outline is its border
MIN_BORDER = 0.8  # share of the outline
WHOLE = 0.95  # the same for a frame that is taken out of a larger patch
WITHIN = 0.12  # of the stamp's width: past this, its ink is its text
MIN_INSIDE = 0.02  # share of what is within
MIN_TAKEN = 0.9  # share of the ink of a patch that the stamps in it have

Part = Literal["over", "text"]  # what a stamp is to a line: it lies over it, or the line is the stamp's own text


@dataclass(frozen=True)
class Stamp:
    """A stamp with writing under it. The masks are cut to `box`."""

    box: tuple[int, int, int, int]  # x0, y0, x1, y1
    area: np.ndarray  # bool: the stamp's outline, filled
    dark: np.ndarray  # bool: the writing within the outline, without the lines of a table
    ink: float  # the stamp's ink in its channel
    colour: Colour = RED

    @property
    def at(self) -> tuple[slice, slice]:
        x0, y0, x1, y1 = self.box
        return np.s_[y0:y1, x0:x1]


class Found(NamedTuple):
    """A stamp, whether it lies over writing or not."""

    box: Sequence[float]  # x0, y0, x1, y1
    colour: Literal["red", "blue"]


def paper_around(image: np.ndarray) -> np.ndarray:
    """The colour of the paper all over an RGB image, on a small copy: paper can be pink, and light is uneven."""
    height, width = image.shape[:2]
    shrink = min(1.0, 125 / max(height, width))
    small = cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                       interpolation=cv2.INTER_AREA)
    return cv2.dilate(small, np.ones((max(3, round(PAPER * max(small.shape))),) * 2, np.uint8))


def coloured_ink(page: np.ndarray, paper: np.ndarray, colour: Colour,
                 at: tuple[slice, slice] = np.s_[:, :]) -> np.ndarray:
    """An RGB page, its paper_around() and a part of it -> 1 where the ink of that part has this colour, 0 elsewhere."""
    image = page[at]
    (y0, y1), (x0, x1) = ((round((side.start or 0) * small / full), int(np.ceil((side.stop or full) * small / full)))
                          for side, small, full in zip(at, paper.shape, page.shape))
    paper = paper[min(y0, paper.shape[0] - 1):y1, min(x0, paper.shape[1] - 1):x1]
    paper = cv2.resize(paper, image.shape[1::-1], interpolation=cv2.INTER_LINEAR)
    white = cv2.cvtColor(cv2.divide(image, paper, scale=255), cv2.COLOR_RGB2HSV)
    found = np.zeros(image.shape[:2], bool)
    for low, high in colour.hues:
        found |= cv2.inRange(white, (low, colour.min_saturation, colour.min_value), (high, 255, 255)) > 0
    # grey has no colour, even on coloured paper
    others = [image[..., channel] for channel in range(3) if channel != colour.channel]
    return (found & (image[..., colour.channel] >= cv2.max(*others))).astype(np.uint8)


def _without_rulings(ink: np.ndarray, length: int, upright: int | None = None) -> np.ndarray:
    """The mask (0 or more) without the lines of a form: thin, at least this long, level or upright. In a photo they
    slant by some degrees. `upright`: another length for the upright ones."""
    ink = (ink > 0).astype(np.uint8)
    near = cv2.dilate(ink, np.ones((3, 3), np.uint8))
    # a seal of solid ink, and the writing that cuts it into strips, is not thin
    thin = max(4, length // 10)
    solid = cv2.morphologyEx(near, cv2.MORPH_CLOSE, np.ones((thin, thin), np.uint8))
    near = cv2.subtract(near, cv2.morphologyEx(solid, cv2.MORPH_OPEN, np.ones((2 * thin, 2 * thin), np.uint8)))
    upright = upright or length
    for size, extent, least in (((1, length // 2), cv2.CC_STAT_WIDTH, length),
                                ((upright // 2, 1), cv2.CC_STAT_HEIGHT, upright)):
        # a slanting line is a chain of short level pieces
        pieces = cv2.morphologyEx(near, cv2.MORPH_OPEN, np.ones(size, np.uint8))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(pieces)
        long = stats[:, extent] >= least
        long[0] = False  # the background
        lines = long[labels.astype(np.intp)].astype(np.uint8)
        ink = cv2.subtract(ink, cv2.dilate(lines, np.ones((3, 3), np.uint8)))
    return ink


def _surface(contour: np.ndarray, shape: tuple[int, ...]) -> bool:
    """Whether a coloured patch is what the page lies on in a photo: it runs along the edges of the image, and its convex
    outline takes in the page."""
    points = contour.reshape(-1, 2)
    edges = np.count_nonzero(points.min(0) <= 1) + np.count_nonzero(points.max(0) >= (shape[1] - 2, shape[0] - 2))
    solid = cv2.contourArea(contour) >= MIN_SOLID * cv2.contourArea(cv2.convexHull(contour))
    return bool(edges > 2 or edges == 2 and not solid)


def _closed(contour: np.ndarray, ink: np.ndarray) -> bool:
    """Whether a patch is a figure with an outline of its own, as a stamp is, and not a few strokes of a pen: it fills
    its convex outline, and there is ink nearly all along that."""
    hull = cv2.convexHull(contour)
    if cv2.contourArea(contour) < FULL * cv2.contourArea(hull):
        return False
    around = np.zeros(ink.shape, np.uint8)
    cv2.polylines(around, [hull], True, 1)
    near = cv2.dilate(ink, np.ones((7, 7), np.uint8))
    return bool(np.count_nonzero(near[around > 0]) >= OUTLINE * np.count_nonzero(around))


def outlines(image: np.ndarray, paper: np.ndarray, colour: Colour = RED, closed: bool | None = None,
             rulings: bool = False, gap: float = GAP) -> list[np.ndarray]:
    """The patches of ink of one colour on an RGB page, as convex outlines (n, 2) in its pixels. `closed`: only those
    with an outline of their own; omitted, as the colour asks for. `rulings`: long straight lines are left in, among them
    the frame of a large square stamp. `gap`: ink closer than this is one patch."""
    closed = colour.closed if closed is None else closed
    height, width = image.shape[:2]
    shrink = min(1.0, WORKING_SIDE / max(height, width))
    small = image if shrink == 1 else cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                                                 interpolation=cv2.INTER_AREA)
    ink = coloured_ink(small, paper, colour)
    if not ink.any():
        return []
    # the lines of a form printed in this colour would join every stamp on it into one patch
    if not rulings:
        ink = _without_rulings(ink, max(8, round(RULING * max(ink.shape))))
    side = min(ink.shape)
    reach = max(1, round(gap * side))
    # the ring and the characters of one stamp are apart
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2))
    # in a photo the table under the page can be red: it goes first, for the stamps within a frame are not looked at
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if _surface(contour, joined.shape):
            x, y = contour[0, 0]
            cv2.floodFill(joined, None, (int(x), int(y)), (0,), flags=8)
    found = []
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if min(cv2.minAreaRect(contour)[1]) >= MIN_SIDE * side and (not closed or _closed(contour, ink)):
            found.append(cv2.convexHull(contour).reshape(-1, 2) / shrink)
    return found


def _around(outline: np.ndarray, image: np.ndarray, margin: int) -> tuple[tuple[int, int, int, int], np.ndarray]:
    """(the box of an outline with a margin, within the image; the outline filled, cut to that box)"""
    x0, y0 = (max(0, int(v) - margin) for v in outline.min(0))
    x1, y1 = (min(limit, int(v) + margin + 1) for v, limit in zip(outline.max(0), image.shape[1::-1]))
    area = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(area, np.round(outline - (x0, y0)).astype(np.int32), 1)
    return (x0, y0, x1, y1), area


def _on_paper(part: np.ndarray, area: np.ndarray, ink: float, margin: int) -> bool:
    """A stamp is on paper; a flower, a hand or a face in a photograph has something darker around it. `part`: the
    channel of the stamp's colour."""
    around = part[(cv2.dilate(area, np.ones((2 * (margin // 2) + 1,) * 2, np.uint8)) > 0) & (area == 0)]
    return bool(np.count_nonzero(around > 0.9 * ink) >= MIN_PAPER * around.size)


def on_page(image: np.ndarray) -> list[Found]:
    """Every red or blue stamp on an RGB page, over writing or on empty paper, from the top down; boxes in its pixels.

    A stamp has a border, or is solid red ink: its ink follows its outline nearly all the way round, and there is more of
    it within. Printing and handwriting in these colours touch their outline here and there only. A stamp without a
    border is therefore not found, and a printed frame with text in it, both in one of these colours, is.
    """
    paper = paper_around(image)
    # bluish black writing within a circle drawn by a pen would pass for the text of a blue stamp
    found = [Found(box, colour.name) for colour in (RED, replace(BLUE, min_value=RED.min_value))
             for box in _of_colour(image, paper, colour)]
    return sorted(found, key=lambda stamp: (stamp.box[1], stamp.box[0]))


def _of_colour(image: np.ndarray, paper: np.ndarray, colour: Colour) -> list[tuple[int, int, int, int]]:
    side = min(image.shape[:2])
    margin = max(2, round(GAP * side))

    def ink_in(box: tuple[int, int, int, int]) -> np.ndarray:
        x0, y0, x1, y1 = box
        # a line that runs on past the stamp belongs to the form, and is no part of a border
        return _without_rulings(coloured_ink(image, paper, colour, np.s_[y0:y1, x0:x1]), round(0.95 * (x1 - x0)),
                                round(0.95 * (y1 - y0)))

    def is_stamp(outline: np.ndarray, least: float) -> bool:
        short, long = sorted(cv2.minAreaRect(outline.astype(np.float32))[1])
        if short < SMALLEST * side or long > MAX_ELONGATION * short or long > MAX_SIDE * side:
            return False
        box, area = _around(outline, image, margin)
        stamped = ink_in(box) & area
        if not stamped.any() or (colour.closed and stamped.sum() > RING * area.sum()):
            return False
        part = image[box[1]:box[3], box[0]:box[2], colour.channel]
        border, inside = _framed(stamped, area, short)
        return (border >= least and inside >= MIN_INSIDE
                and _on_paper(part, area, float(np.median(part[stamped > 0])), margin))

    found: list[tuple[int, int, int, int]] = []
    for rulings in (True, False):
        # two stamps that touch, or a stamp and the edges of dark writing, make one patch. It falls apart into stamps with
        # nothing much left over, which a name written in this colour does not
        pieces = [outline for outline in outlines(image, paper, colour, False, rulings, GAP / 4)
                  if is_stamp(outline, WHOLE)]
        for patch in outlines(image, paper, colour, False, rulings):
            box, area = _around(patch, image, margin)
            inside = [piece for piece in pieces if cv2.pointPolygonTest(
                patch.astype(np.float32), [float(at) for at in piece.mean(0)], False) >= 0]
            taken = [patch] if is_stamp(patch, MIN_BORDER) else []
            if len(inside) > len(taken):
                ink = ink_in(box) & area
                if np.count_nonzero(ink[_filled(ink.shape, [piece - box[:2] for piece in inside])]) >= MIN_TAKEN * ink.sum():
                    taken = inside
            for outline in taken:
                low, high = np.floor(outline.min(0)).astype(int), np.ceil(outline.max(0)).astype(int)
                found.append((max(0, int(low[0])), max(0, int(low[1])),
                              min(image.shape[1], int(high[0])), min(image.shape[0], int(high[1]))))
    # most stamps are found more than once, and a frame holds what is in it
    kept: list[tuple[int, int, int, int]] = []
    for box in sorted(found, key=lambda box: (box[0] - box[2]) * (box[3] - box[1])):
        if all(shared(box, other) < MOST * (box[2] - box[0]) * (box[3] - box[1]) for other in kept):
            kept.append(box)
    return kept


def shared(box: Sequence[float], other: Sequence[float]) -> float:
    """The area two boxes have in common."""
    return (max(0.0, min(box[2], other[2]) - max(box[0], other[0]))
            * max(0.0, min(box[3], other[3]) - max(box[1], other[1])))


def _framed(ink: np.ndarray, area: np.ndarray, short: float) -> tuple[float, float]:
    """(share of the outline with ink along it, share of what is within the border that is ink)"""
    reach = 2 * max(1, round(BORDER * short)) + 1
    contour = cv2.findContours(area, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0][0].reshape(-1, 2).astype(np.intp)
    near = cv2.dilate(ink, np.ones((reach, reach), np.uint8))
    deep = 2 * max(1, round(WITHIN * short)) + 1
    within = cv2.erode(area, np.ones((deep, deep), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=(0,))
    return (float(near[contour[:, 1], contour[:, 0]].mean()),
            float(np.count_nonzero(ink & within)) / max(1, int(np.count_nonzero(within))))


def over_writing(image: np.ndarray, paper: np.ndarray, colour: Colour = RED) -> list[Stamp]:
    """The stamps of one colour on an RGB page that lie over dark writing."""
    margin = max(2, round(GAP * min(image.shape[:2])))
    stamps = []
    for outline in outlines(image, paper, colour):
        (x0, y0, x1, y1), area = _around(outline, image, margin)
        part = image[y0:y1, x0:x1, colour.channel]
        stamped = (coloured_ink(image, paper, colour, np.s_[y0:y1, x0:x1]) & area) > 0
        if not stamped.any() or (colour.closed and stamped.sum() > RING * area.sum()):
            continue
        if colour.closed:
            inside = cv2.erode(area, np.ones((9, 9), np.uint8)) > 0
            if not inside.any() or (stamped & inside).sum() < INNER * inside.sum():
                continue
        ink = float(np.median(part[stamped]))
        dark = (part < DARK * ink) & (area > 0)
        if colour.closed:  # its own ink is light in this channel, so the writing is what is dark in the other two as well
            crop = image[y0:y1, x0:x1]
            gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
            spread = crop.max(2).astype(np.int16) - crop.min(2).astype(np.int16)
            showing = (area > 0) & (part > 0.9 * ink)
            paper_gray = float(np.median(gray[showing])) if showing.any() else 255.0
            dark |= (area > 0) & (gray < UNDER * paper_gray) & (spread < NEUTRAL)
        dark = cv2.bitwise_and(_without_rulings(dark.astype(np.uint8), max(8, max(dark.shape) // 2)), area)
        # the edges of dark brown writing pass for red ink; the ink of a stamp is also found away from the writing
        apart = stamped & (cv2.dilate(dark, np.ones((9, 9), np.uint8)) == 0)
        if (_on_paper(part, area, ink, margin) and dark.sum() >= MIN_DARK * area.sum()
                and apart.sum() >= MIN_APART * area.sum()):
            stamps.append(Stamp((x0, y0, x1, y1), area > 0, dark > 0, ink, colour))
    return stamps


def lift(image: np.ndarray, stamps: list[Stamp]) -> np.ndarray:
    """A copy of the page without the ink of these stamps; the writing under them turns grey to black."""
    page = image.copy()
    margin = max(2, round(GAP * min(image.shape[:2]) / 2))
    for stamp in stamps:
        if stamp.colour.closed:  # the writing under it has taken its colour, and would go with it
            continue
        part = page[stamp.at]
        tone = part[..., stamp.colour.channel].astype(np.float32)
        plain = part[(tone >= stamp.ink) & ~stamp.area]
        paper = np.median(plain, axis=0) if len(plain) else np.array([255.0, 255.0, 255.0])
        black = float(np.percentile(tone[stamp.dark], 20))
        light = np.clip((tone - black) / max(1.0, WHITE * stamp.ink - black), 0, 1)[..., None]
        around = cv2.dilate(stamp.area.astype(np.uint8), np.ones((2 * margin + 1,) * 2, np.uint8)) > 0
        part[around] = (light * paper)[around].astype(np.uint8)
    return page


def _filled(shape: tuple[int, ...], polygons: Iterable[np.ndarray]) -> np.ndarray:
    mask = np.zeros(shape[:2], np.uint8)
    for polygon in polygons:
        cv2.fillConvexPoly(mask, np.round(polygon).astype(np.int32), 1)
    return mask > 0


class _Line:
    """A line on the page: how much of a mask it holds."""

    def __init__(self, polygon: np.ndarray, shape: tuple[int, ...]):
        self.polygon = polygon
        x, y, width, height = cv2.boundingRect(np.round(polygon).astype(np.int32))
        x0, y0 = min(max(0, x), shape[1] - 1), min(max(0, y), shape[0] - 1)
        self.at = np.s_[y0:max(y0 + 1, y + height), x0:max(x0 + 1, x + width)]
        self.mask = _filled((min(shape[0], self.at[0].stop) - y0, min(shape[1], self.at[1].stop) - x0),
                            [polygon - (x0, y0)])
        self.square = min(np.linalg.norm(polygon[0] - polygon[1]), np.linalg.norm(polygon[1] - polygon[2])) ** 2

    def holds(self, mask: np.ndarray) -> int:
        return int(np.count_nonzero(mask[self.at] & self.mask))

    def within(self, mask: np.ndarray, share: float = MOST) -> bool:
        return self.holds(mask) > share * int(np.count_nonzero(self.mask))

    def writing(self, page: np.ndarray, elsewhere: np.ndarray) -> tuple[int, int]:
        """Pixels of ink in the line, and how many of them `elsewhere` holds too."""
        red = page[..., 0][self.at].astype(np.int16)
        ink = (red < np.median(red[self.mask]) - 40) & self.mask
        # the box of a line in a narrow table cell takes in the lines of the cell, which no new line has
        ink = _without_rulings(ink.astype(np.uint8), max(8, round(0.9 * self.square ** 0.5))) > 0
        return int(np.count_nonzero(ink)), int(np.count_nonzero(ink & elsewhere[self.at]))


def _over_a_line(image: np.ndarray, paper: np.ndarray, stamp: Stamp, lines: list[_Line]) -> bool:
    """Coloured things in a picture on the page, or around the page on a photo, touch no line. In a line printed in red the
    dark edges of its characters pass for writing."""
    area, dark = np.zeros(image.shape[:2], bool), np.zeros(image.shape[:2], bool)
    area[stamp.at], dark[stamp.at] = stamp.area, stamp.dark
    touched = [line for line in lines if line.holds(area)]
    if not touched or sum(line.within(area, 0.9) for line in touched) > MOST_LINES:
        return False
    beside = []
    for line in touched:
        rest = line.mask & ~area[line.at]
        if line.holds(dark) > MIN_TOUCH * line.square and np.count_nonzero(rest) > 0.2 * np.count_nonzero(line.mask):
            coloured = (coloured_ink(image, paper, stamp.colour, line.at) > 0) & rest
            black = (image[..., stamp.colour.channel][line.at] < DARK * stamp.ink) & rest
            beside.append(np.count_nonzero(coloured) > max(COLOURED_LINE * np.count_nonzero(rest), np.count_nonzero(black)))
    return not beside or not all(beside)


def _too_high(line: _Line, before: list[_Line], stamps: list[Stamp]) -> bool:
    """Whether a line found again is no line: in uneven light the detector can take the patch where a stamp was for
    one, with several rows of writing in it."""
    highest = max(other.square for other in before) ** 0.5
    widest = max(min(stamp.area.shape) for stamp in stamps)
    return bool(line.square ** 0.5 > max(TALLER * highest, widest))


ROI_MAX_SHARE = 0.55  # if the union of stamp ROIs covers more than this share of the page, detect the full page


def _roi_box(shape: tuple[int, ...], stamps: list[Stamp], before: list[_Line],
             area: np.ndarray) -> tuple[int, int, int, int] | None:
    """Padded union of all stamps and the lines they touch, or None if it covers most of the page."""
    height, width = shape[:2]
    xs0, ys0, xs1, ys1 = [], [], [], []
    for stamp in stamps:
        x0, y0, x1, y1 = stamp.box
        xs0.append(x0); ys0.append(y0); xs1.append(x1); ys1.append(y1)
    for line in before:
        if line.holds(area):
            xs0.append(line.at[1].start); ys0.append(line.at[0].start)
            xs1.append(line.at[1].stop); ys1.append(line.at[0].stop)
    pad = max(64, round(0.05 * min(height, width)))
    rx0, ry0 = max(0, min(xs0) - pad), max(0, min(ys0) - pad)
    rx1, ry1 = min(width, max(xs1) + pad), min(height, max(ys1) + pad)
    if (rx1 - rx0) * (ry1 - ry0) >= ROI_MAX_SHARE * height * width:
        return None
    return rx0, ry0, rx1, ry1


def separate(image: np.ndarray, polygons: list[np.ndarray], detect: Callable[[np.ndarray], list[np.ndarray]],
             roi: bool = False) -> tuple[np.ndarray, list[np.ndarray], list[Part | None]]:
    """The page and the lines found on it -> the page to cut the lines from, the lines, what a stamp is to each.

    Without a stamp over a line all of it comes back as it was, and `detect` is not called. With `roi=True`, `detect`
    is called only on the padded bounding box of the stamps (when smaller than ROI_MAX_SHARE of the page), and the
    returned polygons are translated back into full-page coordinates."""
    paper = paper_around(image)
    stamps = [stamp for colour in (RED, BLUE) for stamp in over_writing(image, paper, colour)]
    before = [_Line(polygon, image.shape) for polygon in polygons] if stamps else []
    stamps = [stamp for stamp in stamps if _over_a_line(image, paper, stamp, before)]
    if not stamps:
        return image, polygons, [None] * len(polygons)
    lifted = lift(image, stamps)
    area, dark = np.zeros(image.shape[:2], bool), np.zeros(image.shape[:2], bool)
    for stamp in stamps:
        area[stamp.at] |= stamp.area
        dark[stamp.at] |= stamp.dark
    box = _roi_box(image.shape, stamps, before, area) if roi else None
    if box is not None:
        rx0, ry0, rx1, ry1 = box
        after = [polygon + np.array([rx0, ry0], np.float32) for polygon in detect(lifted[ry0:ry1, rx0:rx1])]
    else:
        after = detect(lifted)

    def under(line: _Line) -> bool:
        return line.holds(dark) > MIN_TOUCH * line.square

    untouched = _filled(image.shape, (line.polygon for line in before if not under(line)))
    again = [line.polygon for line in (_Line(polygon, image.shape) for polygon in after)
             if under(line) and not line.within(untouched) and not _too_high(line, before, stamps)]
    renewed = _filled(image.shape, again)
    lines: list[tuple[np.ndarray, Part | None]] = []
    for line in before:
        part: Part | None = None
        if line.holds(area) or line.holds(renewed):
            ink, found = line.writing(lifted, renewed)
            if found > MOST * ink and ink > MIN_WRITING * line.square:
                continue  # one of the new lines has it
            if under(line) and ink - found > MIN_WRITING * line.square:
                part = "over"
            elif line.within(area):
                part = "text"
        lines.append((line.polygon, part))
    lines.extend((polygon, "over") for polygon in again)
    return lifted, [polygon for polygon, _ in lines], [part for _, part in lines]
