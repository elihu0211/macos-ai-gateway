import pathlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any, cast

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.arbiter import (AGREED, RESOLVED, REVIEW, Arbitrator, align, apply_third_readings, finalise,  # noqa: E402
                              for_decoder, third_opinion)
from recognizers.base import LineRead, frames_to_text  # noqa: E402

OPTIONS = SimpleNamespace(accept_confidence=0.9, margin=0.2, dictionary_weight=0.2)
arbitrate = Arbitrator(cast("Any", OPTIONS), frozenset("重量公斤車號已己清運"))


def line(text, confidence=0.99, **at):
    """A reading; `at` overrides the confidence of single positions, as p2=0.3."""
    scores = [confidence] * len(text)
    for key, value in at.items():
        scores[int(key[1:])] = value
    return LineRead(text, tuple(scores))


class Ctc(unittest.TestCase):
    def test_repeats_and_blanks_collapse_and_keep_the_best_frame(self):
        read = frames_to_text([1, 1, 0, 1, 2], [0.5, 0.9, 1.0, 0.7, 0.6], ["", "a", "b"])
        self.assertEqual((read.text, read.confidences), ("aab", (0.9, 0.7, 0.6)))


class Alignment(unittest.TestCase):
    def test_a_missing_character_is_a_gap(self):
        self.assertEqual(align("abc", "ac"), [(0, 0), (1, None), (2, 1)])


class TwoReaders(unittest.TestCase):
    def test_same_reading_is_agreed(self):
        verdict = arbitrate(line("重量230公斤"), line("重量230公斤", 0.5))
        self.assertEqual((verdict.status, verdict.marked), (AGREED, "重量230公斤"))

    def test_width_and_spacing_are_not_disagreements(self):
        verdict = arbitrate(line("A,B C"), line("A，BC"))
        self.assertEqual(verdict.status, AGREED)

    def test_a_clear_winner_settles_it(self):
        verdict = arbitrate(line("重量230公斤", p3=0.3), line("重量280公斤"))
        self.assertEqual((verdict.status, verdict.text, verdict.marked), (RESOLVED, "重量280公斤", "重量280公斤"))

    def test_otherwise_both_readings_are_shown_in_reader_order(self):
        verdict = arbitrate(line("重量230公斤", p3=0.95), line("重量280公斤", p3=0.97))
        self.assertEqual((verdict.status, verdict.marked), (REVIEW, "重量2⟦3|8⟧0公斤"))

    def test_a_simplified_form_loses_to_the_traditional_one(self):
        verdict = arbitrate(line("车號", 0.99), line("車號", 0.95))
        self.assertEqual(verdict.text, "車號")

    def test_a_character_only_one_reader_saw_is_always_reviewed(self):
        verdict = arbitrate(line("清運"), line("清運車"))
        self.assertEqual((verdict.status, verdict.marked), (REVIEW, "清運⟦|車⟧"))


class ThirdReader(unittest.TestCase):
    def setUp(self):
        self.disputed = arbitrate(line("重量230公斤", p3=0.95), line("重量280公斤", p3=0.97))

    def settle(self, third):
        return third_opinion(self.disputed, "重量230公斤", "重量280公斤", third)

    def test_agreeing_with_either_reader_settles_the_line(self):
        for text in ("重量230公斤", "重量280公斤"):
            self.assertEqual((self.settle(text).status, self.settle(text).marked), (RESOLVED, text))

    def test_a_third_different_reading_stays_marked(self):
        verdict = third_opinion(self.disputed, "重量230公斤", "重量230公斤", "重量230公克")
        self.assertEqual(verdict.status, REVIEW)
        self.assertEqual(verdict.text, "重量230公克")
        self.assertIn("|克⟧", verdict.marked)

    def test_a_number_neither_reader_saw_is_ignored(self):
        self.assertIs(self.settle("重量260公斤"), self.disputed)

    def test_only_disputed_chinese_lines_go_to_the_decoder(self):
        lines = [{"status": REVIEW, "text": "重量230公斤"}, {"status": REVIEW, "text": "R-2074"},
                 {"status": REVIEW, "text": ""}, {"status": AGREED, "text": "清運"}]
        self.assertEqual([for_decoder(item) for item in lines], [True, False, False, False])

    def test_nothing_or_a_runaway_decoder_changes_nothing(self):
        for text in ("", "清運" * 40):
            self.assertIs(self.settle(text), self.disputed)

    def test_readings_are_applied_to_the_disputed_lines_in_order(self):
        def entry(a, b, verdict):
            return {"text": verdict.text, "marked": verdict.marked, "status": verdict.status, "verdict": verdict,
                    "readings": {"pp_ocrv6": {"text": a}, "sikadeer_flash": {"text": b}}}

        agreed = arbitrate(line("車號"), line("車號"))
        result = {"lines": [entry("車號", "車號", agreed), entry("重量230公斤", "重量280公斤", self.disputed)]}
        result = finalise(apply_third_readings(result, ["重量280公斤"]))
        self.assertEqual((result["text"], result["review"]), ("車號\n重量280公斤", 0))
        self.assertEqual(result["lines"][1]["readings"]["sikadeer_decoder"], {"text": "重量280公斤"})
        self.assertNotIn("verdict", result["lines"][0])


if __name__ == "__main__":
    unittest.main()
