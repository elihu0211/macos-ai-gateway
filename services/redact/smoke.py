"""Redact one real page and one real PDF against the running service; exit non-zero if either fails.

A health endpoint only proves the process answers. This proves the whole chain still works: the OCR service
reads the page, the layout and Apple Vision look for what is not text, pdfium renders and rebuilds the PDF, and
a result of the same size comes back. `scripts/update.sh` rolls back an update that breaks it.
"""
import base64
import io
import json
import pathlib
import sys
import urllib.request
from typing import Any

from PIL import Image

root = pathlib.Path(__file__).resolve().parents[2]
source = (root / "samples/hello.png").read_bytes()


def redact(raw: bytes, media_type: str, **fields: Any) -> dict[str, Any]:
    page = f"data:{media_type};base64," + base64.b64encode(raw).decode()
    body = {"model": "redact", "ocr_model": "apple-vision", **fields,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}]}
    request = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        return json.loads(json.load(reply)["choices"][0]["message"]["content"])


def decoded(uri: str) -> bytes:
    return base64.b64decode(uri.partition(",")[2])


size = Image.open(io.BytesIO(source)).size
result = redact(source, "image/png", visual=["faces", "barcodes"])
painted = Image.open(io.BytesIO(decoded(result["image"])))
if painted.size != size or painted.size != (result["width"], result["height"]):
    sys.exit("smoke test: redact returned a picture of another size")
print("smoke test: redact image ok")

document = io.BytesIO()
Image.open(io.BytesIO(source)).convert("RGB").save(document, "PDF", resolution=72)
result = redact(document.getvalue(), "application/pdf", dpi=72)
if not decoded(result["pdf"]).startswith(b"%PDF-") or [(p["width"], p["height"]) for p in result["pages"]] != [size]:
    sys.exit("smoke test: redact returned no PDF of the same page")
print("smoke test: redact pdf ok")
