"""SikaDeer-OCR inference. Runs in the model processes; each holds one copy of the model."""
import fcntl
import logging
import os

import torch
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read, read_lines

MODEL_DIR = os.environ.get("SIKADEER_MODEL_DIR", "models/sikadeer-ocr")

log = logging.getLogger("uvicorn.error")
loaded = {}


def get_model():
    if not loaded:
        device = "mps" if torch.backends.mps.is_available() else "cpu"
        # load one process at a time: shared transformers cache, and no stacked memory peaks
        with open(os.path.join(MODEL_DIR, ".load.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["model"], loaded["charset"] = load(MODEL_DIR, device=device)
        print(f"SikaDeer-OCR loaded on {device} (pid {os.getpid()})", flush=True)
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
        text, info = llm_read(model, [pixels], "text")[0]
        return {"text": text, "stop": info["stop"]}
    result = read(model, charset, pixels, task=task)
    output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
    if "status" in result:
        output["status"] = result["status"]
    return output


def read_crops(crops):
    """[(pixels, vertical)] -> one reading per crop; crops may come from several requests."""
    model, charset = get_model()
    return read_lines(model, [pixels for pixels, _ in crops], [vertical for _, vertical in crops], charset)
