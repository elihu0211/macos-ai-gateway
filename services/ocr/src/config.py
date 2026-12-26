"""Load config/ocr_config.yaml, the one place with the defaults of the pipeline. A file named by OCR_CONFIG says
only what is different. Relative paths start at the repository root.

    python config.py ppocr    print the folder of one model, as services/ocr/fetch.sh asks

Unknown keys are errors, so that a typo does not silently fall back to a default.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, fields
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
    orientation: Path  # without it pages are read as they are
    structure: Path  # layout/ and table/


@dataclass(frozen=True)
class Cpu:
    """Worker processes and threads. 0 workers means: decide from the number of performance cores."""

    fast_workers: int
    dual_workers: int
    full_workers: int
    det_threads: int
    reader_a_threads: int
    reader_b_threads: int


@dataclass(frozen=True)
class Coreml:
    """The text detector and PP-OCRv6 on the GPU of Apple silicon, through ONNX Runtime's CoreML provider.

    On by default (`OCR_COREML=false` forces CPU). Core ML keeps GPU buffers for every shape, so the defaults are few:
    six widths with four lines a call and three page sizes. With eight lines and twelve page sizes a process took 21 GB.
    A service builds them in one inference process (pipeline/inference.py); a script that has none builds its own.

    One session is built for each shape below, and an input is padded up to the smallest shape that holds it. The CPU
    reads what fits none of them and everything when this is off or the provider is missing."""

    enabled: bool  # OCR_COREML overrides
    cache_dir: str  # compiled models, from the repository root; deleting it only costs the rebuild
    # widths of the recognition canvas; the height is recognizer.a_height
    rec_widths: list[int]
    rec_batch: int  # lines in one GPU call; recognizer.a_batch still sets how many the CPU takes
    # [height, width] of detection inputs; one page sized shape alone takes about 2.7 GB
    det_shapes: list[list[int]]  # none: the detector stays on the CPU


@dataclass(frozen=True)
class Preprocess:
    max_side: int
    min_side: int
    full_range: bool
    enlarge_below: int  # pixels; 0 = never
    enlarge_to: int
    orientation: bool
    deskew: bool
    deskew_max_angle: float
    denoise: str  # none | median | nlmeans
    binarize: str  # none | adaptive
    illumination: str = "none"  # none | auto | force
    perspective: str = "none"  # none | auto
    border_trim: str = "none"  # none | auto
    contrast_boost: str = "none"  # none | auto | force
    preset: str = "default"  # default | scan_clean | mobile_photo | accounting_voucher | hard_scan
    stages: list[str] | tuple[str, ...] | None = None  # overrides preset when set


@dataclass(frozen=True)
class Detector:
    """None keeps the value shipped with the model (inference.yml)."""

    max_side: int
    threshold: float | None
    box_threshold: float | None
    unclip_ratio: float | None


@dataclass(frozen=True)
class Recognizer:
    a_height: int
    a_max_ratio: float  # wider lines are read in pieces
    a_batch: int
    b_height: int  # 0 keeps the crop's own height
    b_max_ratio: float
    b_batch: int
    b_backend: str  # onnx (int8) | torch (fp32)
    traditional_only: bool  # no reader writes Simplified forms; OCR_LANGUAGES overrides


@dataclass(frozen=True)
class Arbiter:
    accept_confidence: float
    margin: float
    dictionary_weight: float
    uncertain_below: float


@dataclass(frozen=True)
class Full:
    """The full SikaDeer-OCR: third reader for disputed lines, and the markdown / json / kv tasks."""

    escalate: bool  # False: no language model is used for the text task
    device: str  # cpu | mps | auto
    threads: int  # CPU threads when device is cpu


@dataclass(frozen=True)
class Config:
    models: Models
    cpu: Cpu
    coreml: Coreml
    preprocess: Preprocess
    detector: Detector
    recognizer: Recognizer
    arbiter: Arbiter
    full: Full


T = TypeVar("T")


def _section(kind: type[T], values: dict[str, Any], name: str) -> T:
    unknown = set(values) - {f.name for f in fields(cast("Any", kind))}
    if unknown:
        raise ValueError(f"unknown keys in section {name}: {', '.join(sorted(unknown))}")
    return kind(**values)


def wants_traditional_only(languages: str) -> bool:
    """Traditional Chinese is asked for, and nothing that also writes with the Simplified forms."""
    codes = [code.strip().lower() for code in languages.split(",")]
    return any("hant" in c for c in codes) and not any("hans" in c or c.startswith("ja") for c in codes)


def _read(path: Path) -> dict[str, dict[str, Any]]:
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
    return {name: values or {} for name, values in data.items()}


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """The shipped YAML file, then the one of OCR_CONFIG (or `path`), then the settings of this machine."""
    # here, so that the classes above can be used without lib/ in the path
    from aigw.settings import Ocr, load

    machine = load(Ocr)
    data = _read(DEFAULT_PATH)
    if chosen := path or machine.ocr_config:
        for name, values in _read(Path(chosen)).items():
            data[name] = {**data[name], **values}
    folders = {"ppocr": machine.ppocr_model_dir, "sikadeer": machine.sikadeer_model_dir,
               "sikadeer_full": machine.sikadeer_full_model_dir, "orientation": machine.orientation_model_dir,
               "structure": machine.structure_model_dir}
    data["models"].update({key: folder for key, folder in folders.items() if folder})
    workers = {"fast_workers": machine.ocr_fast_workers, "dual_workers": machine.ocr_dual_workers,
               "full_workers": machine.ocr_full_workers}
    data["cpu"].update({key: count for key, count in workers.items() if count is not None})
    if machine.ocr_coreml is not None:
        data["coreml"]["enabled"] = machine.ocr_coreml
    if os.environ.get("OCR_LANGUAGES"):  # only when somebody set it: its default does not overrule the file
        data["recognizer"]["traditional_only"] = wants_traditional_only(machine.ocr_languages)
    models = _section(Models, {key: ROOT / value for key, value in data["models"].items()}, "models")
    return Config(
        models=models,
        cpu=_section(Cpu, data["cpu"], "cpu"),
        coreml=_section(Coreml, data["coreml"], "coreml"),
        preprocess=_section(Preprocess, data["preprocess"], "preprocess"),
        detector=_section(Detector, data["detector"], "detector"),
        recognizer=_section(Recognizer, data["recognizer"], "recognizer"),
        arbiter=_section(Arbiter, data["arbiter"], "arbiter"),
        full=_section(Full, data["full"], "full"),
    )


if __name__ == "__main__":
    print(getattr(load_config().models, sys.argv[1]))
