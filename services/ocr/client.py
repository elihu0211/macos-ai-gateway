"""Example client. Usage: client.py <model> <image or PDF> [text|markdown|json|kv]"""
import base64
import io
import mimetypes
import os
import sys

from openai import OpenAI

if len(sys.argv) < 3:
    sys.exit(__doc__)

client = OpenAI(
    base_url=os.environ.get("OCR_BASE_URL", "http://127.0.0.1:4000/v1"),
    api_key=os.environ["OCR_API_KEY"],
    # a full queue answers 429, so let the SDK back off and retry; a page may wait minutes in the queue
    max_retries=8,
    timeout=600,
)


def pages(path):
    """Data URIs. A PDF is rendered page by page (pages with a text layer do not need OCR)."""
    if path.lower().endswith(".pdf"):
        import pypdfium2

        for page in pypdfium2.PdfDocument(path):
            buffer = io.BytesIO()
            page.render(scale=200 / 72).to_pil().save(buffer, "PNG")
            yield "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    else:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as file:
            yield f"data:{mime};base64," + base64.b64encode(file.read()).decode()


model, path = sys.argv[1], sys.argv[2]
extra = {"task": sys.argv[3]} if len(sys.argv) > 3 else {}
for url in pages(path):
    reply = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
        extra_body=extra,
    )
    print(reply.choices[0].message.content)
