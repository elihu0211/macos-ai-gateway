"""Denoising and optional adaptive binarisation stages."""
from __future__ import annotations

import cv2

from config import Preprocess
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.registry import register


class DenoiseStage:
    name = "denoise"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.denoise == "none":
            return ctx
        if options.denoise == "median":
            return ctx.updated(cv2.medianBlur(ctx.image, 3), stage=self.name)
        if options.denoise == "nlmeans":
            return ctx.updated(cv2.fastNlMeansDenoisingColored(ctx.image, None, 5, 5, 7, 21), stage=self.name)
        raise ValueError(f"unknown denoise method {options.denoise}")


class BinarizeStage:
    name = "binarize"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if options.binarize == "none":
            return ctx
        if options.binarize != "adaptive":
            raise ValueError(f"unknown binarize method {options.binarize}")
        gray = cv2.cvtColor(ctx.image, cv2.COLOR_RGB2GRAY)
        block = max(15, (min(gray.shape) // 30) | 1)
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 15)
        return ctx.updated(cv2.cvtColor(binary, cv2.COLOR_GRAY2RGB), stage=self.name)


register(DenoiseStage())
register(BinarizeStage())
