"""Lines as close as their characters: when the page is looked at again, and what is taken from which look."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from config import Detector as Options  # noqa: E402
from pipeline import detector  # noqa: E402

PAGE = np.full((640, 960, 3), 255, np.uint8)
PRESSED, HARDER = detector.SQUEEZE


def level(*lines, squeeze=1.0, sure=0.9):
    """(x0, y0, x1, y1) in page coordinates -> the map of a page pressed together from the sides."""
    found = np.zeros((640, round(960 * squeeze)), np.float32)
    for x0, y0, x1, y1 in lines:
        found[y0:y1, round(x0 * squeeze):round(x1 * squeeze)] = sure
    return found


ROWS = [(300, 100 + 24 * n, 800, 112 + 24 * n) for n in range(10)]
COLUMNS = [(300 + 24 * n, 100, 312 + 24 * n, 328) for n in range(21)]
HEADING, NOTE = (100, 20, 500, 40), (40, 100, 200, 112)  # with space around them


class Detector(unittest.TestCase):
    def look(self, *maps):
        """-> (the boxes around the lines found, the sizes of the pages the model was given)"""
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "inference.yml").write_text(
                "PostProcess: {thresh: 0.3, box_thresh: 0.6, unclip_ratio: 0}", encoding="utf-8")
            with mock.patch.object(detector, "cpu_session"):
                reader = detector.TextDetector(pathlib.Path(folder), Options(2048, None, None, None), 1)
        given = []

        def probability_map(pixels):
            given.append(pixels.shape[1::-1])
            return maps[len(given) - 1]

        with mock.patch.object(reader, "probability_map", side_effect=probability_map):
            polygons = reader(PAGE)
        return sorted([*map(round, p.min(0).tolist()), *map(round, p.max(0).tolist())] for p in polygons), given

    def assertLines(self, found, expected):
        self.assertEqual(len(found), len(expected), found)
        for box, line in zip(found, sorted(map(list, expected))):
            np.testing.assert_allclose(box, line, atol=4)

    def test_a_page_with_its_lines_apart_is_looked_at_once(self):
        found, given = self.look(level(HEADING, *ROWS))
        self.assertLines(found, [HEADING, *ROWS])
        self.assertEqual(given, [(960, 640)])

    def test_rows_grown_together_with_columns_are_taken_from_the_page_pressed_from_the_sides(self):
        found, given = self.look(level(HEADING, *ROWS, *COLUMNS), level(HEADING, *ROWS, squeeze=PRESSED))
        self.assertLines(found, [HEADING, *ROWS])
        self.assertEqual(given, [(960, 640), (480, 640)])

    def test_rows_that_faint_strokes_still_join_are_parted(self):
        second = level(*COLUMNS[:2], squeeze=PRESSED, sure=0.5)
        found, given = self.look(level(*ROWS, *COLUMNS), np.maximum(second, level(*ROWS, squeeze=PRESSED)))
        self.assertLines(found, ROWS)
        self.assertEqual(len(given), 2)

    def test_a_line_that_stands_apart_keeps_its_first_box(self):
        moved = tuple(v + 8 for v in NOTE)
        found, _ = self.look(level(NOTE, *ROWS, *COLUMNS), level(moved, *ROWS, squeeze=PRESSED))
        self.assertLines(found, [NOTE, *ROWS])

    def test_a_column_beside_the_tangle_that_the_rows_run_through_goes_with_it(self):
        beside = (808, 100, 820, 328)
        rows = [(x0, y0, 820, y1) for x0, y0, _, y1 in ROWS]
        found, _ = self.look(level(beside, *ROWS, *COLUMNS), level(*rows, squeeze=PRESSED))
        self.assertLines(found, rows)

    def test_a_tangle_too_unsure_to_be_a_line_is_looked_at_too(self):
        found, _ = self.look(level(*ROWS, *COLUMNS, sure=0.5), level(*ROWS, squeeze=PRESSED))
        self.assertLines(found, ROWS)

    def test_the_first_look_stands_when_no_other_is_better(self):
        first, nothing = level(HEADING, *ROWS, *COLUMNS), level()
        found, given = self.look(first, *(level(HEADING, *ROWS, *COLUMNS, squeeze=s) for s in detector.SQUEEZE))
        self.assertEqual(found, self.look(first, nothing, nothing)[0])
        self.assertLines(found, [HEADING, (300, 100, 800, 328)])
        self.assertEqual(len(given), 3)

    def test_what_is_still_tangled_is_pressed_harder(self):
        low = [(x0, y0 + 300, x1, y1 + 300) for x0, y0, x1, y1 in ROWS]
        upright = [(x0, y0 + 300, x1, y1 + 300) for x0, y0, x1, y1 in COLUMNS]
        moved = [(x0, y0 + 6, x1, y1 + 6) for x0, y0, x1, y1 in ROWS]
        found, given = self.look(level(*ROWS, *COLUMNS, *low, *upright), level(*ROWS, *low, *upright, squeeze=PRESSED),
                                 level(*moved, *low, squeeze=HARDER))
        self.assertLines(found, ROWS + low)  # the upper rows from the second look, the lower ones from the third
        self.assertEqual(given, [(960, 640), (480, 640), (384, 640)])

    def test_among_columns_the_page_is_pressed_from_above(self):
        apart = [(60 + 60 * n, 60, 80 + 60 * n, 600) for n in range(3)]
        squeezed = np.zeros((round(640 * PRESSED), 960), np.float32)
        for x0, y0, x1, y1 in apart + COLUMNS:
            squeezed[round(y0 * PRESSED):round(y1 * PRESSED), x0:x1] = 0.9
        found, given = self.look(level(*apart, *ROWS, *COLUMNS), squeezed)
        self.assertEqual(given, [(960, 640), (960, 320)])
        self.assertLines(found, apart + COLUMNS)

    def test_a_line_that_bends_and_a_box_that_is_filled_are_no_tangle(self):
        bent = level((600, 300, 900, 500))
        for x in range(100, 500):
            y = 200 + round(12 * np.sin((x - 100) / 400 * np.pi))
            bent[y:y + 14, x] = 0.9
        self.assertEqual(self.look(bent)[1], [(960, 640)])


if __name__ == "__main__":
    unittest.main()
