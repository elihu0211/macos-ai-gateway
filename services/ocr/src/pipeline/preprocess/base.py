"""Protocol for a single pluggable preprocessing stage (Python, OpenCV, C++ nanobind, or Swift)."""
from __future__ import annotations

from typing import Protocol

from config import Preprocess
from pipeline.preprocess.context import PageContext


class Stage(Protocol):
    """Any callable object that transforms a PageContext using Preprocess options."""

    name: str

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext: ...
