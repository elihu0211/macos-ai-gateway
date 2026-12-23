"""Rows or columns, where the characters stand as close one way as the other: the words decide."""
import pathlib
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import load_config  # noqa: E402
from pipeline import direction  # noqa: E402
from pipeline.arbiter import Arbitrator, load_common_characters  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from pipeline.preprocessor import PreparedPage  # noqa: E402
from recognizers.base import LineRead  # noqa: E402

TEXT = ["本市建築管理辦法", "規定申請人應檢附", "土地使用同意證明", "並經主管機關審查", "核准後始得開工。"]
LEFT, TOP, SIZE = 100, 50, 20


def across(text):
    """The same characters, read the other way."""
    return ["".join(line[i] for line in text) for i in range(len(text[0]))]


def lines(text, vertical, step=(24, 22), at=(LEFT, TOP)):
    """What the engine has of a text: polygons, whether they are columns, readings. step: right and down the page."""
    polygons, reads = [], []
    for number, line in enumerate(text):
        x0, y0 = (at[0] + number * step[0], at[1]) if vertical else (at[0], at[1] + number * step[1])
        x1, y1 = (x0 + SIZE, y0 + len(line) * step[1]) if vertical else (x0 + len(line) * step[0], y0 + SIZE)
        polygons.append(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32))
        places = tuple((i / len(line), (i + 1) / len(line)) for i in range(len(line)))
        reads.append(LineRead(line, (0.9,) * len(line), places))
    return polygons, [vertical] * len(text), reads


def page(*texts):
    """Several of those on one page."""
    return ([polygon for polygons, _, _ in texts for polygon in polygons],
            [way for _, vertical, _ in texts for way in vertical], [read for _, _, reads in texts for read in reads])


def boxes(polygons):
    return sorted([*map(round, p.min(0).tolist()), *map(round, p.max(0).tolist())] for p in polygons)


class Direction(unittest.TestCase):
    def assertBoxes(self, found, expected):
        self.assertEqual(len(found), len(expected), boxes(found))
        np.testing.assert_allclose(boxes(found), boxes(expected), atol=6)

    def test_words_are_found_along_a_line_and_not_across(self):
        self.assertGreater(np.mean([direction.in_words(line).mean() for line in TEXT]), 0.7)
        self.assertLess(np.mean([direction.in_words(line).mean() for line in across(TEXT)]), 0.3)
        self.assertEqual(direction.in_words("2026-12-23 OCR").sum(), 0)
        self.assertEqual(direction.in_words("𠮷申請，").tolist(), [False, True, True, False])

    def test_rows_that_were_read_as_columns_are_cut_as_rows(self):
        turned = direction.set_right(*lines(across(TEXT), True))
        self.assertEqual(turned.dropped, list(range(8)))
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0])

    def test_columns_that_were_read_as_rows_are_cut_as_columns(self):
        turned = direction.set_right(*lines(across(TEXT), False))
        self.assertEqual(turned.dropped, list(range(8)))
        self.assertBoxes(turned.polygons, lines(TEXT, True)[0])

    def test_lines_that_run_along_their_words_stay(self):
        for vertical in (False, True):
            self.assertEqual(direction.set_right(*lines(TEXT, vertical)), direction.Turned([], []))

    def test_only_the_rows_that_columns_run_through_are_cut_again(self):
        first = lines(TEXT[:2], False)
        left = lines([line[:5] for line in TEXT[2:]], False, at=(LEFT, TOP + 44))
        right = lines(across([line[5:] for line in TEXT[2:]]), True, at=(LEFT + 5 * 24, TOP + 44))
        turned = direction.set_right(*page(first, left, right))
        self.assertEqual(turned.dropped, list(range(2, 8)))
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0][2:])

    def test_a_character_that_was_not_read_does_not_part_a_row(self):
        polygons, vertical, reads = lines(across(TEXT), True)
        reads[3] = LineRead()
        turned = direction.set_right(polygons, vertical, reads)
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0])

    def test_a_column_with_characters_missing_belongs_to_the_others(self):
        polygons, vertical, reads = lines(across(TEXT), True)
        full = reads[4]
        reads[4] = LineRead(full.text[::2], full.confidences[::2], full.spans[::2])
        turned = direction.set_right(polygons, vertical, reads)
        self.assertEqual(turned.dropped, list(range(8)))
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0])

    def test_a_column_without_words_changes_nothing_in_the_rows_beside_it(self):
        column = lines(["1070四"], True, at=(LEFT - 24, TOP))
        self.assertEqual(direction.set_right(*page(column, lines(TEXT, False))),
                         direction.Turned([], []))

    def test_a_column_found_in_pieces_is_cut_as_one(self):
        first, rest = lines(TEXT[:1], True), lines(TEXT[1:], True, at=(LEFT + 24, TOP))
        pieces = [lines([part], True, at=(LEFT, TOP + 22 * start)) for part, start in (("本", 0), ("市建", 1), ("築管理辦法", 3))]
        turned = direction.set_right(*page(*pieces, rest))
        self.assertEqual(turned.dropped, [0, 1, 2])
        self.assertBoxes(turned.polygons, first[0])

    def test_cells_beside_each_other_stay_apart(self):
        cells = [lines([cell], False, at=(LEFT + 24 * at, TOP + 110)) for at, cell in enumerate("有無有無")]
        self.assertEqual(direction.set_right(*page(lines(TEXT, False), *cells)),
                         direction.Turned([], []))

    def test_the_cell_beside_it_is_not_joined_to_one_that_is_set_right(self):
        """The head of a table, its right cell read as columns."""
        left = lines(["已完成或未", "完成之說明"], False)
        right = (LEFT + 5 * 24 + 12, TOP)
        turned = direction.set_right(*page(left, lines(across(["因應改進", "善後措施"]), True, at=right)))
        self.assertEqual(turned.dropped, [2, 3, 4, 5])
        self.assertBoxes(turned.polygons, lines(["因應改進", "善後措施"], False, at=right)[0])

    def test_a_line_goes_on_after_a_character_that_was_not_read(self):
        """Half of the page read as rows, one of them without its last character, the other half as columns."""
        left = lines([line[:3 if number == 2 else 4] for number, line in enumerate(TEXT)], False)
        right = lines(across([line[4:] for line in TEXT]), True, at=(LEFT + 4 * 24, TOP))
        turned = direction.set_right(*page(left, right))
        self.assertEqual(turned.dropped, list(range(9)))
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0])

    def test_a_label_down_the_side_of_rows_is_no_part_of_them(self):
        label = lines(["注意事項"], True, at=(LEFT - 24, TOP))
        self.assertEqual(direction.set_right(*page(label, lines(TEXT, False))),
                         direction.Turned([], []))
        turned = direction.set_right(*page(label, lines(across(TEXT), True)))
        self.assertEqual(turned.dropped, list(range(1, 9)))
        self.assertBoxes(turned.polygons, lines(TEXT, False)[0])

    def test_lines_with_space_between_them_are_not_looked_into(self):
        with mock.patch.object(direction, "in_words") as words:
            direction.set_right(*lines(TEXT, False, step=(22, 50)))
        words.assert_not_called()

    def test_without_words_the_detector_is_believed(self):
        for text in (["甲乙丙丁戊", "己庚辛壬癸"], ["12345678", "87654321", "11223344"]):
            self.assertEqual(direction.set_right(*lines(text, True)), direction.Turned([], []))


