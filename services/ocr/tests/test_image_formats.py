"""Which image formats the OCR service opens: those scans come in, and none of Pillow's other parsers."""
import base64
import io
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from PIL import Image  # noqa: E402

import vision  # noqa: E402
from aigw.images import FORMATS  # noqa: E402
from aigw.queueing import Rejected  # noqa: E402
from documents import render  # noqa: E402

EPS = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\nshowpage\n%%EOF\n"


def saved(format):
    out = io.BytesIO()
    Image.new("RGB", (20, 10), "white").save(out, format)
    return out.getvalue()


def opened(raw):
    with vision.open_image("data:image/png;base64," + base64.b64encode(raw).decode()) as image:
        return image.size


class ImageFormats(unittest.TestCase):
    def test_scans_and_photos_are_read(self):
        for format in (*FORMATS, "MPO"):  # MPO: the JPEG with a second picture in it that phones write
            self.assertEqual(opened(saved(format)), (20, 10), format)

    def test_other_formats_are_refused_and_the_answer_names_those_that_are_read(self):
        for raw in (saved("GIF"), saved("PPM"), EPS, b"not an image"):
            with self.assertRaises(Rejected) as caught:
                opened(raw)
            self.assertEqual(caught.exception.status, 400)
            self.assertIn("PNG, JPEG, TIFF, WebP, BMP or HEIC", caught.exception.message)

    def test_heic_media_type_is_recognized(self):
        from aigw.images import media_type

        self.assertEqual(media_type(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00"), "image/heic")
        self.assertEqual(media_type(b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00"), "image/heic")

    def test_what_is_not_base64_is_refused(self):
        for payload in ("AAA", "A*A=", "\u00e9"):  # Python has another exception for text that is not ASCII
            with self.assertRaises(Rejected, msg=payload) as caught, vision.open_image(f"data:image/png;base64,{payload}"):
                pass
            self.assertEqual(caught.exception.status, 400)

    def test_a_stored_document_is_not_opened_as_another_format_either(self):
        with tempfile.NamedTemporaryFile() as file:
            file.write(saved("GIF"))
            file.flush()
            with self.assertRaises(Rejected) as caught:
                render.count_pages(file.name, "image/tiff")
            self.assertEqual(caught.exception.status, 400)
            with self.assertRaises(Rejected) as caught:
                render.render(render.PageRef(file.name, "image/png", 1, 200), 50_000_000)
            self.assertEqual(caught.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
