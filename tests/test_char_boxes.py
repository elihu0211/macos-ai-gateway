import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.arbiter import apply_third_readings  # noqa: E402
from pipeline.chars import char_quads, characters, consistent  # noqa: E402
from recognizers import ppocr_v6_reader  # noqa: E402
from recognizers.base import LineRead, ReadOptions, banned_indices, frames_to_text, partition  # noqa: E402


class Spans(unittest.TestCase):
    def test_a_line_is_cut_at_the_midpoints_between_the_peaks(self):
        # frames: blank, "a" peak, blank, blank, "b" peak, blank, blank, "c" peak, blank, blank
        read = frames_to_text([0, 1, 0, 0, 2, 0, 0, 3, 0, 0], [1.0, 0.9, 1.0, 1.0, 0.8, 1.0, 1.0, 0.7, 1.0, 1.0],
                              ["", "a", "b", "c"])
        self.assertEqual(read.text, "abc")
        self.assertEqual(len(read.spans), 3)
        edges = [read.spans[0][0], read.spans[0][1], read.spans[1][1], read.spans[2][1]]
        self.assertEqual(edges, sorted(edges))
        self.assertAlmostEqual(read.spans[0][1], read.spans[1][0])  # contiguous
        self.assertAlmostEqual(read.spans[1][1], read.spans[2][0])
        self.assertGreaterEqual(read.spans[0][0], 0.0)
        self.assertLessEqual(read.spans[2][1], 1.0)

    def test_a_repeated_class_is_one_character_and_a_blank_between_makes_two(self):
        read = frames_to_text([1, 1, 1, 0, 1], [0.9] * 5, ["", "a"])
        self.assertEqual(read.text, "aa")

    def test_a_dictionary_entry_of_two_code_points_shares_its_span(self):
        read = frames_to_text([0, 1, 1, 0], [1.0, 0.9, 0.9, 1.0], ["", "ab"])
        self.assertEqual(read.text, "ab")
        self.assertEqual(read.spans[0], read.spans[1])

    def test_one_character_takes_the_whole_line(self):
        self.assertEqual(partition([2.5], 5), [(0.0, 1.0)])

    def test_no_characters_no_spans(self):
        self.assertEqual(frames_to_text([0, 0], [1.0, 1.0], ["", "a"]).spans, ())

    def test_spans_must_match_the_text(self):
        with self.assertRaises(ValueError):
            LineRead("ab", (0.9, 0.9), ((0.0, 1.0),))


class OneFrame:
    """A model that is 90 % sure of the Simplified form and gives the Traditional one the rest."""

    def get_inputs(self):
        return [mock.Mock()]

    def run(self, _, feed):
        batch = len(next(iter(feed.values())))
        return [np.tile(np.array([[0.0, 0.9, 0.1, 0.0]], np.float32), (batch, 1, 1))]


def reader(characters_yaml):
    with tempfile.TemporaryDirectory() as folder:
        pathlib.Path(folder, "inference.yml").write_text(f"PostProcess: {{character_dict: {characters_yaml}}}",
                                                         encoding="utf-8")
        with mock.patch.object(ppocr_v6_reader, "cpu_session", return_value=OneFrame()):
            return ppocr_v6_reader.PPOCRv6Reader(pathlib.Path(folder), 1)


class BannedPerRequest(unittest.TestCase):
    page = [np.zeros((48, 48, 3), np.uint8)]

    def test_a_character_the_caller_bans_never_wins(self):
        a = reader("['\u51c0', '\u6de8']")
        self.assertEqual(a.read(self.page)[0].text, "\u51c0")
        read = a.read(self.page, banned="\u51c0")[0]
        self.assertEqual(read.text, "\u6de8")
        self.assertAlmostEqual(read.confidence, 0.1)  # the doubt stays visible

    def test_a_ban_does_not_leak_into_the_next_request(self):
        a = reader("['\u51c0', '\u6de8']")
        a.read(self.page, banned="\u51c0")
        self.assertEqual(a.read(self.page)[0].text, "\u51c0")

    def test_the_spans_of_pieces_are_laid_end_to_end(self):
        a = reader("['x', 'y']")
        wide = [np.zeros((48, 48 * 50, 3), np.uint8)]  # wider than max_ratio: read in two pieces
        read = a.read(wide)[0]
        self.assertEqual(len(read.spans), len(read.text))
        self.assertEqual(sorted(read.spans), list(read.spans))
        self.assertLessEqual(read.spans[-1][1], 1.0)

    def test_indices_of_banned_characters(self):
        table = ["", "a", "bc", "d"]
        self.assertEqual(banned_indices(table, "adz"), [1, 3])  # "bc" is a multi-character entry: never banned
        self.assertEqual(banned_indices(table, ""), [])

    def test_options_are_plain_data(self):
        self.assertEqual(ReadOptions(), ReadOptions("", False))