class Reading(unittest.TestCase):
    """The engine: the lines that are cut again are read again, the others are not."""

    def setUp(self):
        columns, _, wrong = lines(across(TEXT), True)
        note = np.array([[500, 300], [700, 300], [700, 320], [500, 320]], np.float32)
        again = lines(TEXT, False)[2]
        self.asked = {"a": [], "b": []}

        def reader(name):
            answers = [[*wrong, LineRead("附註", (0.9, 0.9))], again]

            def read(images, *_):
                self.asked[name].append(len(images))
                return answers.pop(0) if images else []
            return SimpleNamespace(name=name, version=name, read=read)

        config = load_config()
        self.engine = DualReadEngine.__new__(DualReadEngine)
        for name, value in (("orientation", None), ("detector", lambda image: [*columns, note]), ("config", config),
                            ("reader_a", reader("a")), ("_reader_b", reader("b")), ("versions", dict),
                            ("arbitrate", Arbitrator(config.arbiter, load_common_characters(config.models.common_chars))),
                            ("parallel", ThreadPoolExecutor(1)),
                            ("_run_up", lambda crops, vertical: [False] * len(crops))):  # it reads the columns as well
            setattr(self.engine, name, value)
        self.addCleanup(self.engine.parallel.shutdown)
        prepared = mock.patch("pipeline.dual_read_engine.prepare",
                              lambda image, options, turn: PreparedPage(image, np.eye(3), 0.0))
        prepared.start()
        self.addCleanup(prepared.stop)
        self.page = np.random.default_rng(1).integers(0, 255, (400, 800, 3), np.uint8)

    def test_one_reader(self):
        result = self.engine.read_single(self.page)
        self.assertEqual(result["text"].split("\n"), [*TEXT, "附註"])
        self.assertEqual(self.asked["a"], [9, 5])

    def test_two_readers(self):
        result, _ = self.engine.first_pass(self.page)
        self.assertEqual([line["text"] for line in result["lines"]], [*TEXT, "附註"])
        self.assertEqual([line["vertical"] for line in result["lines"]], [False] * 6)
        self.assertEqual(self.asked, {"a": [9, 5], "b": [9, 5]})


if __name__ == "__main__":
    unittest.main()
