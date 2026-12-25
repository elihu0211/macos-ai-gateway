"""Smart fast/slow OCR routing (`auto-ocr`) between PP-OCR and MLX PaddleOCR-VL."""
from __future__ import annotations

import statistics
from typing import Any

import cv2
import numpy as np

from pipeline.preprocess.stages.enhance import (
    BLUR_LAP_THRESHOLD,
    BLUR_MIN_SPREAD,
    DARK_INK_GRAY,
    DARK_INK_MIN_RATIO,
    WATERMARK_HIGH_GRAY,
    WATERMARK_LOW_GRAY,
    WATERMARK_MAX_SAT,
    WATERMARK_MIN_RATIO,
)

_LOW_QUALITY_DEFECTS = frozenset({"blurry", "faint", "noisy"})


def watermark_ratio(image: np.ndarray) -> float:
    """Estimate fraction of pixels belonging to a light-gray low-saturation watermark."""
    if min(image.shape[:2]) < 64:
        return 0.0
    sample = image[::2, ::2]
    gray = cv2.cvtColor(sample, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(sample, cv2.COLOR_RGB2HSV)[:, :, 1]
    mask = (gray >= WATERMARK_LOW_GRAY) & (gray <= WATERMARK_HIGH_GRAY) & (sat < WATERMARK_MAX_SAT)
    return float(mask.mean())


def is_blurry_fax(image: np.ndarray) -> bool:
    """Return True if an image looks like a downsampled or blurred fax scan."""
    if min(image.shape[:2]) < 64:
        return False
    gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
    spread = float(np.percentile(gray, 99) - np.percentile(gray, 1))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return spread > BLUR_MIN_SPREAD and lap_var < BLUR_LAP_THRESHOLD


def should_escalate_to_vlm(
    image: np.ndarray,
    *,
    quality_report: dict[str, Any] | None = None,
    lines: list[dict[str, Any]] | None = None,
    min_confidence: float = 0.88,
    min_line_confidence: float = 0.50,
) -> tuple[bool, str]:
    """Decide whether a page should escalate from fast PP-OCR to MLX PaddleOCR-VL."""
    if quality_report is not None:
        defects = set(quality_report.get("defects", ()))
        score = float(quality_report.get("score", 1.0))
        if (defects & _LOW_QUALITY_DEFECTS) or score < 0.75:
            return True, "low_quality"
    if is_blurry_fax(image):
        return True, "blurry_fax"
    if min(image.shape[:2]) >= 64:
        gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
        ink_ratio = float((gray < DARK_INK_GRAY).mean())
        if ink_ratio >= DARK_INK_MIN_RATIO and watermark_ratio(image) >= WATERMARK_MIN_RATIO:
            return True, "watermark"
    if lines:
        vertical = 0
        confidences: list[float] = []
        for line in lines:
            bbox = line.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                w = max(0.0, float(bbox[2]) - float(bbox[0]))
                h = max(0.0, float(bbox[3]) - float(bbox[1]))
                if w > 0.0 and h > 1.5 * w:
                    vertical += 1
            conf = line.get("confidence")
            if isinstance(conf, (int, float)):
                confidences.append(float(conf))
        if vertical > len(lines) / 2:
            return True, "vertical_layout"
        if confidences and min(confidences) < min_line_confidence:
            return True, "low_line_confidence"
        if confidences and statistics.median(confidences) < min_confidence:
            return True, "low_confidence"
    return False, "fast_ok"
