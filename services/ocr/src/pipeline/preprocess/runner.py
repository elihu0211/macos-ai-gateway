"""Composable preprocessing pipeline runner with automatic coordinate tracking and per-stage timing."""
from __future__ import annotations

import time
from collections.abc import Sequence

import numpy as np

from config import Preprocess
from pipeline.preprocess.base import Stage
from pipeline.preprocess.context import PageContext, PreparedPage
from pipeline.preprocess.registry import DEFAULT_STAGES, PRESETS, get_stage
from pipeline.preprocess.stages.geometry import _scale, quarter_turn


class PreprocessPipeline:
    """Executes an ordered sequence of pluggable Stage objects against a PageContext."""

    def __init__(self, stages: Sequence[str | Stage] = DEFAULT_STAGES) -> None:
        self.stages: tuple[Stage, ...] = tuple(
            get_stage(item) if isinstance(item, str) else item for item in stages
        )

    @classmethod
    def from_preset(cls, name: str) -> PreprocessPipeline:
        """Build a pipeline from a named preset in registry.PRESETS."""
        if name not in PRESETS:
            known = ", ".join(sorted(PRESETS))
            raise KeyError(f"unknown preprocessing preset {name!r}; available: {known}")
        return cls(PRESETS[name])

    def run(
        self,
        image: np.ndarray,
        options: Preprocess,
        *,
        turn: int = 0,
        enlarge: float = 1.0,
        angle: float | None = None,
    ) -> PreparedPage:
        """Prepare an RGB uint8 page through all configured stages and return inverse coordinate transform."""
        matrix = quarter_turn(turn, image.shape[1], image.shape[0])
        if turn:
            image = np.ascontiguousarray(np.rot90(image, turn // 90))
        longest, shortest = max(image.shape[:2]), min(image.shape[:2])
        factor = 1.0
        if longest > options.max_side:
            factor = options.max_side / longest
        elif shortest < options.min_side:
            factor = min(options.min_side / shortest, options.max_side / longest)
        if enlarge > 1.0:
            factor = max(factor, min(factor * enlarge, options.max_side / longest))
        if factor != 1.0:
            height, width = image.shape[:2]
            image = _scale(image, factor)
            matrix = np.diag([image.shape[1] / width, image.shape[0] / height, 1.0]) @ matrix

        ctx = PageContext(image=image, matrix=matrix, requested_angle=angle)
        for stage in self.stages:
            started = time.perf_counter()
            next_ctx = stage.run(ctx, options)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            ctx = next_ctx.with_timing(stage.name, elapsed_ms)

        return PreparedPage(
            image=ctx.image,
            to_original=np.linalg.inv(ctx.matrix),
            angle=ctx.angle,
            applied=ctx.applied,
            timings_ms=ctx.timings_ms,
        )


_PIPELINE_CACHE: dict[tuple[str, ...], PreprocessPipeline] = {}


def pipeline_for(options: Preprocess) -> PreprocessPipeline:
    """Return a cached PreprocessPipeline resolved from options.stages or options.preset."""
    if options.stages is not None:
        stage_names = tuple(options.stages)
    else:
        if options.preset not in PRESETS:
            known = ", ".join(sorted(PRESETS))
            raise KeyError(f"unknown preprocessing preset {options.preset!r}; available: {known}")
        stage_names = PRESETS[options.preset]
    pipeline = _PIPELINE_CACHE.get(stage_names)
    if pipeline is None:
        pipeline = PreprocessPipeline(stage_names)
        _PIPELINE_CACHE[stage_names] = pipeline
    return pipeline


def prepare(
    image: np.ndarray,
    options: Preprocess,
    turn: int = 0,
    enlarge: float = 1.0,
    angle: float | None = None,
) -> PreparedPage:
    """RGB uint8 page -> prepared page using the configured pluggable stage pipeline."""
    return pipeline_for(options).run(image, options, turn=turn, enlarge=enlarge, angle=angle)
