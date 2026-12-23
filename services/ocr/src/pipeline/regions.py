"""The parts of a page that are read apart from one another: the sheet that everything lies on, the sheets on top of
it, and the sticky notes. On a page without any of the last two all of this does nothing."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from pipeline import notes, sheets

NEAR = 0.35  # of the height of a line: closer than this to what covers its sheet, the line is cut off there


def _inside(polygon: np.ndarray, point: np.ndarray) -> bool:
    return cv2.pointPolygonTest(polygon.astype(np.float32), (float(point[0]), float(point[1])), False) >= 0


@dataclass(frozen=True)
class Regions:
    upper: list[np.ndarray] = field(default_factory=list)  # the sheets on top, numbered from 2; 1 is the lowest
    notes: list[np.ndarray] = field(default_factory=list)  # numbered from 1

    @classmethod
    def of(cls, image: np.ndarray) -> Regions:
        """On a straightened RGB page. A note is looked for first: its sides would pass for the edges of a sheet."""
        found = notes.find(image)
        return cls([sheets.corners(box) for box in sheets.find(sheets.without(image, found))], found)

    def __bool__(self) -> bool:
        return bool(self.upper or self.notes)

    def lowest(self, image: np.ndarray) -> np.ndarray:
        """The page without anything that lies on it."""
        return sheets.without(image, [*self.upper, *self.notes])

    def detect(self, image: np.ndarray, detector: Callable[[np.ndarray], list[np.ndarray]]) -> list[np.ndarray]:
        """The lines of every part, looked for in that part alone, so that no line runs on from one into another."""
        if not self:
            return detector(image)
        found = detector(self.lowest(image))
        plain = sheets.without(image, self.notes)
        for page, parts in ((plain, self.upper), (image, self.notes)):
            for part in parts:
                height, width = image.shape[:2]
                x0, y0 = np.maximum(np.floor(part.min(0)).astype(int), 0)
                x1, y1 = np.minimum(np.ceil(part.max(0)).astype(int), (width, height))
                piece = page[y0:y1, x0:x1].copy()
                around = np.ones(piece.shape[:2], np.uint8)
                cv2.fillConvexPoly(around, np.round(part - (x0, y0)).astype(np.int32), 0)
                piece[around > 0] = np.median(piece[around == 0], axis=0).astype(np.uint8)  # what is beside a slanting note
                found += [polygon + np.array([x0, y0], np.float32) for polygon in detector(np.ascontiguousarray(piece))
                          if _inside(part, polygon.mean(0) + (x0, y0))]
        return found

    def place(self, polygon: np.ndarray) -> tuple[int, int | None]:
        """(the sheet a line is on, the note it is on or None)"""
        middle = polygon.mean(0)
        sheet = next((at for at, part in enumerate(self.upper, 2) if _inside(part, middle)), 1)
        return sheet, next((at for at, part in enumerate(self.notes, 1) if _inside(part, middle)), None)

    def cut_off(self, polygon: np.ndarray) -> bool:
        """Whether a line of the lowest sheet ends where something lies on it: the rest of it may be underneath."""
        sheet, note = self.place(polygon)
        if note is not None or sheet > 1:
            return False
        sides = np.linalg.norm(polygon - np.roll(polygon, -1, axis=0), axis=1)
        near = NEAR * min(sides[0], sides[1])
        frame = np.concatenate([polygon, (polygon + np.roll(polygon, -1, axis=0)) / 2])  # corners and middles of sides
        return any(cv2.pointPolygonTest(part.astype(np.float32), (float(x), float(y)), True) >= -near
                   for part in (*self.upper, *self.notes) for x, y in frame)
