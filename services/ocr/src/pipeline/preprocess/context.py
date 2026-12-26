"""Data contracts shared across all pluggable preprocessing stages."""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass(frozen=True)
class PreparedPage:
    image: np.ndarray  # RGB uint8
    to_original: np.ndarray  # 3x3, prepared -> original
    angle: float  # degrees of skew that were removed
    applied: tuple[str, ...] = ()  # stage names that modified the page
    timings_ms: tuple[tuple[str, float], ...] = ()  # (stage_name, elapsed_ms)
    base: PageContext | None = field(default=None, repr=False, compare=False)  # pre-scale/deskew context for pass 2

    def original_points(self, points: np.ndarray) -> np.ndarray:
        """(N, 2) points on the prepared page -> the same points on the original image."""
        return cv2.perspectiveTransform(
            points.reshape(-1, 1, 2).astype(np.float64), self.to_original
        ).reshape(-1, 2)


@dataclass(frozen=True)
class PageContext:
    """Immutable state passed through each preprocessing stage."""

    image: np.ndarray  # RGB uint8
    matrix: np.ndarray  # 3x3, original -> current
    angle: float = 0.0
    applied: tuple[str, ...] = ()
    timings_ms: tuple[tuple[str, float], ...] = ()
    requested_angle: float | None = None
    scratch: np.ndarray | None = field(default=None, repr=False, compare=False)

    def updated(
        self,
        image: np.ndarray,
        *,
        stage: str,
        homography: np.ndarray | None = None,
        angle: float | None = None,
    ) -> PageContext:
        """Return a new context after a stage mutates the image (composing its 3x3 matrix automatically)."""
        new_matrix = (homography @ self.matrix) if homography is not None else self.matrix
        new_angle = self.angle if angle is None else angle
        return PageContext(
            image=image,
            matrix=new_matrix,
            angle=new_angle,
            applied=(*self.applied, stage),
            timings_ms=self.timings_ms,
            requested_angle=self.requested_angle,
            scratch=self.scratch,
        )

    def with_timing(self, stage: str, ms: float) -> PageContext:
        """Record elapsed milliseconds for one executed stage."""
        return PageContext(
            image=self.image,
            matrix=self.matrix,
            angle=self.angle,
            applied=self.applied,
            timings_ms=(*self.timings_ms, (stage, round(ms, 3))),
            requested_angle=self.requested_angle,
            scratch=self.scratch,
        )
