"""The service: what a request may ask for, the job that serves it, and what comes back.

The OCR service is replaced by a small server on a free port that answers with a prepared reading.

    uv run --project services/redact python -m unittest discover -s services/redact/tests
"""
import base64
import io
import json
import pathlib
import sys
import threading
import traceback
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "clients" / "python" / "src"),
                str(ROOT / "services" / "redact" / "src"), str(ROOT / "services" / "redact")]

import aigw_client  # noqa: E402
import jobs  # noqa: E402
import redaction  # noqa: E402
import worker  # noqa: E402
from aigw import document  # noqa: E402
from aigw.queueing import Lane, Overloaded, Rejected  # noqa: E402
from fastapi import HTTPException, Request  # noqa: E402
from PIL import Image  # noqa: E402
from test_redaction import line, region  # noqa: E402

SECRET = "A123456789"
jobs.NAME_MODEL = False  # no test asks the model of this Mac; test_names.py stands in for it


def uri_of(value: str | None) -> str:
    """A data URI of an answer, which has to be there."""
    assert value is not None
    return value


def data_uri(size=(400, 100), fmt="PNG", media="image/png"):
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, fmt)
    return f"data:{media};base64," + base64.b64encode(buffer.getvalue()).decode()


class FakeOcr:
    """Answers every chat completion with `reading`, and remembers what it was asked."""

    def __init__(self, reading, status=200, finish="stop"):
        self.reading, self.status, self.finish, self.asked = reading, status, finish, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body["messages"] = "..."  # the page itself is of no interest here
                outer.asked.append(body)
                if outer.status == 200:
                    answer = {"choices": [{"finish_reason": outer.finish,
                                           "message": {"content": json.dumps(outer.reading)}}]}
                else:
                    answer = {"error": {"message": "the OCR service says no"}}
                payload = json.dumps(answer).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def page(*lines, width=400, height=100, regions=(), review=0):
    return {"text": "\n".join(item["text"] for item in lines), "lines": list(lines), "width": width,
            "height": height, "engine": "pp-ocr", "seconds": 0.1, "review": review, "regions": list(regions)}


class Structured(unittest.TestCase):
    """What POST /v1/redact and POST /v1/ocr answer."""

    def test_a_redaction_gives_places_and_the_file_but_no_text(self):
        result = {"image": "data:image/png;base64,AAAA", "pdf": None, "width": 400, "height": 100, "pages": None,
                  "findings": [{"type": "tw_id", "source": "text", "box": [1, 2, 3, 4]}], "review": 1,
                  "truncated": False}
        out = document.redacted(result, data_uri())
        self.assertEqual(out["redactions"], [{"page": 1, "type": "tw_id", "source": "text", "bbox": [1, 2, 3, 4]}])
        self.assertEqual((out["output"]["media_type"], out["pages"][0]["text"], out["pages"][0]["lines"]),
                         ("image/png", None, []))
        self.assertEqual(out["warnings"], [{"page": 1, "code": "unsettled_lines"}])
        self.assertEqual(out["source"]["media_type"], "image/png")

    def test_a_disputed_line_is_listed_and_the_text_has_no_marks(self):
        read = {"text": "重 ⟦230|280⟧", "width": 100, "height": 50, "engine": "hybrid-ocr", "lines": [
            {"text": "重 230", "marked": "重 ⟦230|280⟧", "status": "review", "confidence": 0.4, "bbox": [0, 0, 10, 10],
             "readings": {"pp_ocrv6": {"text": "重 230"}, "sikadeer_flash": {"text": "重 280"}}}],
                "regions": [{"type": "text", "bbox": [0, 0, 20, 20]}]}
        out = document.ocr([read], "image/png", b"x", "text")
        self.assertEqual(out["pages"][0]["text"], "重 230")
        self.assertEqual(out["pages"][0]["blocks"][0]["line_ids"], ["p1-l1"])
        self.assertEqual([a["text"] for a in out["review"][0]["alternatives"]], ["重 230", "重 280"])

    def test_the_full_models_marks_become_review_entries(self):
        read = {"text": '{"fields": [{"key": "重量", "value": "⟦230|?⟧", "bbox": [0, 0, 999, 999]}]}',
                "width": 100, "height": 50, "engine": "sikadeer-ocr", "stop": "cap"}
        out = document.ocr([read], "image/png", b"x", "kv")
        self.assertEqual(out["pages"][0]["fields"],
                         [{"key": "重量", "value": "230", "confidence": None, "bbox": [0, 0, 100, 50], "review": True}])
        self.assertEqual(out["warnings"], [{"page": 1, "code": "truncated"}])

    def test_fill_takes_a_colour(self):
        self.assertTrue(redaction.is_fill("#FF8800"))
        self.assertFalse(redaction.is_fill("red"))
        self.assertEqual(worker.RedactRequest(file="x", fill="#ffffff").chat().fill, "#ffffff")
        painted = redaction.paint(Image.new("RGB", (20, 20), "black"), [(2, 2, 10, 10)], "#ff8800")
        self.assertEqual(painted.getpixel((5, 5)), (255, 136, 0))


