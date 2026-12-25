"""Pluggable OCR preprocessing pipeline package."""
from pipeline.preprocess import stages  # noqa: F401 - registers built-in stages
from pipeline.preprocess.base import Stage
from pipeline.preprocess.context import PageContext, PreparedPage
from pipeline.preprocess.registry import DEFAULT_STAGES, PRESETS, get_stage, list_stages, register
from pipeline.preprocess.runner import PreprocessPipeline, pipeline_for, prepare

__all__ = [
    "DEFAULT_STAGES",
    "PRESETS",
    "PageContext",
    "PreparedPage",
    "PreprocessPipeline",
    "Stage",
    "get_stage",
    "list_stages",
    "pipeline_for",
    "prepare",
    "register",
]
