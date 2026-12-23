"""The order detected lines are given back in (services/ocr/src/pipeline/layout.py): rows, or one column of text
after the other where a page is set in columns.

    uv run --locked --project services/ocr python -m unittest discover -s tests
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "ocr" / "src"))

from pipeline.layout import reading_order  # noqa: E402

PROSE = "a line of running text"


def line(name, x0, y0, width, text=PROSE):
    return {"name": name, "text": text, "bbox": [x0, y0, x0 + width, y0 + 20]}


def column(name, x0, count=4, width=400, top=100, text=PROSE, pitch=30):
    """Lines `pitch` apart, each as wide as the column but the last, which ends its paragraph."""
    return [line(f"{name}{i}", x0, top + pitch * i, width if i < count - 1 else width // 2, text) for i in range(count)]


def names(lines):
    return " ".join(line["name"] for line in reading_order(lines))


class Columns(unittest.TestCase):
    def test_two_columns_are_read_one_after_the_other(self):
        self.assertEqual(names(column("L", 0) + column("R", 450)), "L0 L1 L2 L3 R0 R1 R2 R3")

    def test_what_runs_across_the_page_stays_where_it_is(self):
        page = [line("title", 250, 20, 350, "a centred title"), *column("L", 0), *column("R", 450),
                line("between", 0, 230, 850), *column("l", 0, top=270), *column("r", 450, top=270),
                line("foot", 400, 420, 50, "7")]
        self.assertEqual(names(page), "title L0 L1 L2 L3 R0 R1 R2 R3 between l0 l1 l2 l3 r0 r1 r2 r3 foot")

    def test_three_columns(self):
        page = column("a", 0, width=250) + column("b", 300, width=250) + column("c", 600, width=250)
        self.assertEqual(names(page), "a0 a1 a2 a3 b0 b1 b2 b3 c0 c1 c2 c3")

    def test_columns_with_double_line_spacing(self):
        self.assertEqual(names(column("L", 0, pitch=60) + column("R", 450, pitch=60)), "L0 L1 L2 L3 R0 R1 R2 R3")

    def test_columns_of_unequal_length_and_lines_that_are_not_level(self):
        page = column("L", 0, count=6) + column("R", 450, count=3, top=112)
        self.assertEqual(names(page), "L0 L1 L2 L3 L4 L5 R0 R1 R2")


class Rows(unittest.TestCase):
    """What only looks like columns is read row by row, as it was."""

    def test_lines_that_reach_into_each_other_are_still_one_under_the_other(self):
        """Close-set and a little aslant, the box of a line holds the middle of the next one."""
        page = [{"name": f"r{i}", "text": PROSE, "bbox": [40 - 10 * i, 100 + 22 * i, 640, 145 + 22 * i]} for i in range(4)]
        self.assertEqual(names(page), "r0 r1 r2 r3")

    def test_labels_and_their_values(self):
        page = []
        for i, (label, value) in enumerate((("Name", "Wang"), ("Address", "a long street address in a city"),
                                            ("Phone", "0900"), ("Remarks", "nothing to add to any of this"))):
            page += [line(f"k{i}", 0, 100 + 30 * i, 12 * len(label), label),
                     line(f"v{i}", 200, 100 + 30 * i, 12 * len(value), value)]
        self.assertEqual(names(page), "k0 v0 k1 v1 k2 v2 k3 v3")

    def test_items_and_their_amounts(self):
        page = []
        for i in range(4):
            page += [line(f"item{i}", 0, 100 + 30 * i, 400), line(f"sum{i}", 600, 100 + 30 * i, 80, "1,200")]
        self.assertEqual(names(page), "item0 sum0 item1 sum1 item2 sum2 item3 sum3")

    def test_a_table_whose_cells_vary_in_width(self):
        page = []
        for i, widths in enumerate(((390, 120), (150, 400), (380, 90), (110, 160))):
            page += [line(f"a{i}", 0, 100 + 30 * i, widths[0]), line(f"b{i}", 450, 100 + 30 * i, widths[1])]
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_a_table_of_long_texts_with_space_between_its_rows(self):
        page = column("a", 0, pitch=80) + column("b", 450, pitch=80)
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_short_cells_that_fill_their_columns(self):
        page = column("a", 0, text="12,000") + column("b", 450, text="34,000")
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_two_lines_are_not_yet_a_column(self):
        self.assertEqual(names(column("L", 0, count=2) + column("R", 450, count=2)), "L0 R0 L1 R1")

    def test_one_column_and_nothing_at_all(self):
        self.assertEqual(names(column("L", 0)), "L0 L1 L2 L3")
        self.assertEqual(reading_order([]), [])

    def test_vertical_writing_still_goes_from_right_to_left(self):
        page = [{"name": name, "text": "vertical", "bbox": [x, 0, x + 20, 400]} for name, x in (("left", 0), ("right", 100))]
        self.assertEqual(names(page), "right left")

    def test_punctuation_found_on_its_own_does_not_turn_vertical_writing_into_rows(self):
        columns = [{"name": f"c{i}", "text": "答人生為什麼這問題", "bbox": [100 * i, 0, 100 * i + 60, 900]} for i in (0, 1, 2)]
        marks = [{"name": f"m{i}", "text": "。", "bbox": [100 * i + 62, 200, 100 * i + 80, 218]} for i in (0, 1, 2)]
        marks += [{"name": f"n{i}", "text": "0", "bbox": [100 * i + 62, 600, 100 * i + 80, 618]} for i in (0, 1)]
        self.assertEqual([name for name in names(columns + marks).split() if name[0] == "c"], ["c2", "c1", "c0"])

    def test_a_note_down_the_margin_does_not_turn_rows_into_columns(self):
        note = {"name": "note", "text": "write nothing here", "bbox": [900, 100, 920, 500]}
        self.assertEqual(names([*column("L", 0), note]), "L0 L1 L2 L3 note")


if __name__ == "__main__":
    unittest.main()
