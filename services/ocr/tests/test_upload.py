"""POST /v1/ocr: a file uploaded as multipart or inline, an image or a short PDF. The reading is a stand-in; the
pages are really counted and rendered.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import base64
import io
import json
import pathlib
import sys
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from fastapi import HTTPException, Request  # noqa: E402
from PIL import Image  # noqa: E402

import jobs  # noqa: E402
import worker  # noqa: E402
from documents.render import PageRef  # noqa: E402

rendered: list[str] = []  # the temporary files the pages were rendered from


def reading(job: Any) -> tuple[tuple[int, int], dict]:
    """Stands in for pp-ocr: says how large the page was that it was given."""
    if isinstance(job.source, PageRef):
        rendered.append(job.source.path)
    image = jobs.load(job.source)
    line = {"text": f"{image.width}x{image.height}", "confidence": 1.0, "bbox": [0, 0, 10, 10]}
    return image.size, {"text": line["text"], "lines": [line], "model_versions": {}}


def file_of(fmt: str, pages: int = 1) -> bytes:
    out = io.BytesIO()
    first, *more = [Image.new("RGB", (144, 72), "white") for _ in range(pages)]
    first.save(out, fmt, **({"save_all": True, "append_images": more} if more else {}))
    return out.getvalue()


def multipart(data: bytes, **fields: str) -> tuple[bytes, str]:
    parts = [f'--x\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields.items()]
    parts.append(b'--x\r\nContent-Disposition: form-data; name="file"; filename="scan"\r\n\r\n' + data + b"\r\n--x--\r\n")
    return b"".join(parts), "multipart/form-data; boundary=x"


async def post(body: bytes, content_type: str) -> dict:
    async def receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    headers = [(b"content-type", content_type.encode()), (b"content-length", str(len(body)).encode())]
    return await worker.ocr_document(Request({"type": "http", "method": "POST", "headers": headers}, receive))


class Upload(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def run_fast(function, payload, request):
            return function(payload)

        rendered.clear()
        for target, name, stub in ((worker, "run_fast", run_fast), (worker, "require", lambda *names: None),
                                   (jobs, "pp_ocr", reading)):
            patcher = mock.patch.object(target, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_an_uploaded_image(self):
        data = file_of("PNG")
        out = await post(*multipart(data, model="pp-ocr"))
        self.assertEqual((out["source"]["media_type"], out["pages"][0]["text"]), ("image/png", "144x72"))
        self.assertEqual(rendered, [])  # an image is not written to disk

    async def test_every_page_of_a_pdf_at_the_resolution_asked_for(self):
        out = await post(*multipart(file_of("PDF", 2), dpi="144"))
        self.assertEqual(out["source"]["page_count"], 2)
        self.assertEqual([page["page"] for page in out["pages"]], [1, 2])
        self.assertEqual([page["lines"][0]["id"] for page in out["pages"]], ["p1-l1", "p2-l1"])
        self.assertEqual(out["pages"][0]["width"], 2 * out["pages"][0]["height"])
        self.assertFalse(any(pathlib.Path(path).exists() for path in rendered), "the upload was left on disk")

    async def test_a_pdf_inline_in_json(self):
        uri = "data:application/pdf;base64," + base64.b64encode(file_of("PDF")).decode()
        out = await post(json.dumps({"file": uri}).encode(), "application/json")
        self.assertEqual(len(out["pages"]), 1)

    async def test_too_many_pages_are_refused(self):
        with self.assertRaises(HTTPException) as raised:
            await post(*multipart(file_of("PDF", worker.settings.ocr_sync_max_pages + 1)))
        self.assertEqual(raised.exception.status_code, 413)
        self.assertIn("/v1/documents", raised.exception.detail)

    async def test_the_pages_asked_for_keep_their_numbers(self):
        out = await post(*multipart(file_of("PDF", 8), pages="2,7-8"))
        self.assertEqual([page["page"] for page in out["pages"]], [2, 7, 8])
        self.assertEqual(out["source"]["page_count"], 8)

    async def test_what_is_not_a_picture_or_a_pdf_is_refused(self):
        inline_url = (b'{"file": "http://x/y.png"}', "application/json")
        for body, status in ((multipart(b"PK\x03\x04 a spreadsheet"), 415), (multipart(b""), 415), (inline_url, 400)):
            with self.assertRaises(HTTPException) as raised:
                await post(*body)
            self.assertEqual(raised.exception.status_code, status)


if __name__ == "__main__":
    unittest.main()
