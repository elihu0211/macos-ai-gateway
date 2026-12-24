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
    def reader(self):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "inference.yml").write_text(
                "PostProcess: {thresh: 0.3, box_thresh: 0.6, unclip_ratio: 0}", encoding="utf-8")
            with mock.patch.object(detector, "cpu_session"):
                return detector.TextDetector(pathlib.Path(folder), Options(2048, None, None, None), 1)

    def look(self, *maps):
        """-> (the boxes around the lines found, the sizes of the pages the model was given)"""
        reader = self.reader()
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

    def test_the_page_asked_about_last_is_not_looked_at_again(self):
        reader, other = self.reader(), PAGE.copy()
        other[0, 0] = 0  # one pixel is another page
        with mock.patch.object(reader, "probability_map", return_value=level(HEADING, *ROWS)) as looked:
            first = reader(PAGE)
            first[0][:] = 0  # what a caller does with its answer stays its own
            again = reader(PAGE.copy())
            self.assertEqual(looked.call_count, 1)
            self.assertLines(sorted([*p.min(0).tolist(), *p.max(0).tolist()] for p in again), [HEADING, *ROWS])
            reader(other)
            self.assertEqual(looked.call_count, 2)
            reader(PAGE)  # only the last page is remembered
            self.assertEqual(looked.call_count, 3)

    def test_the_same_pixels_in_another_shape_are_another_page(self):
        reader = self.reader()
        with mock.patch.object(reader, "probability_map", side_effect=lambda pixels: np.zeros(pixels.shape[:2], np.float32)) as looked:
            reader(np.zeros((64, 128, 3), np.uint8))
            reader(np.zeros((128, 64, 3), np.uint8))
        self.assertEqual(looked.call_count, 2)


class Closer(unittest.TestCase):
    """A page larger than the detector takes at once: looked at reduced, or, where asked, larger and in pieces."""

    def looked(self, reader, *pages):
        """-> the sizes the model was given, a look at a time"""
        empty = lambda pixels: np.zeros(pixels.shape[:2], np.float32)  # noqa: E731
        with mock.patch.object(reader, "probability_map", side_effect=empty) as asked:
            for page, look in pages:
                reader(page, look)
        return [call.args[0].shape[:2] for call in asked.call_args_list]

    def test_a_large_page_is_reduced_to_what_the_detector_takes(self):
        self.assertEqual((detector.reduction((1024, 4096, 3), 2048), detector.reduction((640, 960, 3), 2048)), (0.5, 1.0))
        self.assertEqual(self.looked(Detector().reader(), (np.zeros((1024, 4096, 3), np.uint8), None)), [(512, 2048)])

    def test_asked_to_it_looks_closer_and_never_closer_than_the_page_is_large(self):
        wide = np.zeros((1024, 4096, 3), np.uint8)
        self.assertEqual(self.looked(Detector().reader(), (wide, 0.75)), [(768, 3072)])
        self.assertEqual(self.looked(Detector().reader(), (wide, 3.0)), [(1024, 4096)])

    def test_a_closer_look_is_another_look_and_the_same_look_is_remembered(self):
        wide = np.zeros((1024, 4096, 3), np.uint8)
        self.assertEqual(self.looked(Detector().reader(), (wide, None), (wide, 1.0), (wide, 1.0), (wide, 2.0)),
                         [(512, 2048), (1024, 4096)])
        self.assertEqual(self.looked(Detector().reader(), (PAGE, None), (PAGE, 1.0)), [(640, 960)])  # in full already

    def test_what_the_model_cannot_take_at_once_it_is_given_in_pieces(self):
        reader = Detector().reader()
        pixels = np.random.default_rng(0).random((1024, 4096, 3), np.float32)
        given = []

        def looked_at(part):
            given.append(part.shape[:2])
            return part[:, :, 0].copy()  # a map that shows where on the page each of its pixels came from

        with mock.patch.object(reader, "looked_at", side_effect=looked_at):
            np.testing.assert_array_equal(reader.probability_map(pixels), pixels[:, :, 0])
            self.assertEqual(len(given), 3)
            self.assertTrue(all(max(shape) <= 2048 and not shape[0] % 32 and not shape[1] % 32 for shape in given))
            reader.probability_map(pixels[:, :2048])
            self.assertEqual(given[3:], [(1024, 2048)])  # as large as the detector takes: at once, as ever

    def test_the_pieces_cover_the_side_and_what_is_kept_of_each_lies_away_from_its_cut_edges(self):
        self.assertEqual(detector.pieces(2048, 2048), [(0, 2048, 0, 2048)])
        for length in (2080, 3072, 4000, 4096, 6400, 16000):
            found = detector.pieces(length, 2048)
            self.assertEqual((found[0][0], found[0][2], found[-1][1], found[-1][3]), (0, 0, length, length))
            for start, end, first, last in found:
                self.assertTrue(end - start <= 2048 and not start % 32 and not end % 32, (length, found))
                self.assertTrue(first == 0 or first - start >= 32, (length, found))
                self.assertTrue(last == length or end - last >= 32, (length, found))
            self.assertEqual([piece[2] for piece in found[1:]], [piece[3] for piece in found[:-1]])  # no gap


class Normalised(unittest.TestCase):
    def test_the_table_gives_what_the_formula_gives_to_the_last_bit(self):
        levels = np.arange(256, dtype=np.uint8)
        image = np.stack([np.roll(levels, shift) for shift in (0, 85, 170)], -1).reshape(16, 16, 3)  # RGB, every level
        as_before = (image[:, :, ::-1].astype(np.float32) / 255 - detector.MEAN) / detector.STD
        np.testing.assert_array_equal(detector.cv2.LUT(image, detector.LEVELS)[:, :, ::-1], as_before)

    def test_the_model_is_given_the_page_as_bgr(self):
        reader = Detector().reader()
        page = np.zeros((64, 64, 3), np.uint8)
        page[:, :, 0] = 255  # red
        with mock.patch.object(reader, "probability_map", return_value=np.zeros((64, 64), np.float32)) as looked:
            reader(page)
        given = looked.call_args.args[0]
        np.testing.assert_allclose(given[0, 0], (np.array([0, 0, 1], np.float32) - detector.MEAN) / detector.STD)


if __name__ == "__main__":
    unittest.main()
