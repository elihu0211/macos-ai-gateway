"""POST /v1/ocr: a file uploaded as multipart or inline, an image or a short PDF, and the `document` of Mistral's
OCR API, which is how the gateway passes a file on. The reading is a stand-in; the pages are really counted and
rendered.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import asyncio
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
from fastapi.responses import JSONResponse  # noqa: E402
from PIL import Image  # noqa: E402

import jobs  # noqa: E402
import mistral  # noqa: E402
import worker  # noqa: E402
from aigw import document  # noqa: E402
from aigw.queueing import Rejected  # noqa: E402
from documents.render import MAX_SELECTION, PageRef  # noqa: E402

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
    answer = await worker.ocr_document(Request({"type": "http", "method": "POST", "headers": headers}, receive))
    return json.loads(bytes(answer.body))


class Served(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def run_fast(function, payload, request):
            return function(payload)

        rendered.clear()
        for target, name, stub in ((worker, "run_fast", run_fast), (worker, "require", lambda *names: None),
                                   (jobs, "pp_ocr", reading)):
            patcher = mock.patch.object(target, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)


class Upload(Served):
    async def test_an_uploaded_image(self):
        data = file_of("PNG")
        out = await post(*multipart(data, model="pp-ocr"))
        self.assertEqual((out["source"]["media_type"], out["pages"][0]["text"]), ("image/png", "144x72"))
        self.assertEqual(rendered, [])  # an image is not written to disk

    async def test_places_to_be_stamped(self):
        asked = []

        def described(payload):
            source, options, task, fields = payload
            asked.append((task, list(fields)))
            size, result = reading(jobs.Read(source, options))
            return size, {**result, "regions": [], "fields": [], "stamps": [], "stamp_places": []}

        uri = "data:image/png;base64," + base64.b64encode(file_of("PNG")).decode()
        gateway = {"document": {"type": "image_url", "image_url": uri}, "stamp_fields": ["公司章", "主管"]}
        with mock.patch.object(jobs, "pp_ocr_described", described):
            for body in (multipart(file_of("PNG"), stamp_fields="公司章, 主管"),
                         (json.dumps(gateway).encode(), "application/json")):
                out = await post(*body)
                self.assertEqual([(found["field"], found["status"]) for found in out["stamp_checks"]],
                                 [("公司章", "unknown"), ("主管", "unknown")])
        self.assertEqual(asked, [("markdown", ["公司章", "主管"])] * 2)
        for more, status in (({"task": "text"}, 400), ({"model": "sikadeer-ocr"}, 400), ({"stamp_fields": [" ："]}, 422),
                             ({"stamp_fields": ["章"] * (worker.MAX_STAMP_FIELDS + 1)}, 422)):
            with self.subTest(more), self.assertRaises(HTTPException) as raised:
                await post(json.dumps({**gateway, **more}).encode(), "application/json")
            self.assertEqual(raised.exception.status_code, status)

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

    async def test_what_is_not_base64_is_refused(self):
        for payload in ("AAA", "A*A=", "\u00e9"):  # Python has another exception for text that is not ASCII
            with self.assertRaises(HTTPException) as raised:
                await post(json.dumps({"file": f"data:image/png;base64,{payload}"}).encode(), "application/json")
            self.assertEqual(raised.exception.status_code, 400, payload)

    async def test_a_long_page_list_is_refused_before_it_is_read(self):
        """Millions of numbers fit in a request; taking them apart held up the service and took gigabytes."""
        uri = "data:image/png;base64," + base64.b64encode(file_of("PNG")).decode()
        inline = {"file": uri}
        source = {"document": {"type": "image_url", "image_url": uri}, "task": "text"}
        longest = "1," * (MAX_SELECTION // 2 - 1) + "1"
        await post(json.dumps({**inline, "pages": longest}).encode(), "application/json")
        await post(json.dumps({**source, "pages": [0] * MAX_SELECTION}).encode(), "application/json")
        bodies = ({**inline, "pages": longest + ",1"}, {**source, "pages": [0] * (MAX_SELECTION + 1)},
                  {**source, "pages": "0," * (MAX_SELECTION // 2) + "0"})
        with mock.patch.object(worker, "select_pages") as select, mock.patch.object(mistral, "one_based") as convert:
            for body in bodies:
                with self.assertRaises(HTTPException) as raised:
                    await post(json.dumps(body).encode(), "application/json")
                self.assertEqual(raised.exception.status_code, 422)
                self.assertTrue(raised.exception.detail.startswith("pages: up to 1000 "), raised.exception.detail)
            with self.assertRaises(HTTPException):
                await post(*multipart(file_of("PNG"), pages=longest + ",1"))
            select.assert_not_called()
            convert.assert_not_called()


class PagesAtOnce(Served):
    """The pages of one file are read side by side, as many as the pool has processes."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(worker.WORKERS, {"fast": 2})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_as_many_pages_at_a_time_as_there_are_processes_and_the_answer_in_page_order(self):
        under_way, most, order = 0, 0, []

        async def read_one(body, source, request, stamp_fields=()):
            nonlocal under_way, most
            under_way += 1
            most = max(most, under_way)
            await asyncio.sleep(0.02 * (6 - source.number))  # the later a page, the sooner it is done
            under_way -= 1
            order.append(source.number)
            line = {"text": str(source.number), "confidence": 1.0, "bbox": [0, 0, 10, 10]}
            return {"width": 9, "height": 9, "engine": "pp-ocr", "text": line["text"], "lines": [line]}

        with mock.patch.object(worker, "read_one", read_one):
            out = await post(*multipart(file_of("PDF", 5)))
        self.assertEqual(most, 2)
        self.assertNotEqual(order, sorted(order))
        self.assertEqual([(page["page"], page["text"]) for page in out["pages"]], [(n, str(n)) for n in range(1, 6)])

    async def test_a_page_that_cannot_be_read_ends_the_others(self):
        started, given_up = [], []

        async def read_one(body, source, request, stamp_fields=()):
            started.append(source.number)
            if source.number == 2:
                raise HTTPException(429, "queue full")
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                given_up.append(source.number)
                raise

        with mock.patch.object(worker, "read_one", read_one), self.assertRaises(HTTPException) as raised:
            await post(*multipart(file_of("PDF", 4)))
        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual((started, given_up), ([1, 2], [1]))  # pages 3 and 4 never took a place in the queue

    async def test_every_page_is_asked_for_the_places_to_be_stamped(self):
        asked = []

        async def read_one(body, source, request, stamp_fields=()):
            asked.append((source.number, list(stamp_fields)))
            return {"width": 9, "height": 9, "engine": "pp-ocr", "text": "", "lines": [], "stamps": [], "stamp_places": []}

        with mock.patch.object(worker, "read_one", read_one):
            out = await post(*multipart(file_of("PDF", 2), stamp_fields="公司章"))
        self.assertEqual(sorted(asked), [(1, ["公司章"]), (2, ["公司章"])])
        self.assertEqual([found["field"] for found in out["stamp_checks"]], ["公司章"])  # one for the file

    async def test_an_image_is_handed_on_as_the_bytes_it_came_in(self):
        data, read = file_of("PNG"), {"width": 9, "height": 9, "engine": "pp-ocr", "text": "", "lines": []}
        with mock.patch.object(worker, "read_one", mock.AsyncMock(return_value=read)) as reading:
            await post(*multipart(data))
        self.assertEqual(reading.call_args.args[1], data)  # and not as text that has to be decoded again

    def test_the_answer_is_written_as_fastapi_would_write_it(self):
        read = {"width": 100, "height": 50, "text": "甲\n\"乙\"", "engine": "pp-ocr", "seconds": 0.125,
                "lines": [{"text": "甲", "confidence": 0.5, "bbox": [0, 0.25, 10, 1e-7],
                           "chars": [{"text": "甲", "bbox": [0, 0, 10, 10], "confidence": 1.0}]}]}
        out = document.ocr([read], "image/png", b"x", "text")
        self.assertEqual(worker.as_json(out), JSONResponse(out).body)
        with self.assertRaises(ValueError):
            worker.as_json({"confidence": float("nan")})  # not JSON: better no answer than one no client can read


