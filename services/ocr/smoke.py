"""Run one real recognition per engine against the running service; exit non-zero if any fails.

A health endpoint only proves the process answers. This proves it can still do its job, so that
`scripts/update.sh` rolls back an update that breaks inference.
"""
import base64
import json
import pathlib
import sys
import urllib.request

root = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "lib"), str(root / "services" / "ocr" / "src")]
from config import load_config  # noqa: E402

folders = load_config().models
base = f"http://127.0.0.1:{sys.argv[1]}"
image = "data:image/png;base64," + base64.b64encode((root / "samples/hello.png").read_bytes()).decode()

models = ["apple-vision", "pp-ocr"]
if (folders.ppocr / "det/inference.onnx").is_file() and (folders.ppocr / "rec/inference.onnx").is_file():
    models.append("auto-ocr")
if (folders.sikadeer / "onnx/flash.int8.onnx").is_file():
    models.append("hybrid-ocr")
if (folders.sikadeer_full / "model.safetensors").is_file():
    models.append("sikadeer-ocr")

checks = [(model, "text") for model in models]
# markdown also runs the layout and table models
if (folders.structure / "layout/inference.onnx").is_file():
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
