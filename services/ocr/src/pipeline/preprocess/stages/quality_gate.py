"""Fast quality gates (blank-page detection)."""
from __future__ import annotations

import cv2
import numpy as np

from pipeline.quality import noise, stands_out


def is_blank_page(image: np.ndarray) -> bool:
    """Fast (< 2 ms) blank-page detector for skipping empty scan backsides without touching text or dark pages."""
    small = image if min(image.shape[:2]) < 16 else image[::4, ::4]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    p1, p99 = float(np.percentile(gray, 1)), float(np.percentile(gray, 99))
    return p99 >= 180.0 and not stands_out(p99 - p1, noise(gray))
