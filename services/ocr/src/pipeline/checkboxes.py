"""Pure OpenCV checkbox detection for structured forms (zero LLM).

Detects square form checkboxes, deduplicates inner/outer contours, and classifies each box as
checked / unchecked based on interior ink fill ratio. Ambiguous faint marks are flagged for review.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    area_a = max(1, (ax1 - ax0) * (ay1 - ay0))
    area_b = max(1, (bx1 - bx0) * (by1 - by0))
    return inter / float(area_a + area_b - inter)


def _contains_center(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    cx = (inner[0] + inner[2]) * 0.5
    cy = (inner[1] + inner[3]) * 0.5
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def _nms(boxes: list[tuple[int, int, int, int]], threshold: float = 0.5) -> list[tuple[int, int, int, int]]:
    """Keep the outer (larger) box when inner and outer contours of the same checkbox overlap."""
    ordered = sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for box in ordered:
        if all(_iou(box, other) <= threshold and not _contains_center(other, box) for other in kept):
            kept.append(box)
    return kept


def detect_checkboxes(
    image: np.ndarray,
    *,
    min_size: int = 12,
    max_size: int = 56,
    check_threshold: float = 0.12,
) -> list[dict[str, Any]]:
    """Detect square checkboxes in an RGB uint8 page and return them in reading order."""
    if min(image.shape[:2]) < min_size:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 15, 5
    )
    contours, _ = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates: list[tuple[int, int, int, int]] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (min_size <= w <= max_size and min_size <= h <= max_size):
            continue
        ratio = w / float(h)
        if not (0.78 <= ratio <= 1.28):
            continue
        peri = cv2.arcLength(contour, True)
        if peri <= 0:
            continue
        approx = cv2.approxPolyDP(contour, 0.04 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        area = cv2.contourArea(contour)
        if area / float(w * h) < 0.70:
            continue
        candidates.append((x, y, x + w, y + h))

    results: list[dict[str, Any]] = []
    for x0, y0, x1, y1 in _nms(candidates):
        inset = max(2, int(round(min(x1 - x0, y1 - y0) * 0.22)))
        ix0, iy0, ix1, iy1 = x0 + inset, y0 + inset, x1 - inset, y1 - inset
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        roi = gray[iy0:iy1, ix0:ix1]
        fill_ratio = float((roi < 180).mean())
        checked = fill_ratio >= check_threshold
        review = 0.08 <= fill_ratio < 0.16
        results.append(
            {
                "bbox": [int(x0), int(y0), int(x1), int(y1)],
                "checked": checked,
                "fill_ratio": round(fill_ratio, 3),
                "review": review,
            }
        )
    results.sort(key=lambda item: (item["bbox"][1] // 20, item["bbox"][0]))
    return results
