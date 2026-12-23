"""A second look at the lines under a stamp that PP-OCRv6 is unsure of: the same crop, a little narrower and a little
softer.

A character written wide apart is read as two (明 as 日明), and so on: which way it falls hangs on small things, among
them the width of the line. So a doubtful line is read three more times, and the reading that comes up most often is
taken. One that comes up once never replaces the first. How often that helps: docs/en/ocr-evaluation.md.

Not for other lines: a narrower line can also lose a character, and only a line under a stamp is always for a person to
check.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

import cv2
import numpy as np

from recognizers.base import LineRead

DOUBTFUL = 0.7  # the confidence below which a line is read again
WIDTHS = (0.9, 0.8)
SOFT = 1 / 70  # sigma of the blur, of the height of the line


def _variants(crop: np.ndarray) -> list[np.ndarray]:
    height, width = crop.shape[:2]
    narrower = [cv2.resize(crop, (max(1, round(width * share)), height), interpolation=cv2.INTER_AREA)
                for share in WIDTHS]
    return [*narrower, cv2.GaussianBlur(crop, (0, 0), height * SOFT)]


def settle(first: LineRead, others: Sequence[LineRead]) -> LineRead:
    """The reading most of them agree on, the surer ones between two that come up equally often. It is as doubtful as the
    first one was, so that the line is still marked for a person."""
    votes: dict[str, list[LineRead]] = {}
    for reading in (first, *others):
        if reading.text.strip():
            votes.setdefault(reading.text.replace(" ", ""), []).append(reading)
    most = max(votes.values(), key=lambda same: (len(same), sum(reading.confidence for reading in same)), default=[])
    if len(most) < 2 or first in most:
        return first
    best = max(most, key=lambda reading: reading.confidence)
    weakest = best.confidences.index(best.confidence)
    return replace(best, confidences=tuple(min(first.confidence, value) if at == weakest else value
                                           for at, value in enumerate(best.confidences)))


def reread(crops: Sequence[np.ndarray], readings: Sequence[LineRead], among: Sequence[int],
           read: Callable[[list[np.ndarray]], list[LineRead]]) -> list[LineRead]:
    """Horizontal line images and what was read in them -> the same readings, the doubtful ones `among` them settled by
    a vote."""
    out = list(readings)
    doubtful = [at for at in among if len(readings[at].text) > 1 and readings[at].confidence < DOUBTFUL]
    if not doubtful:
        return out
    again = read([variant for at in doubtful for variant in _variants(crops[at])])
    each = len(again) // len(doubtful)
    for number, at in enumerate(doubtful):
        out[at] = settle(readings[at], again[number * each:(number + 1) * each])
    return out