class Uploaded(unittest.IsolatedAsyncioTestCase):
    """POST /v1/redact with a multipart file instead of JSON."""

    async def send(self, data: bytes, **fields: str) -> list[dict]:
        parts = [f'--x\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                 for name, value in fields.items()]
        parts.append(b'--x\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n' + data
                     + b"\r\n--x--\r\n")
        body = b"".join(parts)

        async def receive() -> dict:
            return {"type": "http.request", "body": body, "more_body": False}

        headers = [(b"content-type", b"multipart/form-data; boundary=x"), (b"content-length", str(len(body)).encode())]
        seen: list[dict] = []

        async def answer(chat, request):
            seen.append(chat.model_dump())
            result = {"image": None, "pdf": None, "width": 1, "height": 1, "pages": None, "findings": [], "review": 0,
                      "truncated": False}
            return {"choices": [{"message": {"content": json.dumps(result)}}]}

        with mock.patch.object(worker, "answer", answer):
            await worker.redact_document(Request({"type": "http", "method": "POST", "headers": headers}, receive))
        return seen

    async def test_the_file_and_the_fields(self):
        image = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(image, "PNG")
        chat = (await self.send(image.getvalue(), entities="tw_id, phone", dry_run="true", fill="#FFFFFF"))[0]
        self.assertEqual((chat["entities"], chat["dry_run"], chat["fill"]), (["tw_id", "phone"], True, "#FFFFFF"))
        url = chat["messages"][0]["content"][0]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    async def test_what_is_not_a_picture_is_refused(self):
        with self.assertRaises(HTTPException) as raised:
            await self.send(b"PK\x03\x04")
        self.assertEqual(raised.exception.status_code, 415)


class Asked:
    """Just enough of a Request: a body, and a caller who stays."""

    headers: dict[str, str] = {}

    def __init__(self, **fields):
        body = {"model": "redact", "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": data_uri()}}]}], **fields}
        self.body = json.dumps(body).encode()

    async def stream(self):
        yield self.body

    async def is_disconnected(self):
        return False


async def chat(request: object) -> dict[str, Any]:
    """worker.chat_completions with a stand-in for the request, which needs only `stream()` and `is_disconnected()`."""
    return await worker.chat_completions(cast(Request, request))


class Inline:
    """A pool that runs the job here instead of in another process."""

    async def run(self, function, payload, batch=False, wanted=None, tenant="default", priority=1, max_wait=0):
        return function(payload)


def request_of(**fields):
    return worker.ChatRequest.model_validate_json(Asked(**fields).body)


