"""Run one real recognition per engine against the running service; exit non-zero if any fails.

A health endpoint only proves the process answers. This proves it can still do its job, so that
`scripts/update.sh` rolls back an update that breaks inference.
"""
import base64
import json
import os
import pathlib
import sys
import urllib.request

root = pathlib.Path(__file__).resolve().parents[2]
base = f"http://127.0.0.1:{sys.argv[1]}"
image = "data:image/png;base64," + base64.b64encode((root / "samples/hello.png").read_bytes()).decode()

models = ["apple-vision", "pp-ocr"]
if (root / os.environ.get("SIKADEER_MODEL_DIR", "models/sikadeer-flash-ocr") / "onnx/flash.int8.onnx").is_file():
    models.append("hybrid-ocr")
if (root / os.environ.get("SIKADEER_FULL_MODEL_DIR", "models/sikadeer-ocr") / "model.safetensors").is_file():
    models.append("sikadeer-ocr")

checks = [(model, "text") for model in models]
# markdown also runs the layout and table models
if (root / os.environ.get("STRUCTURE_MODEL_DIR", "models/structure") / "layout/inference.onnx").is_file():
    checks.append(("pp-ocr", "markdown"))

for model, task in checks:
    body = {"model": model, "task": task,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]}]}
    request = urllib.request.Request(f"{base}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        text = json.load(reply)["choices"][0]["message"]["content"]
    if not text.strip():
        sys.exit(f"smoke test: {model} {task} returned no text")
    print(f"smoke test: {model} {task} ok")
