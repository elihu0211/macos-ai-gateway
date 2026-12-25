"""Stage registry and declarative pipeline presets."""
from __future__ import annotations

from pipeline.preprocess.base import Stage

_REGISTRY: dict[str, Stage] = {}

DEFAULT_STAGES: tuple[str, ...] = (
    "border_trim",
    "perspective",
    "illumination",
    "contrast_boost",
    "denoise",
    "deskew",
    "binarize",
)

PRESETS: dict[str, tuple[str, ...]] = {
    "default": DEFAULT_STAGES,
    "scan_clean": ("border_trim", "deskew"),
    "mobile_photo": ("border_trim", "perspective", "illumination", "contrast_boost", "deskew"),
    "accounting_voucher": ("border_trim", "illumination", "contrast_boost", "deskew"),
    "hard_scan": ("border_trim", "illumination", "watermark_suppress", "contrast_boost", "fax_sharpen", "deskew"),
}


def register(stage: Stage) -> Stage:
    """Register a preprocessing stage by its unique name."""
    _REGISTRY[stage.name] = stage
    return stage


def get_stage(name: str) -> Stage:
    """Look up a registered preprocessing stage by name."""
    if name not in _REGISTRY:
        known = ", ".join(sorted(_REGISTRY))
        raise KeyError(f"unknown preprocessing stage {name!r}; registered: {known}")
    return _REGISTRY[name]


def list_stages() -> tuple[str, ...]:
    """Return all registered preprocessing stage names in registration order."""
    return tuple(_REGISTRY.keys())