class WhatMayBeAsked(unittest.TestCase):
    def refused(self, **fields):
        with self.assertRaises(HTTPException) as caught:
            worker.plan_of(request_of(**fields))
        return caught.exception.status_code, caught.exception.detail

    def test_everything_is_looked_for_by_default(self):
        job = worker.plan_of(request_of())
        self.assertEqual(job.options.entities, redaction.ENTITIES)
        self.assertEqual((job.options.visual, job.ocr_model, job.dry_run, job.options.pad), ((), "pp-ocr", False, 4))

    def test_the_asked_kinds_are_kept_once_and_in_order(self):
        job = worker.plan_of(request_of(entities=["phone", "tw_id", "phone"], visual=["faces", "seal", "faces"]))
        self.assertEqual((job.options.entities, job.options.visual), (("phone", "tw_id"), ("faces", "seal")))

    def test_visual_alone_is_enough(self):
        self.assertEqual(worker.plan_of(request_of(entities=[], visual=["barcodes"])).options.entities, ())

    def test_unknown_kinds_are_named_with_what_is_available(self):
        status, message = self.refused(entities=["blood_type"])
        self.assertEqual(status, 400)
        self.assertIn("blood_type", message)
        self.assertIn("tw_id", message)
        status, message = self.refused(visual=["signature"])
        self.assertEqual(status, 400)
        self.assertIn("signature", message)
        self.assertIn("barcodes", message)

    def test_a_request_that_looks_for_nothing_is_refused(self):
        self.assertEqual(self.refused(entities=[])[0], 400)

    def test_regions_need_the_layout_model_so_not_apple_vision(self):
        self.assertEqual(self.refused(visual=["seal"], ocr_model="apple-vision")[0], 400)
        self.assertEqual(self.refused(visual=["image"], ocr_model="apple-vision")[0], 400)
        worker.plan_of(request_of(visual=["faces", "barcodes"], ocr_model="apple-vision"))  # Vision runs here
        worker.plan_of(request_of(visual=["red_seal"], ocr_model="apple-vision"))  # colour needs no layout model

    def test_only_hybrid_ocr_has_lines_to_review(self):
        self.assertEqual(self.refused(mask_review=True)[0], 400)
        self.assertTrue(worker.plan_of(request_of(mask_review=True, ocr_model="hybrid-ocr")).options.mask_review)

    def test_the_fill_is_black_or_the_background_and_nothing_else(self):
        self.assertEqual(worker.plan_of(request_of()).options.fill, "black")
        self.assertEqual(worker.plan_of(request_of(fill="background")).options.fill, "background")
        with self.assertRaises(HTTPException) as caught:
            worker.plan_of(request_of(fill="blur"))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("black, background", caught.exception.detail)

    def test_padding_has_limits(self):
        self.assertEqual(self.refused(pad=-1)[0], 400)
        self.assertEqual(self.refused(pad=65)[0], 400)

    def test_exactly_one_image(self):
        for content in ("text only", [], [{"type": "image_url", "image_url": {"url": data_uri()}}] * 2):
            with self.assertRaises(HTTPException) as caught:
                worker.plan_of(request_of(messages=[{"role": "user", "content": content}]))
            self.assertEqual(caught.exception.status_code, 400)

    def test_an_unknown_ocr_model_is_a_validation_error(self):
        with self.assertRaises(Exception):
            request_of(ocr_model="gpt")


