"""Which way up the page is: 0, 90, 180 or 270 degrees (PP-LCNet classifier, CPU).

Without this a page scanned sideways or upside down reads as noise, for the line readers and for the full
model alike.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from pipeline.detector import MEAN, STD, cpu_session, infer
from pipeline.versions import version_of

PAGE_ANGLES = (0, 90, 180, 270)  # counterclockwise turns that bring the page upright
# fewer text boxes than this is not a page: on a lone line or column the classifier is often sure and wrong
PAGE_LINES = 3
# text boxes nearer to one another than this many text heights belong to the same block
BLOCK_GAP = 3.0
# a block of text that covers less of the page than this is a slip on a sheet, not a page of print
SLIP_SHARE = 0.25


def largest_block(lines: list[np.ndarray]) -> list[np.ndarray]:
    """The most text boxes that lie together. A box's shorter side is its text height, so this holds on a sideways
    page too."""
    corners = np.array([[*line.min(0), *line.max(0)] for line in lines])
    low, high = corners[:, :2], corners[:, 2:]
    reach = BLOCK_GAP * float(np.median((high - low).min(1)))
    near = ((low[:, None] - reach <= high[None]) & (low[None] - reach <= high[:, None])).all(2)
    blocks, left = [], set(range(len(lines)))
    while left:
        block = [left.pop()]
        for index in block:  # grows while it is walked
            found = [other for other in left if near[index, other]]
            left.difference_update(found)
            block.extend(found)
        blocks.append(sorted(block))
    return [lines[index] for index in max(blocks, key=len)]


class Orientation:
    def __init__(self, folder: Path, threads: int, detector: Callable[[np.ndarray], list], confidence: float = 0.8):
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)
        self.detector, self.confidence = detector, confidence

    def scores(self, image: np.ndarray) -> np.ndarray:
        """How likely each of PAGE_ANGLES is. The classifier sees a square from the middle of the image."""
        height, width = image.shape[:2]
        scale = 256 / min(height, width)
        small = cv2.resize(image, (max(224, round(width * scale)), max(224, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
        top, left = (small.shape[0] - 224) // 2, (small.shape[1] - 224) // 2
        pixels = (small[top:top + 224, left:left + 224].astype(np.float32) / 255 - MEAN) / STD
        return infer(self.session, {self.session.get_inputs()[0].name: pixels.transpose(2, 0, 1)[None]})[0][0]

    def scores_of(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray:
        """`scores` of the part of the page that holds these text boxes."""
        points = np.concatenate(lines)
        left, top = np.maximum(points.min(0), 0).astype(int)
        right, bottom = np.ceil(points.max(0)).astype(int)
        return self.scores(image[top:bottom + 1, left:right + 1])

    def scores_of_slip(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray | None:
        """`scores_of` the largest block of text where it is a slip on a larger sheet and the classifier is sure of it;
        None otherwise. A page number or a seal far from the slip is not part of the block."""
        if len(lines) < PAGE_LINES:
            return None
        block = largest_block(lines)
        width, height = np.ptp(np.concatenate(block), axis=0)
        if len(block) < PAGE_LINES or width * height >= SLIP_SHARE * image.shape[0] * image.shape[1]:
            return None
        scores = self.scores_of(image, block)
        return scores if scores.max() >= self.confidence else None

    def page_turn(self, image: np.ndarray) -> int:
        """Degrees to turn an RGB page counterclockwise so that it stands upright; 0 when unsure.

        The classifier sees the middle of what it is given. On a large sheet with a small slip on it that is mostly
        empty paper, and it can be unsure or, worse, sure and wrong: what it says about the slip itself counts first.
        Otherwise it is asked about the whole page, and when it cannot tell, about the part of the page that has
        text."""
        lines = self.detector(image)
        scores = self.scores_of_slip(image, lines)
        if scores is None:
            scores = self.scores(image)
            if scores.max() < self.confidence:
                if len(lines) < PAGE_LINES:
                    return 0
                scores = self.scores_of(image, lines)
        best = int(scores.argmax())
        turn = PAGE_ANGLES[best] if scores[best] >= self.confidence else 0
        if turn and len(self.detector(np.ascontiguousarray(np.rot90(image, turn // 90)))) < PAGE_LINES:
            return 0
        return turn
