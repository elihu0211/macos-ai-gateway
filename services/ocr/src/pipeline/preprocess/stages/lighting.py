"""Illumination flattening, full-range level stretch, and adaptive LAB CLAHE stages."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.native import apply_illumination_into, apply_illumination_native
from pipeline.preprocess.registry import register
from pipeline.preprocess.stages.geometry import _scale
from pipeline.quality import ENDS, noise, stands_out

FEW = 0.35
STEP = 2


def full_range(image: np.ndarray) -> np.ndarray:
    """Spread a low-range faded/dark RGB page across [0, 255]; return clean/blank pages untouched."""
    if min(image.shape[:2]) < 2 * STEP:
        return image
    gray = cv2.cvtColor(
        cv2.resize(image, None, fx=1 / STEP, fy=1 / STEP, interpolation=cv2.INTER_NEAREST),
        cv2.COLOR_RGB2GRAY,
    )
    counted = np.cumsum(cv2.calcHist([gray], [0], None, [256], [0, 256]))
    darkest, lightest = (int(np.searchsorted(counted, share * counted[-1])) for share in ENDS)
    spread = lightest - darkest
    if spread >= FEW * 255 or not stands_out(spread, noise(gray)):
        return image
    table = np.clip((np.arange(256, dtype=np.float32) - darkest) * (255 / spread), 0, 255).round().astype(np.uint8)
    return cv2.LUT(image, table)


def normalize_illumination(
    image: np.ndarray,
    *,
    force: bool = False,
    scratch: np.ndarray | None = None,
) -> np.ndarray:
    """Flatten uneven lighting, mobile camera shadows, or spine shading with pure OpenCV."""
    height, width = image.shape[:2]
    if min(height, width) < 64:
        return image
    scale = min(1.0, 320.0 / max(height, width))
    small = _scale(image, scale) if scale < 1.0 else image
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    bg_small = cv2.GaussianBlur(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel), (21, 21), 0)
    bg_range = float(np.percentile(bg_small, 98) - np.percentile(bg_small, 2))
    bg_std = float(bg_small.std())
    bg_median = float(np.median(bg_small))
    if not force and (bg_median < 80.0 or bg_range < 35.0 or bg_std < 12.0):
        return image
    target = float(np.clip(np.percentile(bg_small, 95), 220.0, 250.0))
    if scratch is not None and scratch.nbytes >= image.nbytes and image.dtype == np.uint8:
        out_view = scratch[: image.nbytes].reshape(image.shape)
        if apply_illumination_into(image, bg_small, target, out_view):
            return out_view
    native_out = apply_illumination_native(image, bg_small, target)
    if native_out is not None:
        return native_out
    bg_full = cv2.resize(bg_small.astype(np.float32), (width, height), interpolation=cv2.INTER_LINEAR)
    bg_full = np.maximum(bg_full, 16.0)
    corrected = image.astype(np.float32) * (target / bg_full[:, :, None])
    return np.clip(corrected, 0.0, 255.0).round().astype(np.uint8)


def boost_contrast(image: np.ndarray, *, force: bool = False) -> np.ndarray:
    """Apply gentle LAB L-channel stretch + CLAHE on faint low-contrast pages only."""
    if min(image.shape[:2]) < 64:
        return image
    gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
    p1, p99 = float(np.percentile(gray, 1)), float(np.percentile(gray, 99))
    spread = p99 - p1
    if not force:
        if not stands_out(spread, noise(gray)) or spread >= 140.0:
            return image
    lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_low, l_high = float(np.percentile(l_channel[::2, ::2], 1)), float(np.percentile(l_channel[::2, ::2], 99))
    if l_high - l_low > 1.0:
        table = (
            np.clip(
                (np.arange(256, dtype=np.float32) - l_low) * (225.0 / (l_high - l_low)) + 20.0,
                0.0,
                255.0,
            )
            .round()
            .astype(np.uint8)
        )
        l_channel = cv2.LUT(l_channel, table)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_boosted = clahe.apply(l_channel)
    return cv2.cvtColor(cv2.merge((l_boosted, a_channel, b_channel)), cv2.COLOR_LAB2RGB)


class IlluminationStage:
    name = "illumination"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.illumination == "none":
            return ctx
        if options.illumination not in ("auto", "force"):
            raise ValueError(f"unknown illumination method {options.illumination}")
        lit = normalize_illumination(
            ctx.image,
            force=(options.illumination == "force"),
            scratch=ctx.scratch,
        )
        if lit is ctx.image:
            return ctx
        return ctx.updated(lit, stage=self.name)


class ContrastBoostStage:
    name = "contrast_boost"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.contrast_boost == "none":
            return ctx
        if options.contrast_boost not in ("auto", "force"):
            raise ValueError(f"unknown contrast_boost method {options.contrast_boost}")
        boosted = boost_contrast(ctx.image, force=(options.contrast_boost == "force"))
        if boosted is ctx.image:
            return ctx
        return ctx.updated(boosted, stage=self.name)


register(IlluminationStage())
register(ContrastBoostStage())
