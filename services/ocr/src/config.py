"""Load config/ocr_config.yaml. Relative paths in it start at the repository root.

Unknown keys are errors, so that a typo does not silently fall back to a default.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, TypeVar, cast

import yaml

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "ocr_config.yaml"


@dataclass(frozen=True)
class Models:
    """Model folders and the common-character list."""

    ppocr: Path
    sikadeer: Path
    sikadeer_full: Path
    common_chars: Path
    orientation: Path = ROOT / "models/orientation"  # without it pages are read as they are
    structure: Path = ROOT / "models/structure"  # layout/ and table/


@dataclass(frozen=True)
class Cpu:
    """Worker processes and threads. 0 workers means: decide from the number of performance cores."""

    fast_workers: int = 0
    dual_workers: int = 0
    det_threads: int = 4
    reader_a_threads: int = 4
    reader_b_threads: int = 4


@dataclass(frozen=True)
class Coreml:
    """The text detector and PP-OCRv6 on the GPU of Apple silicon, through ONNX Runtime's CoreML provider.

    Off by default. Core ML keeps GPU buffers for every shape, in every process, so the defaults are few: reader A
    only, two lines a call. With eight lines and twelve detector shapes on top a process took 21 GB.

    One session is built for each shape below, and an input is padded up to the smallest shape that holds it. The CPU
    reads what fits none of them and everything when this is off or the provider is missing."""

    enabled: bool = False
    cache_dir: str = "var/coreml"  # compiled models, from the repository root; deleting it only costs the rebuild
    # widths of the recognition canvas; the height is recognizer.a_height
    rec_widths: list[int] = field(default_factory=lambda: [320, 480, 640, 960, 1280, 1920])
    rec_batch: int = 2  # lines in one GPU call; recognizer.a_batch still sets how many the CPU takes
    # [height, width] of detection inputs for the GPU; one page sized shape alone takes about 2.7 GB a process
    det_shapes: list[list[int]] = field(default_factory=list)  # none: the detector stays on the CPU


@dataclass(frozen=True)
class Preprocess:
    max_side: int = 4000
    min_side: int = 64
    orientation: bool = True
    deskew: bool = True
    deskew_max_angle: float = 10.0
    denoise: str = "none"  # none | median | nlmeans
    binarize: str = "none"  # none | adaptive


@dataclass(frozen=True)
class Detector:
    """None keeps the value shipped with the model (inference.yml)."""

    max_side: int = 2048
    threshold: float | None = None
    box_threshold: float | None = None
    unclip_ratio: float | None = None


@dataclass(frozen=True)
class Recognizer:
    a_height: int = 48
    a_max_ratio: float = 40.0  # wider lines are read in pieces
    a_batch: int = 8
    a_traditional_only: bool = True  # PP-OCRv6 never writes Simplified forms; OCR_LANGUAGES overrides
    b_height: int = 0  # 0 keeps the crop's own height
    b_max_ratio: float = 25.0
    b_batch: int = 16
    b_backend: str = "onnx"  # onnx (int8) | torch (fp32)


@dataclass(frozen=True)
class Arbiter:
    accept_confidence: float = 0.9
    margin: float = 0.2
    dictionary_weight: float = 0.2
    uncertain_below: float = 0.9


@dataclass(frozen=True)
class Full:
    """The full SikaDeer-OCR: third reader for disputed lines, and the markdown / json / kv tasks."""

    escalate: bool = True  # False: no language model is used for the text task
    device: str = "auto"  # cpu | mps | auto
    threads: int = 8  # CPU threads when device is cpu


@dataclass(frozen=True)
class Config:
    models: Models
    cpu: Cpu = field(default_factory=Cpu)
    coreml: Coreml = field(default_factory=Coreml)
    preprocess: Preprocess = field(default_factory=Preprocess)
    detector: Detector = field(default_factory=Detector)
    recognizer: Recognizer = field(default_factory=Recognizer)
    arbiter: Arbiter = field(default_factory=Arbiter)
    full: Full = field(default_factory=Full)


T = TypeVar("T")


def _section(kind: type[T], values: dict[str, Any] | None, name: str) -> T:
    values = values or {}
    unknown = set(values) - {f.name for f in fields(cast("Any", kind))}
    if unknown:
        raise ValueError(f"unknown keys in section {name}: {', '.join(sorted(unknown))}")
    return kind(**values)


def wants_traditional_only(languages: str) -> bool:
    """Traditional Chinese is asked for, and nothing that also writes with the Simplified forms."""
    codes = [code.strip().lower() for code in languages.split(",")]
    return any("hant" in c for c in codes) and not any("hans" in c or c.startswith("ja") for c in codes)


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """Read the YAML file (OCR_CONFIG overrides the default) and apply environment overrides."""
    path = Path(path or os.environ.get("OCR_CONFIG") or DEFAULT_PATH)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"cannot read {path}: it is not a mapping of sections")
    data = cast("dict[str, Any]", data)
    sections = {f.name for f in fields(Config)}
    if set(data) - sections:
        raise ValueError(f"unknown sections in {path}: {', '.join(sorted(set(data) - sections))}")

    models = dict(data.get("models") or {})
    for key, variable in (("ppocr", "PPOCR_MODEL_DIR"), ("sikadeer", "SIKADEER_MODEL_DIR"),
                          ("sikadeer_full", "SIKADEER_FULL_MODEL_DIR"), ("orientation", "ORIENTATION_MODEL_DIR"),
                          ("structure", "STRUCTURE_MODEL_DIR")):
        if os.environ.get(variable):
            models[key] = os.environ[variable]
    cpu = dict(data.get("cpu") or {})
    for key, variable in (("fast_workers", "OCR_FAST_WORKERS"), ("dual_workers", "OCR_DUAL_WORKERS")):
        if os.environ.get(variable):
            cpu[key] = int(os.environ[variable])
    coreml = dict(data.get("coreml") or {})
    if os.environ.get("OCR_COREML"):
        coreml["enabled"] = os.environ["OCR_COREML"].strip().lower() not in ("0", "off", "false", "no")
    recognizer = dict(data.get("recognizer") or {})
    if os.environ.get("OCR_LANGUAGES"):
        recognizer["a_traditional_only"] = wants_traditional_only(os.environ["OCR_LANGUAGES"])
    resolved = _section(Models, {key: ROOT / value for key, value in models.items()}, "models")
    return Config(
        models=resolved,
        cpu=_section(Cpu, cpu, "cpu"),
        coreml=_section(Coreml, coreml, "coreml"),
        preprocess=_section(Preprocess, data.get("preprocess"), "preprocess"),
        detector=_section(Detector, data.get("detector"), "detector"),
        recognizer=_section(Recognizer, recognizer, "recognizer"),
        arbiter=_section(Arbiter, data.get("arbiter"), "arbiter"),
        full=_section(Full, data.get("full"), "full"),
    )
