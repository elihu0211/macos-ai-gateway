import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.arbiter import apply_third_readings  # noqa: E402
from pipeline.chars import attach, char_quads, characters, fit_spans  # noqa: E402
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
        return np.array([self.top_left, self.top_right, self.bottom_right, self.bottom_left], np.float32)

    def test_a_horizontal_line_is_cut_across(self):
        quads = char_quads(self.polygon(), False, [(0.0, 0.5), (0.5, 1.0)])
        self.assertEqual(quads[0].tolist(), [[10, 20], [60, 20], [60, 40], [10, 40]])
        self.assertEqual(quads[1].tolist(), [[60, 20], [110, 20], [110, 40], [60, 40]])

    def test_a_column_is_cut_from_top_to_bottom(self):
        column = np.array([(10, 20), (30, 20), (30, 120), (10, 120)], np.float32)
        quads = char_quads(column, True, [(0.0, 0.5), (0.5, 1.0)])
        self.assertEqual(quads[0].tolist(), [[10, 20], [30, 20], [30, 70], [10, 70]])
        self.assertEqual(quads[1].tolist(), [[10, 70], [30, 70], [30, 120], [10, 120]])

    def test_a_tilted_line_stays_a_parallelogram(self):
        tilted = np.array([(0, 0), (100, 10), (100, 30), (0, 20)], np.float32)
        quads = char_quads(tilted, False, [(0.0, 1.0)])
        self.assertEqual(quads[0].tolist(), tilted.tolist())

    def test_characters_follow_the_text_and_the_page_mapping(self):
        quads = np.array([[[0, 0], [1, 0], [1, 1], [0, 1]]], np.float32)
        placed = characters("a", (0.9,), quads, lambda points: points * 2 + 1, (100, 100))
        self.assertEqual(placed, [{"text": "a", "confidence": 0.9,
                                   "polygon": [[1, 1], [3, 1], [3, 3], [1, 3]]}])

    def test_points_stay_on_the_page(self):
        quads = np.array([[[-5, -5], [500, -5], [500, 500], [-5, 500]]], np.float32)
        placed = characters("a", (1.0,), quads, lambda points: points, (100, 50))
        self.assertEqual(placed[0]["polygon"], [[0, 0], [100, 0], [100, 50], [0, 50]])


class FitSpans(unittest.TestCase):
    SPANS = [(0.0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 1.0)]

    def test_what_the_reader_wrote_keeps_its_places(self):
        fitted = fit_spans("\u91cd\u91cf\uff0c\u5171", "\u91cd\u91cf,\u5171", self.SPANS)  # full width comma
        self.assertEqual(fitted, [(span, i) for i, span in enumerate(self.SPANS)])

    def test_a_replacing_character_takes_the_place_it_replaced(self):
        fitted = fit_spans("\u6de8\u91cd\u91cf\u5171", "\u51c8\u91cd\u91cf\u5171", self.SPANS)
        self.assertEqual(fitted[0], (self.SPANS[0], 0))

    def test_a_missed_character_shares_the_stretch_of_its_neighbours(self):
        fitted = fit_spans("\u91cd\u91cf\u5171", "\u91cd\u5171", [(0.0, 0.5), (0.5, 1.0)])
        self.assertEqual([j for _, j in fitted], [0, None, 1])
        self.assertEqual([span for span, _ in fitted], [(0.0, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1.0)])

    def test_missed_characters_at_the_ends(self):
        fitted = fit_spans("\u91cd\u91cd\u91cf", "\u91cf", [(0.0, 1.0)])
        self.assertEqual([span for span, _ in fitted], [(0.0, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1.0)])
        fitted = fit_spans("\u91cf\u91cd\u91cd", "\u91cf", [(0.0, 1.0)])
        self.assertEqual(fitted[0][1], 0)

    def test_a_dropped_character_leaves_a_gap_and_nothing_moves(self):
        fitted = fit_spans("\u91cd\u5171", "\u91cd\u91cf\u5171", [(0.0, 0.3), (0.3, 0.6), (0.6, 1.0)])
        self.assertEqual([span for span, _ in fitted], [(0.0, 0.3), (0.6, 1.0)])

    def test_a_reading_with_nothing_in_common_splits_the_line(self):
        fitted = fit_spans("ab", "xy", [(0.0, 0.5), (0.5, 1.0)])  # substitutions are not gaps
        self.assertEqual([span for span, _ in fitted], [(0.0, 0.5), (0.5, 1.0)])
        fitted = fit_spans("ab", "", [])
        self.assertEqual([span for span, _ in fitted], [(0.0, 0.5), (0.5, 1.0)])

    def test_every_character_of_the_final_text_gets_a_place(self):
        fitted = fit_spans("\u7518\u8349\u5171\u4e09\u5339", "\u7518\u5171\u4e09", [(0, .3), (.3, .6), (.6, 1)])
        self.assertEqual(len(fitted), 5)
        self.assertTrue(all(low < high for (low, high), _ in fitted))


