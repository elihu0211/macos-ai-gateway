"""What the worker processes run. Arguments and results cross process boundaries.

A process loads only what its jobs need: the fast pool PP-OCRv6 and Apple Vision, the dual pool also
SikaDeer-Flash-OCR, the full pool the whole SikaDeer-OCR.
"""
import fcntl
import os

import numpy as np

import vision
from config import load_config

config = load_config()
loaded = {}


def present(name):
    """Are the files of one model there? name: ppocr | flash | full."""
    models = config.models
    if name == "ppocr":
        return all((models.ppocr / part / "inference.onnx").is_file() for part in ("det", "rec"))
    if name == "flash":
        weights = "onnx/flash.int8.onnx" if config.recognizer.b_backend == "onnx" else "model.safetensors"
        return (models.sikadeer / weights).is_file() and (models.sikadeer / "charset.json").is_file()
    return (models.sikadeer_full / "model.safetensors").is_file()


def engine():
    if "engine" not in loaded:
        from pipeline.dual_read_engine import DualReadEngine

        loaded["engine"] = DualReadEngine(config)
    return loaded["engine"]


def full():
    if "full" not in loaded:
        from recognizers.sikadeer_full_reader import SikaDeerFullReader

        # load one process at a time, so memory peaks do not stack
        with open(config.models.sikadeer_full / ".load.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["full"] = SikaDeerFullReader(config.models.sikadeer_full, config.full.device, config.full.threads)
        print(f"SikaDeer-OCR loaded on {loaded['full'].device} (pid {os.getpid()})", flush=True)
    return loaded["full"]


def warm_fast():
    vision.warm()
    if present("ppocr"):
        engine()


def warm_dual():
    if present("ppocr") and present("flash"):
        engine().reader_b


def warm_full():
    if present("full"):
        full()


def page(url):
    image = vision.decode_image(url)
    return image.size, np.asarray(image)


def pp_ocr(url):
    size, pixels = page(url)
    return size, engine().read_single(pixels)


def first_pass(url):
    """hybrid-ocr, first half: (size, result, crops of the disputed lines)."""
    size, pixels = page(url)
    result, crops = engine().first_pass(pixels)
    return size, result, crops


def read_disputed(crops):
    """Disputed line crops -> the decoder's text for each; crops may come from several requests."""
    return full().read_lines(crops)


def read_page(job):
    url, task = job
    size, pixels = page(url)
    return size, full().read(pixels, task)
