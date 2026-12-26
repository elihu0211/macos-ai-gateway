"""PDF in, PDF out: pages rendered, read and painted in turn, and a new PDF built from the painted pictures alone.

    uv run --project services/redact python -m unittest discover -s services/redact/tests
"""
import base64
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "clients" / "python" / "src"),
                str(ROOT / "services" / "redact" / "src"), str(ROOT / "services" / "redact")]

import jobs  # noqa: E402
import pypdfium2  # noqa: E402
import redaction  # noqa: E402
import worker  # noqa: E402
from aigw.queueing import Lane, Rejected  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from PIL import Image  # noqa: E402
from test_redaction import line  # noqa: E402
from test_service import SECRET, Asked, FakeOcr, Inline, chat, page, request_of, uri_of  # noqa: E402


def pdf_of(*sizes):
    """A PDF of blank pages, one per (width, height), as large in points as in pixels."""
    images = [Image.new("RGB", size, "white") for size in sizes]
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=72)
    return out.getvalue()


def text_pdf(text=f"Secret {SECRET}", title="Confidential Title X"):
    """A one page PDF, 300 x 100 points, with a real text layer, a title and an author, written by hand."""
    content = f"BT /F1 24 Tf 20 50 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Title ({title}) /Author (Jane Author) /Producer (Original Producer) >>".encode()]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R /Info 6 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)


def uri(raw):
    return "data:application/pdf;base64," + base64.b64encode(raw).decode()


def pictures(raw, scale=1):
    document = pypdfium2.PdfDocument(raw)
    try:
        return [document[i].render(scale=scale).to_pil().convert("RGB") for i in range(len(document))]
    finally:
        document.close()


class Pages(unittest.TestCase):
    def test_pages_are_rendered_at_the_asked_resolution(self):
        with redaction.open_pages(pdf_of((400, 100), (300, 300)), 144, 20, 50_000_000) as (count, pages):
            sizes = [picture.size for picture in pages]
        self.assertEqual((count, sizes), (2, [(800, 200), (600, 600)]))

    def test_a_pdf_is_known_by_its_content(self):
        self.assertTrue(redaction.is_pdf(pdf_of((10, 10))))
        self.assertFalse(redaction.is_pdf(b"\x89PNG\r\n\x1a\n"))

    def refused(self, raw, dpi=72, max_pages=20, max_pixels=50_000_000):
        with self.assertRaises(redaction.PdfRefused) as caught:
            with redaction.open_pages(raw, dpi, max_pages, max_pixels):
                pass
        return caught.exception.status

    def test_too_many_pages_are_refused_before_any_is_rendered(self):
        self.assertEqual(self.refused(pdf_of((10, 10), (10, 10)), max_pages=1), 413)

    def test_a_page_that_is_too_large_is_refused_and_not_shrunk(self):
        self.assertEqual(self.refused(pdf_of((400, 100), (1000, 1000)), max_pixels=500_000), 413)
        self.assertEqual(self.refused(pdf_of((400, 100)), dpi=300, max_pixels=500_000), 413)  # large at this dpi

    def test_the_size_is_checked_without_loading_a_page(self):
        raw = pdf_of((400, 100), (1000, 1000))
        with mock.patch.object(pypdfium2.PdfDocument, "__getitem__", side_effect=AssertionError("a page was loaded")):
            self.assertEqual(self.refused(raw, max_pixels=500_000), 413)

    def test_a_turned_page_has_the_size_it_is_shown_in(self):
        raw = text_pdf().replace(b"/MediaBox [0 0 300 100]", b"/MediaBox [0 0 300 100] /Rotate 90")
        document = pypdfium2.PdfDocument(raw)
        self.addCleanup(document.close)
        self.assertEqual(document.get_page_size(0), document[0].get_size())
        with redaction.open_pages(raw, 72, 20, 50_000_000) as (_, pages):
            self.assertEqual([picture.size for picture in pages], [(100, 300)])

    def test_a_pdf_that_cannot_be_opened_is_refused(self):
        self.assertEqual(self.refused(b"%PDF-1.4\nthis is not a pdf"), 400)
        self.assertEqual(self.refused(pdf_of((400, 100))[:200]), 400)


