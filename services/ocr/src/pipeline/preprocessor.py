"""Stage 1 compatibility facade delegating to the pluggable `pipeline.preprocess` package."""
from __future__ import annotations

import numpy as np

from config import Preprocess
from pipeline.preprocess import (
    DEFAULT_STAGES,
    PRESETS,
    PageContext,
    PreparedPage,
    PreprocessPipeline,
    Stage,
    get_stage,
    list_stages,
    register,
)
from pipeline.preprocess.stages.borders import trim_borders
from pipeline.preprocess.stages.geometry import (
    A_PAGE,
    MOST,
    SLANTED,
    WORTH,
    closer,
    estimate_skew,
    line_height,
    quarter_turn,
    slant,
    straighter,
)
from pipeline.preprocess.stages.lighting import FEW, STEP, boost_contrast, full_range, normalize_illumination
from pipeline.preprocess.stages.perspective import unwarp_perspective
from pipeline.preprocess.stages.quality_gate import is_blank_page

_DEFAULT_PIPELINE = PreprocessPipeline(DEFAULT_STAGES)


def prepare(
    image: np.ndarray,
    options: Preprocess,
    turn: int = 0,
    enlarge: float = 1.0,
    angle: float | None = None,
) -> PreparedPage:
    """RGB uint8 page -> prepared page using the default pluggable stage pipeline."""
    return _DEFAULT_PIPELINE.run(image, options, turn=turn, enlarge=enlarge, angle=angle)


__all__ = [
    "A_PAGE",
    "DEFAULT_STAGES",
    "FEW",
    "MOST",
    "PRESETS",
    "SLANTED",
    "STEP",
    "WORTH",
    "PageContext",
    "PreparedPage",
    "PreprocessPipeline",
    "Stage",
    "boost_contrast",
    "closer",
    "estimate_skew",
    "full_range",
    "get_stage",
    "is_blank_page",
    "line_height",
    "list_stages",
    "normalize_illumination",
    "prepare",
    "quarter_turn",
    "register",
    "slant",
    "straighter",
    "trim_borders",
    "unwarp_perspective",
]
