"""Redact one real page against the running service; exit non-zero if it fails.

A health endpoint only proves the process answers. This proves the whole chain still works: the OCR service
reads the page, the layout and Apple Vision look for what is not text, and a picture of the same size comes back.
`scripts/update.sh` rolls back an update that breaks it.
"""
import base64
import io
import json
import pathlib
import sys
import urllib.request

from PIL import Image

root = pathlib.Path(__file__).resolve().parents[2]
source = (root / "samples/hello.png").read_bytes()
image = "data:image/png;base64," + base64.b64encode(source).decode()
body = {"model": "redact", "ocr_model": "apple-vision", "visual": ["faces", "barcodes"],
        "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]}]}
request = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
with urllib.request.urlopen(request, timeout=300) as reply:
    result = json.loads(json.load(reply)["choices"][0]["message"]["content"])

painted = Image.open(io.BytesIO(base64.b64decode(result["image"].partition(",")[2])))
if painted.size != Image.open(io.BytesIO(source)).size or painted.size != (result["width"], result["height"]):
    sys.exit("smoke test: redact returned a picture of another size")
print("smoke test: redact ok")