class TheNewPdf(unittest.TestCase):
    def build(self, raw, dpi=72):
        with redaction.open_pages(raw, dpi, 20, 50_000_000) as (_, pages):
            return redaction.merge([redaction.page_pdf(picture, dpi) for picture in pages])

    def test_it_keeps_the_pages_and_their_size_on_paper(self):
        rebuilt = pypdfium2.PdfDocument(self.build(pdf_of((400, 100), (300, 300)), dpi=144))
        self.assertEqual([page.get_size() for page in rebuilt], [(400.0, 100.0), (300.0, 300.0)])

    def test_nothing_of_the_original_travels_with_it(self):
        original = text_pdf()
        source = pypdfium2.PdfDocument(original)
        self.assertIn(SECRET, source[0].get_textpage().get_text_range())  # the premise: there is a text layer
        self.assertEqual(source.get_metadata_dict()["Title"], "Confidential Title X")

        rebuilt = self.build(original)
        document = pypdfium2.PdfDocument(rebuilt)
        self.assertEqual(document[0].get_textpage().get_text_range(), "")
        self.assertNotEqual(document.get_metadata_dict()["Title"], "Confidential Title X")
        for needle in (SECRET.encode(), b"Confidential Title", b"Jane Author", b"Original Producer"):
            self.assertNotIn(needle, rebuilt)

    def test_the_pages_are_pictures_only(self):
        document = pypdfium2.PdfDocument(self.build(pdf_of((400, 100))))
        kinds = {obj.type for obj in document[0].get_objects()}
        self.assertEqual(kinds, {pypdfium2.raw.FPDF_PAGEOBJ_IMAGE})