class MistralFormat(Served):
    """What the gateway's /v1/ocr sends and needs back."""

    async def ask(self, data: bytes, kind: str = "application/pdf", **options: Any) -> dict:
        field = "document_url" if kind == "application/pdf" else "image_url"
        uri = f"data:{kind};base64," + base64.b64encode(data).decode()
        body = {"model": "pp-ocr", "document": {"type": field, field: uri}, **options}
        return await post(json.dumps(body).encode(), "application/json")

    async def test_the_answer_is_a_document_with_the_fields_of_that_api(self):
        data = file_of("PNG")
        out = await self.ask(data, "image/png", task="text")
        self.assertEqual((out["schema"], out["pages"][0]["lines"][0]["text"]), ("document.v1", "144x72"))
        self.assertEqual(out["usage_info"], {"pages_processed": 1, "doc_size_bytes": len(data)})
        page = out["pages"][0]
        self.assertEqual((page["index"], page["page"], page["markdown"], page["images"]), (0, 1, "144x72", []))
        self.assertEqual(page["dimensions"], {"dpi": 200, "width": 144, "height": 72})

    async def test_pages_are_counted_from_0(self):
        for asked in ([0, 2], "0,2", [2, 0]):
            out = await self.ask(file_of("PDF", 4), task="text", pages=asked)
            self.assertEqual([(page["index"], page["page"]) for page in out["pages"]], [(0, 1), (2, 3)], asked)
        out = await self.ask(file_of("PDF", 4), task="text", pages=3)  # the gateway sends a single one as a number
        self.assertEqual([page["index"] for page in out["pages"]], [3])
        out = await self.ask(file_of("PDF", 4), task="text", pages="1-2, 3")
        self.assertEqual([page["index"] for page in out["pages"]], [1, 2, 3])
        for wrong in ([-1], "a", "", [], "1-", "9" * MAX_SELECTION):
            with self.assertRaises((HTTPException, Rejected), msg=wrong) as raised:
                await self.ask(file_of("PDF", 4), task="text", pages=wrong)
            error = raised.exception
            self.assertEqual(error.status_code if isinstance(error, HTTPException) else error.status, 400)

    async def test_markdown_unless_another_task_or_an_engine_without_it_is_asked_for(self):
        cases: list[tuple[str, Any, str]] = [("pp-ocr", None, "markdown"), ("hybrid-ocr", None, "markdown"),
                                             ("apple-vision", None, "text"), ("pp-ocr", "json", "json")]
        for model, task, expected in cases:
            source = mistral.Source(type="image_url", image_url="data:,")
            self.assertEqual(worker.OcrRequest(model=model, task=task, document=source).chat().task, expected)
            self.assertEqual(worker.OcrRequest(model=model, task=task, file="data:,").chat().task, task or "text")

    async def test_an_option_without_effect_is_named(self):
        out = await self.ask(file_of("PNG"), "image/png", task="text", include_image_base64=True, table_format="html",
                             extract_header=False, include_blocks=True, bbox_annotation_format={"type": "text"})
        self.assertEqual(out["warnings"], [{"page": 1, "code": "ignored_include_image_base64"},
                                           {"page": 1, "code": "ignored_table_format"}])

    async def test_what_a_language_model_would_write_is_refused(self):
        with self.assertRaises(HTTPException) as raised:
            await self.ask(file_of("PNG"), "image/png", bbox_annotation_format={"type": "json_schema"})
        self.assertEqual(raised.exception.status_code, 400)

    async def test_a_schema_is_filled_from_the_fields(self):
        schema = {"type": "object", "properties": {"name": {"type": "string", "title": "姓名"}, "重量": {"type": "number"}}}
        asked = {"type": "json_schema", "json_schema": {"name": "form", "schema": schema}}
        fields = [{"key": "姓名", "value": "王小明", "confidence": 0.4, "bbox": [1, 1, 9, 9], "review": True}]
        read = {"width": 9, "height": 9, "engine": "pp-ocr", "text": "", "lines": [], "regions": [], "fields": fields}
        with mock.patch.object(worker, "read_one", mock.AsyncMock(return_value=read)):
            out = await self.ask(file_of("PNG"), "image/png", document_annotation_format=asked)
        self.assertEqual(json.loads(out["document_annotation"]), {"name": "王小明", "重量": None})
        self.assertEqual(out["pages"][0]["fields"], fields)
        self.assertEqual(out["warnings"], [{"page": 1, "code": "annotation_review", "field": "name"},
                                           {"page": 1, "code": "annotation_missing", "field": "重量"}])

    async def test_a_schema_needs_a_task_that_finds_fields(self):
        asked = {"type": "json_schema", "json_schema": {"name": "form", "schema": {"type": "object"}}}
        source = mistral.Source(type="image_url", image_url="data:,")
        for model, task in (("pp-ocr", "markdown"), ("sikadeer-ocr", "kv")):
            body = worker.OcrRequest(model=model, document=source, document_annotation_format=asked)
            self.assertEqual(body.chat().task, task)
        with mock.patch.object(worker, "read_one") as reading:
            for model, task in (("apple-vision", None), ("pp-ocr", "text"), ("sikadeer-ocr", "markdown")):
                with self.assertRaises(HTTPException) as raised:
                    await self.ask(file_of("PNG"), "image/png", model=model, task=task, document_annotation_format=asked)
                self.assertEqual(raised.exception.status_code, 400)
            with self.assertRaises(HTTPException) as raised:
                uri = "data:image/png;base64," + base64.b64encode(file_of("PNG")).decode()
                await post(json.dumps({"file": uri, "document_annotation_format": asked}).encode(), "application/json")
            self.assertEqual(raised.exception.status_code, 400)
            reading.assert_not_called()

    async def test_an_address_and_two_files_are_refused(self):
        address = {"type": "document_url", "document_url": "https://example.com/a.pdf"}
        for body, status in (({"document": address}, 400), ({"document": {"type": "image_url"}}, 422),
                             ({"document": address, "file": "data:image/png;base64,AA=="}, 422)):
            with self.assertRaises(HTTPException) as raised:
                await post(json.dumps(body).encode(), "application/json")
            self.assertEqual(raised.exception.status_code, status, body)

    def test_a_block_has_its_corners_and_its_content(self):
        read = {"width": 100, "height": 50, "text": "甲", "engine": "pp-ocr",
                "regions": [{"type": "text", "bbox": [0, 0.4, 100, 50]},
                            {"type": "table", "bbox": [0, 60, 9, 90], "html": "<table></table>"},
                            {"type": "image", "bbox": [20, 60, 29, 90]}],
                "lines": [{"text": "甲", "bbox": [0, 0, 10, 10]}]}
        out = mistral.answer(document.ocr([read], "image/png", b"x", "markdown"), 200, 1, [])
        text, table, picture = out["pages"][0]["blocks"]
        self.assertEqual([text[name] for name in ("top_left_x", "top_left_y", "bottom_right_x", "bottom_right_y")],
                         [0, 0, 100, 50])
        self.assertEqual((text["content"], table["content"], picture["image_id"]), ("甲", "<table></table>", "p1-b3"))


if __name__ == "__main__":
    unittest.main()
