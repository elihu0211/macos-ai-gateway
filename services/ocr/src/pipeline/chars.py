"""Character boxes: where each character of a line lies on the page.

PP-OCRv6 gives the place of every character along its line (the CTC frames). Here that place becomes a
four-point polygon on the original image, by cutting the line's own polygon across its long axis. The boxes
follow the line's final text, whichever reader it came from: a character the arbiter or the decoder put in
place of one PP-OCRv6 read takes that character's place, and a character PP-OCRv6 missed shares the place of
its neighbours. Every line that has text has a box for every character of it.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from pipeline.arbiter import align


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


def fit_spans(final: str, reading: str, spans: Sequence[tuple[float, float]]) -> list[tuple[tuple[float, float], int | None]]:
    """Places on the line for each character of `final`, given the reading the spans were measured on.

    Returns (span, index in `reading`) per character; the index is None for a character the reading lacks.
    A character that replaces another takes its place. Characters the reading missed share, with the
    characters beside them, the stretch those occupy; a reading with nothing to share splits the line."""
    places: list[tuple[float, float] | None] = [None] * len(final)
    source: list[int | None] = [None] * len(final)
    for i, j in align(final, reading):
        if i is not None and j is not None:
            places[i], source[i] = spans[j], j
    i = 0
    while i < len(final):
        if places[i] is not None:
            i += 1
            continue
        end = i
        while end < len(final) and places[end] is None:
            end += 1
        before = places[i - 1] if i else None
        after = places[end] if end < len(final) else None
        if before is None and after is None:
            low, high, first = 0.0, 1.0, i
        else:
            low = (before or after)[0]  # type: ignore[index]
            high = (after or before)[1]  # type: ignore[index]
            first = i - 1 if before else i
        last = end + 1 if after else end
        step = (high - low) / (last - first)
        for n, k in enumerate(range(first, last)):
            places[k] = (low + n * step, low + (n + 1) * step)
        i = end
    return [(place, j) for place, j in zip(places, source)]  # type: ignore[misc]


def characters(text: str, confidences: Sequence[float], quads: np.ndarray,
               to_page: Callable[[np.ndarray], np.ndarray], size: tuple[int, int]) -> list[dict]:
    """The `chars` of a line: text, confidence and polygon in the coordinates of the original image.
    size: (width, height) of that image; a point never falls outside it."""
    points = np.clip(to_page(quads.reshape(-1, 2)), 0, np.array(size)).reshape(-1, 4, 2)
    return [{"text": character, "confidence": round(float(confidence), 3),
             "polygon": [[round(float(x)), round(float(y))] for x, y in quad]}
            for character, confidence, quad in zip(text, confidences, points)]


def attach(result: dict) -> dict:
    """Turn what first_pass() remembered into `chars`, once every reader has had its say on the text."""
    for line in result["lines"]:
        place = line.pop("_place", None)
        if place is None or not line["text"]:
            continue
        reading, confidences, spans, frame, vertical, size = place
        fitted = fit_spans(line["text"], reading, spans)
        quads = char_quads(frame, vertical, [span for span, _ in fitted])
        scores = [confidences[j] if j is not None else line["confidence"] for _, j in fitted]
        line["chars"] = characters(line["text"], scores, quads, lambda points: points, size)
    return result
