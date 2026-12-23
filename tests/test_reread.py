"""The vote over several readings of a doubtful line."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.reread import reread, settle  # noqa: E402
from recognizers.base import LineRead  # noqa: E402


def line(text, *confidences):
    return LineRead(text, confidences or (0.9,) * len(text))


class Settle(unittest.TestCase):
    first = line("王小日明", 0.9, 0.9, 0.5, 0.8)

    def test_the_reading_that_comes_up_most_often_is_taken_and_stays_doubtful(self):
        out = settle(self.first, [line("王小明", 0.99, 0.97, 0.98), line("王小明", 0.9, 0.9, 0.8), line("王小旭")])
        self.assertEqual((out.text, out.confidences), ("王小明", (0.99, 0.5, 0.98)))

    def test_one_other_reading_does_not_replace_the_first(self):
        self.assertIs(settle(self.first, [line("王小明"), line("王小旭"), line("王")]), self.first)

    def test_the_first_stays_when_it_comes_up_most_often(self):
        self.assertIs(settle(self.first, [line("王小日明"), line("王小日明"), line("王小明")]), self.first)

    def test_nothing_read(self):
        self.assertIs(settle(self.first, [LineRead(), LineRead(), LineRead()]), self.first)


class Reread(unittest.TestCase):
    def test_only_the_doubtful_lines_asked_for_are_read_again(self):
        crops = [np.full((50, width, 3), 255, np.uint8) for width in (200, 300, 100, 80)]
        asked = []

        def read(images):
            asked.extend(image.shape[1] for image in images)
            return [line("王小明")] * len(images)

        readings = [line("地址", 0.9, 0.9), line("王小日明", 0.9, 0.9, 0.5, 0.8), line("一", 0.2), line("王小日明", 0.1, 0.9, 0.5, 0.8)]
        out = reread(crops, readings, [0, 1, 2], read)
        self.assertEqual([reading.text for reading in out], ["地址", "王小明", "一", "王小日明"])
        self.assertEqual(asked, [270, 240, 300])

    def test_without_a_doubtful_line_nothing_is_read(self):
        readings = [line("地址")]
        self.assertEqual(reread([np.zeros((9, 9, 3), np.uint8)], readings, [0], self.fail), readings)


if __name__ == "__main__":
    unittest.main()
