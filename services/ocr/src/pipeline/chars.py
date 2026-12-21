"""Character boxes: where each character of a line lies on the page.

PP-OCRv6 gives the place of every character along its line (the CTC frames). Here that place becomes a
four-point polygon on the original image, by cutting the line's own polygon across its long axis. The
reading must be the one PP-OCRv6 made: a line the arbiter or the decoder changed has no boxes.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from pipeline.arbiter import normal


def char_quads(polygon: np.ndarray, vertical: bool, spans: Sequence[tuple[float, float]]) -> np.ndarray:
    """A line's polygon (top left, top right, bottom right, bottom left) -> (n, 4, 2) quads, one per span.

    A horizontal line is cut from left to right; a column from top to bottom, which is the direction its
    characters were read in. Each quad has the same corner order as the polygon."""
    first, second, third, fourth = (np.asarray(point, np.float64) for point in polygon)
    if vertical:
        start, end = (first, fourth), (second, third)  # the left and the right edge, running down
    else:
        start, end = (first, second), (fourth, third)  # the top and the bottom edge, running right
    quads = np.empty((len(spans), 4, 2))
    for i, (low, high) in enumerate(spans):
        p0, p1 = (a + low * (b - a) for a, b in (start, end))  # the cut at the start of the span, on both edges
        q0, q1 = (a + high * (b - a) for a, b in (start, end))  # and at its end
        quads[i] = [p0, p1, q1, q0] if vertical else [p0, q0, q1, p1]
    return quads


def consistent(final: str, reading: str) -> bool:
    """Is `final` what the reader wrote, up to full and half width forms?"""
    return len(final) == len(reading) and all(normal(a) == normal(b) for a, b in zip(final, reading))


def characters(text: str, confidences: Sequence[float], quads: np.ndarray,
               to_page: Callable[[np.ndarray], np.ndarray], size: tuple[int, int]) -> list[dict]:
    """The `chars` of a line: text, confidence and polygon in the coordinates of the original image.
    size: (width, height) of that image; a point never falls outside it."""
    points = np.clip(to_page(quads.reshape(-1, 2)), 0, np.array(size)).reshape(-1, 4, 2)
    return [{"text": character, "confidence": round(float(confidence), 3),
             "polygon": [[round(float(x)), round(float(y))] for x, y in quad]}
            for character, confidence, quad in zip(text, confidences, points)]