class Geometry(unittest.TestCase):
    top_left, top_right, bottom_right, bottom_left = (10, 20), (110, 20), (110, 40), (10, 40)

    def polygon(self):
        return np.float32([self.top_left, self.top_right, self.bottom_right, self.bottom_left])

    def test_a_horizontal_line_is_cut_across(self):
        quads = char_quads(self.polygon(), False, [(0.0, 0.5), (0.5, 1.0)])
        self.assertEqual(quads[0].tolist(), [[10, 20], [60, 20], [60, 40], [10, 40]])
        self.assertEqual(quads[1].tolist(), [[60, 20], [110, 20], [110, 40], [60, 40]])

    def test_a_column_is_cut_from_top_to_bottom(self):
        column = np.float32([(10, 20), (30, 20), (30, 120), (10, 120)])
        quads = char_quads(column, True, [(0.0, 0.5), (0.5, 1.0)])
        self.assertEqual(quads[0].tolist(), [[10, 20], [30, 20], [30, 70], [10, 70]])
        self.assertEqual(quads[1].tolist(), [[10, 70], [30, 70], [30, 120], [10, 120]])

    def test_a_tilted_line_stays_a_parallelogram(self):
        tilted = np.float32([(0, 0), (100, 10), (100, 30), (0, 20)])
        quads = char_quads(tilted, False, [(0.0, 1.0)])
        self.assertEqual(quads[0].tolist(), tilted.tolist())

    def test_characters_follow_the_text_and_the_page_mapping(self):
        quads = np.float32([[[0, 0], [1, 0], [1, 1], [0, 1]]])
        placed = characters("a", (0.9,), quads, lambda points: points * 2 + 1, (100, 100))
        self.assertEqual(placed, [{"text": "a", "confidence": 0.9,
                                   "polygon": [[1, 1], [3, 1], [3, 3], [1, 3]]}])

    def test_points_stay_on_the_page(self):
        quads = np.float32([[[-5, -5], [500, -5], [500, 500], [-5, 500]]])
        placed = characters("a", (1.0,), quads, lambda points: points, (100, 50))
        self.assertEqual(placed[0]["polygon"], [[0, 0], [100, 0], [100, 50], [0, 50]])

    def test_boxes_are_kept_only_for_the_reading_they_were_made_from(self):
        self.assertTrue(consistent("\u91cd\u91cf\uff0c", "\u91cd\u91cf,"))  # full and half width are one reading
        self.assertFalse(consistent("\u91cd\u91cf", "\u91cd\u91cc"))
        self.assertFalse(consistent("\u91cd", "\u91cd\u91cf"))


class ThirdReading(unittest.TestCase):
    def result(self):
        a, b = ("\u51c0\u91cd", "\u6de8\u91cd")
        return {"lines": [{"text": b, "marked": f"\u27e6{a}|{b}\u27e7", "status": "review",
                           "verdict": None, "chars": [{"text": "x"}],
                           "readings": {"pp_ocrv6": {"text": a}, "sikadeer_flash": {"text": b}}}]}

    def run_it(self, third, banned=""):
        from pipeline.arbiter import Verdict
        verdict = Verdict("\u6de8\u91cd", "\u27e6\u51c0\u91cd|\u6de8\u91cd\u27e7", "review", 0.5, 0.5, ())
        result = self.result()
        result["lines"][0]["verdict"] = verdict
        return apply_third_readings(result, [third], banned)["lines"][0]

    def test_a_decoder_reading_with_a_banned_character_counts_for_nothing(self):
        line = self.run_it("\u51c0\u91cd", banned="\u51c0")
        self.assertEqual(line["status"], "review")
        self.assertEqual(line["readings"]["sikadeer_decoder"], {"text": "", "rejected": "banned_chars"})

    def test_boxes_are_dropped_when_the_decoder_changes_the_text(self):
        line = self.run_it("\u6de8\u91cd")  # confirms reader B: the text stays, and so do the boxes
        self.assertEqual(line["text"], "\u6de8\u91cd")
        self.assertIn("chars", line)
        line = self.run_it("\u6de8\u91cc")  # a reading neither reader saw: the line text changes
        self.assertNotIn("chars", line)


if __name__ == "__main__":
    unittest.main()