class TheJob(unittest.TestCase):
    def setUp(self):
        self.ocr = FakeOcr(page(line(f"ID:{SECRET} ok")))
        self.addCleanup(self.ocr.close)
        patcher = mock.patch.object(jobs, "OCR_URL", self.ocr.url)
        patcher.start()
        self.addCleanup(patcher.stop)

    def job(self, url=None, ocr_model="pp-ocr", dry_run=False, **options):
        return jobs.Job(url or data_uri(), ocr_model, redaction.Options(**options), dry_run)

    def test_it_paints_the_data_and_says_where_but_never_what(self):
        result = jobs.run(self.job())
        painted = Image.open(io.BytesIO(base64.b64decode(uri_of(result["image"]).partition(",")[2])))
        self.assertEqual(painted.size, (400, 100))
        self.assertEqual(painted.getpixel((60, 25)), (0, 0, 0))
        self.assertEqual(painted.getpixel((350, 25)), (255, 255, 255))
        self.assertEqual(result["counts"], {"tw_id": 1})
        (finding,) = result["findings"]
        self.assertEqual((finding["type"], finding["source"]), ("tw_id", "text"))
        self.assertEqual(len(finding["box"]), 4)
        self.assertNotIn(SECRET, json.dumps({k: v for k, v in result.items() if k != "image"}))
        self.assertEqual((result["width"], result["height"], result["dry_run"]), (400, 100, False))
        self.assertEqual((result["review"], result["truncated"], result["ocr_model"]), (0, False, "pp-ocr"))

    def test_a_dry_run_finds_without_painting(self):
        result = jobs.run(self.job(dry_run=True))
        self.assertIsNone(result["image"])
        self.assertEqual(result["counts"], {"tw_id": 1})
        self.assertTrue(result["dry_run"])

    def test_the_reading_asked_for_fits_the_request(self):
        jobs.run(self.job())
        jobs.run(self.job(ocr_model="apple-vision"))
        jobs.run(self.job(visual=("seal",)))
        text, vision, layout = self.ocr.asked
        self.assertEqual((text["model"], text["task"], text.get("char_boxes")), ("pp-ocr", "text", True))
        self.assertEqual((vision["model"], vision["task"], vision.get("char_boxes")), ("apple-vision", "text", None))
        self.assertEqual((layout["task"], layout.get("char_boxes")), ("json", True))

    def test_seals_come_from_the_regions_of_the_reading(self):
        self.ocr.reading = page(line("ok"), regions=[region("seal", (100, 20, 140, 60))])
        result = jobs.run(self.job(visual=("seal",)))
        self.assertEqual((result["counts"], [f["source"] for f in result["findings"]]), ({"seal": 1}, ["layout"]))
        painted = Image.open(io.BytesIO(base64.b64decode(uri_of(result["image"]).partition(",")[2])))
        self.assertEqual(painted.getpixel((120, 40)), (0, 0, 0))

    def test_what_the_reading_left_unsure_is_reported(self):
        self.ocr.reading, self.ocr.finish = page(line("ok", status="review"), review=1), "length"
        result = jobs.run(self.job())
        self.assertEqual((result["review"], result["truncated"]), (1, True))

    def test_any_image_format_goes_in_and_a_png_comes_out(self):
        result = jobs.run(self.job(url=data_uri(fmt="JPEG", media="image/jpeg")))
        self.assertTrue(uri_of(result["image"]).startswith("data:image/png;base64,"))
        self.assertEqual(self.ocr.asked[0]["messages"], "...")

    def test_a_format_that_is_not_taken_is_refused_by_name(self):
        for fmt in ("GIF", "PPM"):
            with self.assertRaises(Rejected) as caught:
                jobs.run(self.job(url=data_uri(fmt=fmt)))
            self.assertEqual(caught.exception.status, 400)
            self.assertIn("PNG, JPEG, TIFF, WebP or BMP", caught.exception.message)
            self.assertNotIn("HEIC", caught.exception.message)
        self.assertEqual(self.ocr.asked, [])

    def test_heic_is_refused_without_naming_heic(self):
        raw = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 32
        url = "data:image/heic;base64," + base64.b64encode(raw).decode()
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job(url=url))
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("PNG, JPEG, TIFF, WebP or BMP", caught.exception.message)
        self.assertNotIn("HEIC", caught.exception.message)
        self.assertEqual(self.ocr.asked, [])

    def test_pages_that_are_not_inline_images_are_refused_before_anything_is_read(self):
        for url in ("https://example.invalid/page.png", "data:image/png;base64,@@@", "data:image/png;base64,AAAA",
                    "data:image/png;base64,\u00e9"):
            with self.assertRaises(Rejected) as caught:
                jobs.run(self.job(url=url))
            self.assertEqual(caught.exception.status, 400, url)
        self.assertEqual(self.ocr.asked, [])

    def test_a_page_with_too_many_pixels_is_refused(self):
        with mock.patch.object(jobs, "MAX_PIXELS", 1000), self.assertRaises(Rejected) as caught:
            jobs.run(self.job())
        self.assertEqual(caught.exception.status, 413)

    def test_a_reading_of_another_picture_is_not_trusted(self):
        self.ocr.reading = page(line(SECRET), width=200, height=100)
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job())
        self.assertEqual(caught.exception.status, 502)

    def test_a_broken_reading_is_refused_without_quoting_the_page(self):
        broken = line(f"ID:{SECRET}")
        broken["chars"] = broken["chars"][:-1]  # one box short of its text
        self.ocr.reading = page(broken)
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job())
        self.assertEqual(caught.exception.status, 502)
        self.assertNotIn(SECRET, caught.exception.message)
        # what a worker process sends home is the formatted traceback, and the original error is left out of it
        self.assertNotIn(SECRET, "".join(traceback.format_exception(caught.exception)))

    def test_what_the_ocr_service_refuses_the_caller_hears_as_is(self):
        self.ocr.status = 400
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job())
        self.assertEqual((caught.exception.status, caught.exception.message), (400, "the OCR service says no"))

    def test_how_failures_are_told(self):
        def told(error):
            return jobs.upstream(error).status

        self.assertEqual(told(redaction.NoVision("no")), 503)
        self.assertEqual(told(aigw_client.Unavailable("down", 503)), 503)
        self.assertEqual(told(aigw_client.RateLimited("busy", 429)), 503)
        self.assertEqual(told(aigw_client.Rejected("big", 413)), 413)
        self.assertEqual(told(aigw_client.Rejected("odd", 404)), 502)
        self.assertEqual(told(aigw_client.Unauthorized("no", 401)), 502)
        self.assertEqual(told(aigw_client.InvalidResponse("odd")), 502)