class TheJob(unittest.TestCase):
    def setUp(self):
        self.ocr = FakeOcr(page(line(f"ID:{SECRET} ok")))
        self.addCleanup(self.ocr.close)
        for patcher in (mock.patch.object(jobs, "OCR_URL", self.ocr.url), mock.patch.object(jobs, "PDF_DPI", 72),
                        mock.patch.object(jobs, "NAME_MODEL", False)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def job(self, raw, dry_run=False, dpi=0, ocr_model="pp-ocr", **options):
        return jobs.Job(uri(raw), ocr_model, redaction.Options(**options), dry_run, dpi)

    def test_every_page_is_read_painted_and_put_back_in_order(self):
        result = jobs.run(self.job(pdf_of((400, 100), (400, 100))))
        self.assertEqual(len(self.ocr.asked), 2)  # one reading per page
        self.assertEqual([f.get("page") for f in result["findings"]], [1, 2])
        self.assertEqual(result["counts"], {"tw_id": 2})
        self.assertEqual((result["image"], result["width"], result["height"], result["dpi"]), (None, None, None, 72))
        self.assertEqual(result["pages"], [{"page": n, "width": 400, "height": 100, "review": 0, "truncated": False,
                                            "name_model": False} for n in (1, 2)])
        self.assertTrue(uri_of(result["pdf"]).startswith("data:application/pdf;base64,"))
        painted = pictures(base64.b64decode(uri_of(result["pdf"]).partition(",")[2]))
        self.assertEqual(len(painted), 2)
        for picture in painted:
            self.assertEqual(picture.size, (400, 100))
            self.assertEqual(picture.getpixel((60, 25)), (0, 0, 0))
            self.assertEqual(picture.getpixel((350, 25)), (255, 255, 255))

    def test_findings_carry_no_values(self):
        self.ocr.reading = page(line(f"Secret {SECRET}"), width=300, height=100)
        result = jobs.run(self.job(text_pdf(), entities=("tw_id",)))
        self.assertNotIn(SECRET, json.dumps({key: value for key, value in result.items() if key != "pdf"}))

    def test_a_dry_run_finds_without_building_a_pdf(self):
        result = jobs.run(self.job(pdf_of((400, 100), (400, 100)), dry_run=True))
        self.assertIsNone(result["pdf"])
        self.assertEqual((result["counts"], len(result["pages"] or [])), ({"tw_id": 2}, 2))

    def test_a_pdf_with_a_text_layer_comes_back_without_it(self):
        self.ocr.reading = page(line(f"Secret {SECRET}"), width=300, height=100)
        result = jobs.run(self.job(text_pdf()))
        rebuilt = base64.b64decode(uri_of(result["pdf"]).partition(",")[2])
        self.assertEqual(pypdfium2.PdfDocument(rebuilt)[0].get_textpage().get_text_range(), "")
        self.assertNotIn(b"Confidential Title", rebuilt)

    def test_the_resolution_is_asked_for_and_reported(self):
        self.ocr.reading = page(line(f"ID:{SECRET}"), width=800, height=200)
        result = jobs.run(self.job(pdf_of((400, 100)), dpi=144))
        pages = result["pages"]
        assert pages is not None
        self.assertEqual((result["dpi"], pages[0]["width"]), (144, 800))
        rebuilt = pypdfium2.PdfDocument(base64.b64decode(uri_of(result["pdf"]).partition(",")[2]))
        self.assertEqual(rebuilt[0].get_size(), (400.0, 100.0))  # the page is as large on paper as it was

    def test_the_options_that_make_the_reading_apply_to_every_page(self):
        jobs.run(self.job(pdf_of((400, 100), (400, 100)), visual=("seal",)))
        self.assertEqual([(a["task"], a.get("char_boxes")) for a in self.ocr.asked], [("json", True)] * 2)

    def test_a_page_the_reading_does_not_fit_stops_the_whole_document(self):
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job(pdf_of((400, 100), (300, 300))))  # the reading is of 400 x 100
        self.assertEqual(caught.exception.status, 502)

    def test_a_pdf_that_is_refused_is_refused_before_anything_is_read(self):
        with mock.patch.object(jobs, "MAX_PAGES", 1), self.assertRaises(Rejected) as caught:
            jobs.run(self.job(pdf_of((400, 100), (400, 100))))
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job(b"%PDF-1.4\nnot a pdf"))
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(self.ocr.asked, [])

    def test_a_pdf_is_known_by_its_content_whatever_the_media_type_says(self):
        job = jobs.Job("data:image/png;base64," + base64.b64encode(pdf_of((400, 100))).decode(), "pp-ocr",
                       redaction.Options(), False)
        self.assertIsNotNone(jobs.run(job)["pdf"])

    def test_the_ocr_service_failing_midway_gives_no_pdf(self):
        self.ocr.status = 503
        with self.assertRaises(Rejected) as caught:
            jobs.run(self.job(pdf_of((400, 100)), ocr_model="pp-ocr"))
        self.assertEqual(caught.exception.status, 503)


class TheRequest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ocr = FakeOcr(page(line(f"ID:{SECRET} ok")))
        self.addCleanup(self.ocr.close)
        for patcher in (mock.patch.object(jobs, "OCR_URL", self.ocr.url), mock.patch.object(jobs, "PDF_DPI", 72),
                        mock.patch.dict(worker.state, {"lane": Lane(2, 2), "pool": Inline()})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def body(self, raw, **fields):
        return Asked(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri(raw)}}]}],
                     **fields)

    async def test_a_pdf_goes_in_the_place_of_an_image_and_comes_out_as_one(self):
        reply = await chat(self.body(pdf_of((400, 100))))
        result = json.loads(reply["choices"][0]["message"]["content"])
        self.assertEqual((result["counts"], result["image"] is None, result["pdf"] is not None),
                         ({"tw_id": 1}, True, True))

    async def test_the_resolution_has_limits(self):
        for dpi in (71, 301):
            with self.assertRaises(HTTPException) as caught:
                worker.plan_of(request_of(dpi=dpi))
            self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(worker.plan_of(request_of(dpi=300)).dpi, 300)
        self.assertEqual(worker.plan_of(request_of()).dpi, 0)

    async def test_a_refused_pdf_reaches_the_caller_with_its_status(self):
        with mock.patch.object(jobs, "MAX_PAGES", 1):
            with self.assertRaises(Rejected) as caught:
                await chat(self.body(pdf_of((400, 100), (400, 100))))
        self.assertEqual(caught.exception.status, 413)


if __name__ == "__main__":
    unittest.main()