class Attach(unittest.TestCase):
    FRAME = np.array([(0, 0), (100, 0), (100, 10), (0, 10)], np.float32)

    def line(self, text, reading="\u91cd\u91cf", spans=((0.0, 0.5), (0.5, 1.0))):
        return {"text": text, "confidence": 0.5, "_place": (reading, [0.9, 0.8], list(spans), self.FRAME, False, (200, 50))}

    def test_chars_follow_the_final_text(self):
        line = attach({"lines": [self.line("\u91cd\u91cc")]})["lines"][0]
        self.assertEqual("".join(c["text"] for c in line["chars"]), "\u91cd\u91cc")
        self.assertEqual([c["confidence"] for c in line["chars"]], [0.9, 0.8])
        self.assertNotIn("_place", line)

    def test_a_character_the_reader_missed_has_a_box_and_the_line_confidence(self):
        line = attach({"lines": [self.line("\u91cd\u91cf\u5171")]})["lines"][0]
        self.assertEqual(len(line["chars"]), 3)
        self.assertEqual(line["chars"][2]["confidence"], 0.5)
        self.assertEqual(line["chars"][2]["polygon"][0][0], 75)  # it shares the last character's half

    def test_a_line_without_remembered_places_is_left_alone(self):
        line = attach({"lines": [{"text": "x"}]})["lines"][0]
        self.assertNotIn("chars", line)


class ThirdReading(unittest.TestCase):
    def result(self):
        a, b = ("\u51c0\u91cd", "\u6de8\u91cd")
        return {"lines": [{"text": b, "marked": f"\u27e6{a}|{b}\u27e7", "status": "review",
                           "verdict": None,
                           "readings": {"pp_ocrv6": {"text": a}, "sikadeer_flash": {"text": b}}}]}

    def run_it(self, third, banned="", traditional_only=False):
        from pipeline.arbiter import Verdict
        verdict = Verdict("\u6de8\u91cd", "\u27e6\u51c0\u91cd|\u6de8\u91cd\u27e7", "review", 0.5, 0.5, ())
        result = self.result()
        result["lines"][0]["verdict"] = verdict
        return apply_third_readings(result, [third], banned, traditional_only)["lines"][0]

    def test_a_decoder_reading_with_a_banned_character_counts_for_nothing(self):
        line = self.run_it("\u51c0\u91cd", banned="\u51c0")
        self.assertEqual(line["status"], "review")
        self.assertEqual(line["readings"]["sikadeer_decoder"], {"text": "", "rejected": "banned_chars"})

    def test_a_simplified_decoder_reading_counts_for_nothing_where_only_traditional_is_wanted(self):
        third = "\u51c0\u8f66"
        line = self.run_it(third, traditional_only=True)
        self.assertEqual((line["text"], line["status"]), ("\u6de8\u91cd", "review"))
        self.assertEqual(line["readings"]["sikadeer_decoder"], {"text": "", "rejected": "simplified"})
        self.assertEqual(self.run_it(third)["text"], third)  # the setting decides

    def test_a_decoder_that_changes_the_text_still_leaves_every_character_a_box(self):
        line = self.run_it("\u6de8\u91cc")  # a reading neither reader saw: the line text changes
        self.assertEqual(line["text"], "\u6de8\u91cc")
        line["_place"] = ("\u51c0\u91cd", [0.9, 0.8], [(0.0, 0.5), (0.5, 1.0)],
                          np.array([(0, 0), (100, 0), (100, 10), (0, 10)], np.float32), False, (200, 50))
        line = attach({"lines": [line]})["lines"][0]
        self.assertEqual("".join(c["text"] for c in line["chars"]), "\u6de8\u91cc")


if __name__ == "__main__":
    unittest.main()
