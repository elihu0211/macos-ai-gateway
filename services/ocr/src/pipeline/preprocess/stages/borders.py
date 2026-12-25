"""Scanner flatbed/ADF dark border trimming stage."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.registry import register


def trim_borders(
    image: np.ndarray,
    *,
    max_ratio: float = 0.08,
    dark_threshold: float = 40.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Trim thick dark flatbed/ADF scanner borders around the outer edges of a page."""
    identity = np.eye(3, dtype=np.float64)
    height, width = image.shape[:2]
    if min(height, width) < 128:
        return image, identity
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    center = gray[height // 4 : (height * 3) // 4, width // 4 : (width * 3) // 4]
    if float(np.median(center)) < 100.0:
        return image, identity

    max_y = int(height * max_ratio)
    max_x = int(width * max_ratio)

    def _edge_strip(lines: np.ndarray) -> int:
        dark_ratio = (lines < dark_threshold).mean(axis=1)
        count = 0
        for ratio in dark_ratio:
            if ratio >= 0.90:
                count += 1
            else:
                break
        return count if count >= 4 else 0

    top = _edge_strip(gray[:max_y, :]) if max_y >= 4 else 0
    bottom = _edge_strip(gray[height - max_y :, :][::-1, :]) if max_y >= 4 else 0
    left = _edge_strip(gray[:, :max_x].T) if max_x >= 4 else 0
    right = _edge_strip(gray[:, width - max_x :][:, ::-1].T) if max_x >= 4 else 0

    if (height - top - bottom) < 64 or (width - left - right) < 64:
        return image, identity
    if (top, bottom, left, right) == (0, 0, 0, 0):
        return image, identity

    cropped = np.ascontiguousarray(image[top : height - bottom, left : width - right])
    shift = np.array(
        [[1.0, 0.0, -float(left)], [0.0, 1.0, -float(top)], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    return cropped, shift


class BorderTrimStage:
    name = "border_trim"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.border_trim == "none":
            return ctx
        if options.border_trim != "auto":
            raise ValueError(f"unknown border_trim method {options.border_trim}")
        trimmed, shift = trim_borders(ctx.image)
        if trimmed is ctx.image:
            return ctx
        return ctx.updated(trimmed, stage=self.name, homography=shift)


register(BorderTrimStage())
