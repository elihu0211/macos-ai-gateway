"""Smoke test for services/mlx-ocr. Checks every model whose weights are present; skips cleanly in CI."""
import base64
import json
import pathlib
import sys
import urllib.request

root = pathlib.Path(__file__).resolve().parents[2]
base = f"http://127.0.0.1:{sys.argv[1]}"

with urllib.request.urlopen(f"{base}/health", timeout=10) as reply:
    health = json.load(reply)

models_info = health.get("models") or {"paddleocr-vl": {"weights_present": health.get("weights_present", False)}}
available = [name for name, info in models_info.items() if info.get("weights_present")]
if not available:
    print("smoke test: mlx-ocr skipped (no weights)")
    sys.exit(0)

image = "data:image/png;base64," + base64.b64encode((root / "samples/hello.png").read_bytes()).decode()
for model in available:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]}],
    }
    req = urllib.request.Request(
        f"{base}/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as reply:
        text = json.load(reply)["choices"][0]["message"]["content"]
    if not text.strip():
        sys.exit(f"smoke test: {model} returned no text")
    print(f"smoke test: {model} ok")
