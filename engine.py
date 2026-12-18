"""SikaDeer-OCR 推論。跑在 worker 開出來的模型程序裡，每個程序各載一份模型、一次處理一件。"""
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
        # 多個程序依序載入：避免同時寫 transformers 的程式快取，記憶體尖峰也不會疊在一起
        with open(os.path.join(MODEL_DIR, ".load.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["model"], loaded["charset"] = load(MODEL_DIR, device=device)
        print(f"SikaDeer-OCR loaded on {device} (pid {os.getpid()})", flush=True)
    return loaded["model"], loaded["charset"]


def preload():
    """只載入不回傳：模型物件不能（也不該）跨程序傳回。"""
    get_model()


def read_image(pixels, task):
    model, charset = get_model()
    if task == "text":
        # 不用 read() 的 text 模式：它對白底影像會加跑逐行複查，字距大的手寫行被拆成單字，讀出不相干的內容。
        text, info = llm_read(model, [pixels], "text")[0]
        return {"text": text, "stop": info["stop"]}
    result = read(model, charset, pixels, task=task)
    output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
    if "status" in result:
        output["status"] = result["status"]
    return output


def read_crops(crops, vertical):
    model, charset = get_model()
    return read_lines(model, crops, vertical, charset)
