"""What a page is like to read from, in the result of a reading and in document.v1, and the page a reader is given.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import io
import json
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import jobs  # noqa: E402
import mistral  # noqa: E402
from aigw import document  # noqa: E402
from test_document_format import SCHEMA, check  # noqa: E402

LINE = {"text": "甲", "confidence": 0.9, "bbox": [300, 400, 1900, 440]}


def scan(paper, ink):
    """A page with one line on it, in these two levels, as the bytes of a PNG file."""
    pixels = np.full((1200, 2200, 3), paper, np.uint8)
    pixels[400:440, 300:1900:8] = ink  # strokes
    out = io.BytesIO()
    Image.fromarray(pixels).save(out, "PNG", compress_level=1)
    return out.getvalue()


class Engine:
    """Stands in for the pipeline: finds the one line and remembers the page it was given."""

    def read_single(self, pixels, options):
        self.given = pixels
        return {"text": LINE["text"], "lines": [dict(LINE)], "model_versions": {}}

    def first_pass(self, pixels, options):
        return self.read_single(pixels, options), []


class Read(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        patcher = mock.patch.dict(jobs.loaded, {"engine": self.engine})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_page_is_graded_as_it_came_and_read_with_its_levels_spread_out(self):
        size, result = jobs.pp_ocr(scan(250, 238))
        self.assertEqual(size, (2200, 1200))
        self.assertEqual((int(self.engine.given.min()), int(self.engine.given.max())), (0, 255))
        quality = result["quality"]
        self.assertAlmostEqual(quality["contrast"], 12 / 255, places=2)  # what came, not what was read
        self.assertEqual((quality["defects"], quality["text_height"]), (["faint"], 40.0))
        self.assertLess(quality["score"], 0.5)

    def test_an_ordinary_page_is_read_as_it_came(self):
        _, result = jobs.pp_ocr(scan(250, 20))
        self.assertEqual((int(self.engine.given.min()), int(self.engine.given.max())), (20, 250))
        self.assertEqual((result["quality"]["score"], result["quality"]["defects"]), (1.0, []))

    def test_the_setting_turns_the_spreading_off_and_the_page_is_graded_as_one_read_as_it_came(self):
        options = SimpleNamespace(preprocess=SimpleNamespace(full_range=False))
        with mock.patch.object(jobs, "config", options):
            _, result = jobs.pp_ocr(scan(250, 215))
        self.assertEqual(int(self.engine.given.min()), 215)
        self.assertEqual(result["quality"]["defects"], ["faint"])  # 35 levels: enough only when they are spread
        self.assertEqual(jobs.pp_ocr(scan(250, 215))[1]["quality"]["defects"], [])

    def test_the_first_half_of_hybrid_ocr_grades_the_page_too(self):
        _, result, crops = jobs.first_pass(scan(250, 20))
        self.assertEqual((result["quality"]["score"], crops), (1.0, []))

    def test_apple_vision_reads_a_faded_page_spread_out_too_and_is_graded_by_its_own_limits(self):
        given = []

        def lines(image):
            given.append(np.asarray(image))
            return [dict(LINE, bbox=[300, 400, 1900, 418])]  # 18 pixels high: enough for pp-ocr, not for Apple Vision

        with (mock.patch.object(jobs.vision, "vision_lines", lines),
              mock.patch.object(jobs.vision, "version", lambda: "1")):
            size, result = jobs.apple_vision(scan(250, 215))
            _, plain = jobs.apple_vision(scan(250, 20))
        self.assertEqual((size, int(given[0].min()), int(given[0].max())), ((2200, 1200), 0, 255))
        self.assertEqual((int(given[1].min()), int(given[1].max())), (20, 250))
        self.assertAlmostEqual(result["quality"]["contrast"], 35 / 255, places=2)
        self.assertEqual((result["quality"]["defects"], plain["quality"]["defects"]), (["text_too_small"],) * 2)
        self.assertEqual(result["model_versions"], {"apple_vision": "1"})

    def test_the_process_that_answers_does_not_load_opencv(self):
        """The reading processes need it; in the one that takes the requests it would only take memory."""
        code = "import sys, jobs; print('cv2' in sys.modules)"
        import subprocess

        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                             cwd=ROOT / "services" / "ocr", env={"PYTHONPATH": ":".join(sys.path[:3]), "PATH": ""})
        self.assertEqual(out.stdout.strip(), "False")


class Format(unittest.TestCase):
    QUALITY = {"score": 0.4, "defects": ["blurry"], "text_height": 31.0, "blur": 0.08, "contrast": 0.6,
               "brightness": 0.9, "noise": 0.01, "cut_off": 0.0}
    READ = {"width": 2200, "height": 1200, "text": "甲", "engine": "pp-ocr", "lines": [LINE]}

    def test_a_page_of_a_document_says_what_it_was_like_to_read_from(self):
        out = document.ocr([{**self.READ, "quality": self.QUALITY}], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual(out["pages"][0]["quality"], self.QUALITY)

    def test_a_page_without_lines_is_graded_as_a_whole_or_not_at_all(self):
        whole = {**self.QUALITY, "text_height": None, "blur": None, "cut_off": None, "defects": ["dark"]}
        for quality in (whole, None):
            out = document.ocr([{**self.READ, "lines": [], "text": "", "quality": quality}], "image/png", b"x", "text")
            check(out, SCHEMA)
            self.assertEqual(out["pages"][0]["quality"], quality)

    def test_an_engine_that_does_not_grade_and_a_page_that_failed_have_none(self):
        out = document.ocr([self.READ], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertIsNone(out["pages"][0]["quality"])
        job = {"id": "doc_1", "status": "failed", "model": "pp-ocr", "task": "text", "media_type": "application/pdf",
               "sha256": "00", "pages": 2}
        rows = [{"number": 1, "status": "completed", "error": None,
                 "result": json.dumps({**self.READ, "quality": self.QUALITY})},
                {"number": 2, "status": "failed", "result": None, "error": "not read"}]
        out = document.of_job(job, rows)
        check(out, SCHEMA)
        self.assertEqual([page["quality"] for page in out["pages"]], [self.QUALITY, None])

    def test_the_answer_in_the_format_of_mistral_keeps_it(self):
        out = document.ocr([{**self.READ, "quality": self.QUALITY}], "image/png", b"x", "text")
        self.assertEqual(mistral.answer(out, 200, 1, [])["pages"][0]["quality"], self.QUALITY)


if __name__ == "__main__":
    unittest.main()
