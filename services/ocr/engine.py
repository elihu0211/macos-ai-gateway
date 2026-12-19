"""SikaDeer-OCR inference. Runs in the model processes; each holds one copy of the model."""
import contextlib
import fcntl
import logging
import os

import torch
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read, read_lines

MODEL_DIR = os.environ.get("SIKADEER_MODEL_DIR", "models/sikadeer-ocr")
DEVICE = "mps" if torch.backends.mps.is_available() else "cpu"
# the library runs BF16 on CUDA only; on the Apple GPU it needs less than FP32 memory and time
DTYPE = torch.bfloat16 if DEVICE == "mps" else torch.float32

log = logging.getLogger("uvicorn.error")
loaded = {}


def precision():
    """Images arrive as FP32, so BF16 weights need autocast around every model call."""
    return torch.autocast(DEVICE, dtype=DTYPE) if DEVICE == "mps" else contextlib.nullcontext()


def get_model():
    if not loaded:
        # load one process at a time: shared transformers cache, and no stacked memory peaks
        with open(os.path.join(MODEL_DIR, ".load.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["model"], loaded["charset"] = load(MODEL_DIR, device=DEVICE, dtype=DTYPE)
        print(f"SikaDeer-OCR loaded on {DEVICE} (pid {os.getpid()})", flush=True)
    return loaded["model"], loaded["charset"]


def preload():
    """Load only: the model cannot (and should not) be sent back to the parent."""
    get_model()


def read_image(job):
    pixels, task = job
    model, charset = get_model()
    if task == "text":
        # not read(task="text"): on white paper it re-checks line by line and splits widely spaced
        # handwriting into single characters
        with precision():
            text, info = llm_read(model, [pixels], "text")[0]
        return {"text": text, "stop": info["stop"]}
    with precision():
        result = read(model, charset, pixels, task=task)
    output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
    if "status" in result:
        output["status"] = result["status"]
    return output


def read_crops(crops):
    """[(pixels, vertical)] -> one reading per crop; crops may come from several requests."""
    model, charset = get_model()
    with precision():
        return read_lines(model, [pixels for pixels, _ in crops], [vertical for _, vertical in crops], charset)
