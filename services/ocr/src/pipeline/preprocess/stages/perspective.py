"""4-corner perspective dewarp stage for photographed documents."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.registry import register
from pipeline.preprocess.stages.geometry import _scale


def _order_quad(points: np.ndarray) -> np.ndarray:
    """Order 4 points as [top-left, top-right, bottom-right, bottom-left]."""
    pts = points.reshape(4, 2).astype(np.float64)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).reshape(4)
    return np.array(
        [
            pts[int(np.argmin(sums))],
            pts[int(np.argmin(diffs))],
            pts[int(np.argmax(sums))],
            pts[int(np.argmax(diffs))],
        ],
        dtype=np.float64,
    )


def _is_skewed_quad(quad: np.ndarray) -> bool:
    """True when at least one corner deviates from 90 degrees by >= 3 degrees or opposite sides differ."""
    for i in range(4):
        prev_pt, cur_pt, next_pt = quad[(i - 1) % 4], quad[i], quad[(i + 1) % 4]
        v1 = prev_pt - cur_pt
        v2 = next_pt - cur_pt
        denom = float(np.linalg.norm(v1) * np.linalg.norm(v2))
        if denom < 1e-6:
            return False
        cos_angle = float(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0))
        angle = float(np.degrees(np.arccos(cos_angle)))
        if abs(angle - 90.0) >= 3.0:
            return True
    widths = (float(np.linalg.norm(quad[1] - quad[0])), float(np.linalg.norm(quad[2] - quad[3])))
    heights = (float(np.linalg.norm(quad[3] - quad[0])), float(np.linalg.norm(quad[2] - quad[1])))
    return (max(widths) / max(min(widths), 1.0) > 1.05) or (max(heights) / max(min(heights), 1.0) > 1.05)


def unwarp_perspective(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Detect a 4-corner photographed document sheet and dewarp it via homography."""
    identity = np.eye(3, dtype=np.float64)
    height, width = image.shape[:2]
    if min(height, width) < 128:
        return image, identity
    scale = min(1.0, 640.0 / max(height, width))
    small = _scale(image, scale) if scale < 1.0 else image
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return image, identity
    page_area = float(small.shape[0] * small.shape[1])
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = cv2.contourArea(contour)
        if not (0.20 * page_area <= area <= 0.92 * page_area):
            continue
        peri = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.02 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        quad_small = _order_quad(approx)
        if not _is_skewed_quad(quad_small):
            continue
        src = quad_small / scale
        out_w = int(round(max(float(np.linalg.norm(src[1] - src[0])), float(np.linalg.norm(src[2] - src[3])))))
        out_h = int(round(max(float(np.linalg.norm(src[3] - src[0])), float(np.linalg.norm(src[2] - src[1])))))
        if out_w < 64 or out_h < 64:
            continue
        dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float64)
        homography = cv2.getPerspectiveTransform(src.astype(np.float32), dst.astype(np.float32)).astype(np.float64)
        warped = cv2.warpPerspective(
            image, homography, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
        )
        return warped, homography
    return image, identity


class PerspectiveStage:
    name = "perspective"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.perspective == "none":
            return ctx
        if options.perspective != "auto":
            raise ValueError(f"unknown perspective method {options.perspective}")
        warped, homography = unwarp_perspective(ctx.image)
        if warped is ctx.image:
            return ctx
        return ctx.updated(warped, stage=self.name, homography=homography)


register(PerspectiveStage())
