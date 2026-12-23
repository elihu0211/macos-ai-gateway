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

    def page_turn(self, image: np.ndarray) -> int:
        """Degrees to turn an RGB page counterclockwise so that it stands upright; 0 when unsure.

        On a large sheet with a small slip on it the middle is mostly empty paper, and the classifier cannot tell. It
        is then asked once more, about the part of the page that has text."""
        scores = self.scores(image)
        if scores.max() < self.confidence:
            lines = self.detector(image)
            if len(lines) < PAGE_LINES:
                return 0
            points = np.concatenate(lines)
            left, top = np.maximum(points.min(0), 0).astype(int)
            right, bottom = np.ceil(points.max(0)).astype(int)
            scores = self.scores(image[top:bottom + 1, left:right + 1])
        best = int(scores.argmax())
        turn = PAGE_ANGLES[best] if scores[best] >= self.confidence else 0
        if turn and len(self.detector(np.ascontiguousarray(np.rot90(image, turn // 90)))) < PAGE_LINES:
            return 0
        return turn
