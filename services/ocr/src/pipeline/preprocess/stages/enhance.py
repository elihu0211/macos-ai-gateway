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


def _watermark_mask(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)[:, :, 1]
    return (gray >= WATERMARK_LOW_GRAY) & (gray <= WATERMARK_HIGH_GRAY) & (sat < WATERMARK_MAX_SAT)


def suppress_watermark(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Lift light-gray low-saturation diagonal watermarks toward white while preserving dark ink and stamps."""
    if min(image.shape[:2]) < 64:
        return image
    mask = _watermark_mask(image)
    if not force:
        gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
        wm_ratio = float(mask[::2, ::2].mean())
        ink_ratio = float((gray < DARK_INK_GRAY).mean())
        if wm_ratio < WATERMARK_MIN_RATIO or ink_ratio < DARK_INK_MIN_RATIO:
            return image
    out = image.copy()
    out[mask] = 250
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