class TheEndpoint(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ocr = FakeOcr(page(line(f"ID:{SECRET} ok")))
        self.addCleanup(self.ocr.close)
        for patcher in (mock.patch.object(jobs, "OCR_URL", self.ocr.url),
                        mock.patch.dict(worker.state, {"lane": Lane(2, 2), "pool": Inline()})):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_the_answer_is_a_chat_completion_that_holds_one_json_document(self):
        reply = await chat(Asked())
        self.assertEqual((reply["object"], reply["model"]), ("chat.completion", "redact"))
        (choice,) = reply["choices"]
        self.assertEqual(choice["finish_reason"], "stop")
        result = json.loads(choice["message"]["content"])
        self.assertEqual(result["counts"], {"tw_id": 1})
        self.assertTrue(uri_of(result["image"]).startswith("data:image/png;base64,"))

    async def test_the_options_reach_the_job(self):
        reply = await chat(Asked(entities=["email"], dry_run=True))
        result = json.loads(reply["choices"][0]["message"]["content"])
        self.assertEqual((result["findings"], result["image"]), ([], None))

    async def refused(self, **fields):
        with self.assertRaises(HTTPException) as caught:
            await chat(Asked(**fields))
        return caught.exception.status_code

    async def test_an_image_url_with_no_url_is_not_an_image(self):
        class NoUrl(Asked):
            def __init__(self):
                self.body = json.dumps({"model": "redact", "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"detail": "high"}}]}]}).encode()

        with self.assertRaises(HTTPException) as caught:
            await chat(NoUrl())
        self.assertEqual(caught.exception.status_code, 400)

    async def test_the_model_name_and_streaming(self):
        self.assertEqual(await self.refused(model="pp-ocr"), 404)
        self.assertEqual(await self.refused(stream=True), 400)
        reply = await chat(Asked(model="openai/redact"))
        self.assertEqual(reply["model"], "redact")

    async def test_a_body_that_is_not_a_request(self):
        class Garbage(Asked):
            def __init__(self):
                self.body = b'{"model": "redact"}'

        with self.assertRaises(HTTPException) as caught:
            await chat(Garbage())
        self.assertEqual(caught.exception.status_code, 422)

    async def test_a_full_lane_answers_at_once_and_reads_nothing(self):
        worker.state["lane"] = lane = Lane(1, 0)
        with lane.admit(), self.assertRaises(Overloaded):  # its one place is taken
            await chat(Asked())
        self.assertEqual(self.ocr.asked, [])

    async def test_a_refusal_of_a_job_reaches_the_caller_in_the_openai_error_shape(self):
        reply = worker.rejected(cast(Request, None), Rejected(400, "cannot decode image: x"))
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(json.loads(bytes(reply.body))["error"]["type"], "invalid_request_error")
        busy = worker.rejected(cast(Request, None), Rejected(503, "later"))
        self.assertEqual((busy.status_code, busy.headers["retry-after"]), (503, "5"))

    async def test_health_says_whether_the_workers_run(self):
        class Pool:
            def __init__(self, state):
                self._state = state

            def state(self):
                return self._state

        for pool, status in (("ready", 200), ("loading", 200), ("failed", 503)):
            worker.state["pool"] = cast(worker.Runner, Pool(pool))
            self.assertEqual((await worker.health()).status_code, status)

    def test_the_only_model_is_listed(self):
        self.assertEqual([m["id"] for m in worker.list_models()["data"]], ["redact"])


if __name__ == "__main__":
    unittest.main()
