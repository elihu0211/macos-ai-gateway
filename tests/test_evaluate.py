"""evaluate.py --quality: what is printed of pages and their quality. Numbers only."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from evaluate import quality_summary  # noqa: E402
from pipeline import quality  # noqa: E402


def found(score=1.0, defects=(), **measures):
    return {"score": score, "defects": list(defects), "text_height": 30.0, "blur": 0.0, "contrast": 0.8,
            "brightness": 0.9, "noise": 0.01, "cut_off": 0.0, **measures}


class Summary(unittest.TestCase):
    def test_pages_are_counted_by_defect_with_the_errors_of_each_group(self):
        pages = [(found(), 5, 100), (found(), 15, 100), (found(0.2, ["blurry"], blur=0.1), 60, 100),
                 (found(0.0, ["blurry", "text_too_small"], blur=0.2, text_height=8.0), 90, 100), (None, 50, 50)]
        out = quality_summary(pages, quality.limits_for("pp-ocr"))
        table = {line[:20].strip(): line[20:].split() for line in out[1:out.index("")]}
        self.assertEqual(table, {"all": ["5", "48.89%"], "no defect named": ["2", "10.00%"], "blurry": ["2", "75.00%"],
                                 "text_too_small": ["1", "90.00%"], "nothing found on it": ["1", "100.00%"]})

    def test_every_measure_is_shown_between_its_limits(self):
        pages = [(found(text_height=height), 0, 10) for height in (10.0, 30.0, 50.0)]
        out = quality_summary(pages, quality.limits_for("pp-ocr"))
        measures = {line.split()[0]: line.split()[1:] for line in out[out.index("") + 2:]}
        self.assertEqual(set(measures), set(quality.DEFECTS))
        self.assertEqual(measures["text_height"], ["10.000", "30.000", "50.000", "12.000", "9.000"])

    def test_a_group_with_no_page_in_it_is_left_out_and_a_measure_no_page_has_too(self):
        out = quality_summary([(found(blur=None), 1, 10)], quality.limits_for("pp-ocr"))
        self.assertEqual([line[:20].strip() for line in out[1:out.index("")]], ["all", "no defect named"])
        self.assertNotIn("blur", [line.split()[0] for line in out[out.index("") + 2:]])

    def test_read_as_they_came_the_pages_are_shown_against_the_limits_for_that(self):
        out = quality_summary([(found(), 0, 10)], quality.limits_for("pp-ocr", spread=False))
        contrast = next(line.split() for line in out if line.startswith("contrast"))
        self.assertEqual(contrast[4:], ["0.280", "0.150"])


if __name__ == "__main__":
    unittest.main()
