"""Pluggable enhancement stages for watermark suppression and low-res fax sharpening."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.registry import register

WATERMARK_LOW_GRAY = 145
WATERMARK_HIGH_GRAY = 228
WATERMARK_MAX_SAT = 30
WATERMARK_MIN_RATIO = 0.015
DARK_INK_GRAY = 100
DARK_INK_MIN_RATIO = 0.002
BLUR_LAP_THRESHOLD = 250.0
BLUR_MIN_SPREAD = 40.0


def suppress_watermark(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Lift broad light-gray low-saturation watermarks toward estimated paper white while preserving
    dark ink, anti-aliased stroke edges, and thin gray table rules."""
    if min(image.shape[:2]) < 64:
        return image
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)[:, :, 1]
    raw_mask = (gray >= WATERMARK_LOW_GRAY) & (gray <= WATERMARK_HIGH_GRAY) & (sat < WATERMARK_MAX_SAT)
    if not force:
        wm_ratio = float(raw_mask[::2, ::2].mean())
        ink_ratio = float((gray[::2, ::2] < DARK_INK_GRAY).mean())
        if wm_ratio < WATERMARK_MIN_RATIO or ink_ratio < DARK_INK_MIN_RATIO:
            return image
    # Preserve 1px anti-aliased halos around dark ink and thin 1-2px table rules/borders.
    kernel = np.ones((3, 3), np.uint8)
    near_ink = cv2.dilate((gray < DARK_INK_GRAY).astype(np.uint8), kernel) > 0
    broad_wm = cv2.morphologyEx(raw_mask.astype(np.uint8), cv2.MORPH_OPEN, kernel) > 0
    mask = broad_wm & ~near_ink
    if not mask.any():
        return image
    paper = int(np.clip(round(float(np.percentile(gray[::2, ::2], 95))), 235, 255))
    out = image.copy()
    out[mask] = paper
    return out


def sharpen_blur(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Apply gentle unsharp masking only on blurry low-res fax scans."""
    if min(image.shape[:2]) < 64:
        return image
    if not force:
        gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
        spread = float(np.percentile(gray, 99) - np.percentile(gray, 1))
        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        if spread <= BLUR_MIN_SPREAD or lap_var >= BLUR_LAP_THRESHOLD:
            return image
    blurred = cv2.GaussianBlur(image, (0, 0), 1.2)
    return cv2.addWeighted(image, 1.45, blurred, -0.45, 0)


class WatermarkSuppressStage:
    name = "watermark_suppress"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        cleaned = suppress_watermark(ctx.image)
        if cleaned is ctx.image:
            return ctx
        return ctx.updated(cleaned, stage=self.name)


class FaxSharpenStage:
    name = "fax_sharpen"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        sharpened = sharpen_blur(ctx.image)
        if sharpened is ctx.image:
            return ctx
        return ctx.updated(sharpened, stage=self.name)


register(WatermarkSuppressStage())
register(FaxSharpenStage())
