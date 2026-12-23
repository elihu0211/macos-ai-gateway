import pathlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any, cast

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.arbiter import (AGREED, RESOLVED, REVIEW, Arbitrator, align, apply_third_readings, finalise,  # noqa: E402
                              for_decoder)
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
    """PP-OCRv6 reads 重量230公斤, Flash 重量280公斤, and the arbiter leans towards Flash without being sure."""

    def settle(self, third, first="重量230公斤", second="重量280公斤"):
        verdict = arbitrate(line(first, 0.95), line(second, 0.97))
        self.assertEqual(verdict.status, REVIEW)
        self.before = {"text": verdict.text, "marked": verdict.marked, "status": REVIEW}
        entry = self.before | {"readings": {"pp_ocrv6": {"text": first}, "sikadeer_flash": {"text": second}}}
        result = apply_third_readings({"lines": [entry]}, [third])
        self.assertEqual(result["lines"][0]["readings"]["sikadeer_decoder"], {"text": third})
        return result

    def assert_unchanged(self, result):
        self.assertEqual({key: result["lines"][0][key] for key in self.before}, self.before)
        self.assertEqual(result["review"], 1)

    def test_agreeing_with_pp_ocrv6_settles_the_line(self):
        for third in ("重量230公斤", "重量２３０ 公斤"):
            result = self.settle(third)
            self.assertEqual((result["text"], result["lines"][0]["status"], result["review"]), ("重量230公斤", RESOLVED, 0))

    def test_agreeing_with_flash_alone_leaves_the_mark(self):
        self.assert_unchanged(self.settle("重量280公斤"))

    def test_agreeing_with_a_mix_of_the_two_leaves_the_mark(self):
        self.assert_unchanged(self.settle("重量230公克", "重量230公斤", "重量280公克"))

    def test_text_that_neither_reader_saw_never_reaches_the_result(self):
        for third in ("重量230公克", "重量260公斤", "", "清運" * 40):
            result = self.settle(third)
            self.assert_unchanged(result)
            self.assertEqual(result["text"], "重量2⟦3|8⟧0公斤")

    def test_an_empty_reading_does_not_confirm_an_empty_reading(self):
        self.assert_unchanged(self.settle("", "", "清運"))

    def test_a_simplified_form_is_not_settled(self):
        self.assert_unchanged(self.settle("车已清運", "车已清運", "车己清運"))

    def test_only_disputed_chinese_lines_go_to_the_decoder(self):
        lines = [{"status": REVIEW, "text": "重量230公斤"}, {"status": REVIEW, "text": "R-2074"},
                 {"status": REVIEW, "text": ""}, {"status": AGREED, "text": "清運"}]
        self.assertEqual([for_decoder(item) for item in lines], [True, False, False, False])

    def test_readings_are_applied_to_the_disputed_lines_in_order(self):
        def entry(a, b, status):
            return {"text": b, "marked": b if status == AGREED else f"⟦{a}|{b}⟧", "status": status,
                    "readings": {"pp_ocrv6": {"text": a}, "sikadeer_flash": {"text": b}}}

        lines = [entry("車號", "車號", AGREED), entry("清運", "清連", REVIEW), entry("公斤", "公克", REVIEW)]
        result = apply_third_readings({"lines": lines}, ["清連", "公斤"])
        self.assertEqual((result["text"], result["review"]), ("車號\n⟦清運|清連⟧\n公斤", 1))
        self.assertNotIn("sikadeer_decoder", result["lines"][0]["readings"])

    def test_a_line_under_a_stamp_stays_for_a_person(self):
        """Two readers that agree may both have missed what the stamp hides."""
        lines = [{"text": "王小明", "marked": "王小明", "status": AGREED, "stamp": stamp} for stamp in ("over", "text", None)]
        result = finalise({"lines": lines})
        self.assertEqual(([line["status"] for line in result["lines"]], result["review"]), ([REVIEW, AGREED, AGREED], 1))

    def test_a_line_that_ends_under_another_sheet_stays_for_a_person(self):
        result = finalise({"lines": [{"text": "王小", "marked": "王小", "status": AGREED, "cut_off": True}]})
        self.assertEqual((result["lines"][0]["status"], result["review"]), (REVIEW, 1))


if __name__ == "__main__":
    unittest.main()
