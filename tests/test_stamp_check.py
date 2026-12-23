"""Which red and blue things on a page are stamps, and which of the places a caller names carry one."""
import pathlib
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import stamp_check, stamps  # noqa: E402
from pipeline.form_fields import Place  # noqa: E402
from test_stamps import BLACK, BLUE, NAME, RED, blank, box, stamp, write  # noqa: E402


class Search(unittest.TestCase):
    def assertFound(self, page, *centres, colours=None):
        found = stamps.on_page(page)
        self.assertEqual([stamp.colour for stamp in found], colours or ["red"] * len(centres), found)
        for ((x0, y0, x1, y1), _), (x, y) in zip(found, centres):
            self.assertTrue(x0 < x < x1 and y0 < y < y1 and x1 - x0 < 190 and y1 - y0 < 190, (x0, y0, x1, y1))

    def test_on_empty_paper_and_over_writing(self):
        self.assertFound(stamp(blank()), (400, 330))
        self.assertFound(stamp(write(blank(), NAME)), (400, 330))
        self.assertFound(stamp(stamp(blank(), solid=True), (400, 700)), (400, 330), (400, 700))

    def test_a_blue_stamp(self):
        self.assertFound(stamp(blank(), ink=BLUE), (400, 330), colours=["blue"])
        self.assertFound(stamp(write(blank(), NAME), ink=BLUE), (400, 330), colours=["blue"])
        self.assertFound(stamp(stamp(blank(), (400, 700), BLUE)), (400, 330), (400, 700), colours=["red", "blue"])

    def test_the_straight_frame_of_a_large_stamp_is_not_a_ruling(self):
        for ink, colour in ((RED, "red"), (BLUE, "blue")):
            page = blank()
            cv2.rectangle(page, (320, 250), (480, 410), ink, 6)
            for x in (360, 400, 440):
                cv2.line(page, (x, 290), (x, 370), ink, 8)
            with self.subTest(colour):
                self.assertFound(page, (400, 330), colours=[colour])

    def test_two_stamps_that_nearly_touch(self):
        self.assertFound(stamp(stamp(blank()), (400, 500)), (400, 330), (400, 500))

    def test_red_that_is_not_a_stamp(self):
        self.assertFound(write(blank(), NAME, RED))  # writing or print
        self.assertFound(write(blank(), box(330, 290, 460, 370), RED))
        circled = write(blank(), NAME)
        cv2.circle(circled, (400, 320), 130, RED, 5)
        self.assertFound(circled)  # by a red pen: nothing red within
        picture = blank()
        picture[200:460, 270:530] = (60, 70, 40)
        self.assertFound(stamp(picture, solid=True))

    def test_blue_that_is_not_a_stamp(self):
        self.assertFound(write(blank(), NAME, BLUE))  # a pen or print
        signature = write(blank(), NAME)
        cv2.polylines(signature, [np.array([(300, 380), (340, 270), (380, 390), (430, 260), (470, 380), (520, 300)])],
                      False, BLUE, 6)
        self.assertFound(signature)
        for ink in (BLACK, (25, 30, 65)):  # bluish black too
            circled = write(blank(), NAME, ink)
            cv2.ellipse(circled, (405, 320), (150, 60), 4, 0, 350, BLUE, 5)  # by a pen
            self.assertFound(cv2.GaussianBlur(circled, (0, 0), 1))
        self.assertFound(stamp(blank(), ink=BLUE, solid=True))  # a printed block

    def test_a_form_printed_in_one_colour(self):
        for ink, colour in ((RED, "red"), (BLUE, "blue")):
            page = blank()
            for y in range(200, 801, 150):
                cv2.line(page, (50, y), (750, y), ink, 2)
            for x in (50, 280, 750):
                cv2.line(page, (x, 200), (x, 800), ink, 2)
            with self.subTest(colour):
                self.assertFound(page)
                self.assertFound(stamp(page, (500, 420), ink), (500, 420), colours=[colour])


def line(text, x0, y0, x1, y1, **more):
    return {"text": text, "plain": text, "bbox": [x0, y0, x1, y1], **more}


def cell(row, x0, x1, *lines, height=100, rowspan=1):
    return Place((x0, row * height, x1, (row + rowspan) * height), row, rowspan, list(lines))


def label(text, row, x0, height=100):
    return line(text, x0 + 5, row * height + 35, x0 + 5 + 20 * len(text), row * height + 60)


class Places(unittest.TestCase):
    def check(self, fields, tables=(), outside=(), found=()):
        """-> {field: (status, stamps)}"""
        places = stamp_check.places(fields, tables, outside, [
            stamp if isinstance(stamp, stamps.Found) else stamps.Found(stamp, "red") for stamp in found])
        self.assertEqual(len({place["field"] for place in places}), len(places))
        return {place["field"]: (place["status"], place["stamps"]) for place in places}

    def test_the_cell_beside_the_label(self):
        table = [cell(0, 0, 200, label("公司章", 0, 0)), cell(0, 200, 600),
                 cell(1, 0, 200, label("負責人章", 1, 0)), cell(1, 200, 600)]
        self.assertEqual(self.check(["公司章", "負責人章", "主管"], [table], (), [(300, 5, 390, 95)]),
                         {"公司章": ("stamped", [0]), "負責人章": ("missing", [])})

    def test_a_stamp_over_a_name(self):
        table = [cell(0, 0, 200, label("負責人", 0, 0)), cell(0, 200, 600, label("王小明", 0, 250)),
                 cell(1, 0, 200, label("地址", 1, 0)), cell(1, 200, 600, label("虛構市", 1, 250))]
        self.assertEqual(self.check(["負責人"], [table], (), [(260, 5, 350, 110)]), {"負責人": ("stamped", [0])})

    def test_labels_on_top(self):
        titles = ("承辦人", "主管", "機關章")
        table = [cell(0, at * 200, at * 200 + 200, label(text, 0, at * 200)) for at, text in enumerate(titles)]
        table += [cell(1, at * 200, at * 200 + 200) for at in range(3)]
        found = [(250, 105, 340, 195)]
        self.assertEqual(self.check(list(titles), [table], (), found),
                         {"承辦人": ("missing", []), "主管": ("stamped", [0]), "機關章": ("missing", [])})
        # names below them: which cell belongs to a label asked for alone cannot be told
        table[3:] = [cell(1, at * 200, at * 200 + 200, label("王小明", 1, at * 200)) for at in range(3)]
        self.assertEqual(self.check(["承辦人"], [table], (), [(50, 105, 140, 195)]), {"承辦人": ("unknown", [0])})

    def test_room_within_the_cell_of_the_label(self):
        table = [cell(0, 0, 300, label("公司章：", 0, 0)), cell(0, 300, 600, label("負責人章：", 0, 300))]
        self.assertEqual(self.check(["公司章", "負責人章"], [table], (), [(400, 5, 490, 95)]),
                         {"公司章": ("missing", []), "負責人章": ("stamped", [0])})
        # the neighbour is a place of its own also when nobody asked for it
        self.assertEqual(self.check(["公司章"], [table], (), [(400, 5, 490, 95)]), {"公司章": ("missing", [])})

    def test_a_stamp_across_two_places_is_not_given_to_either(self):
        table = [cell(0, 0, 200, label("公司章", 0, 0)), cell(0, 200, 600),
                 cell(1, 0, 200, label("負責人章", 1, 0)), cell(1, 200, 600)]
        self.assertEqual(self.check(["公司章", "負責人章"], [table], (), [(300, 50, 400, 150)]),
                         {"公司章": ("unknown", [0]), "負責人章": ("unknown", [0])})

    def test_outside_a_table(self):
        lines = [line("公司章：", 50, 100, 150, 130), line("負責人章：", 50, 300, 170, 330),
                 line("日期：115年1月2日", 50, 500, 300, 530)]
        self.assertEqual(self.check(["公司章", "負責人章"], (), lines, [(200, 60, 300, 160)]),
                         {"公司章": ("stamped", [0]), "負責人章": ("missing", [])})
        self.assertEqual(self.check(["公司章", "負責人章"], (), lines, [(60, 345, 160, 445)]),  # below its label
                         {"公司章": ("missing", []), "負責人章": ("stamped", [0])})
        self.assertEqual(self.check(["公司章", "負責人章"], (), lines, [(200, 165, 300, 265)]),  # beside neither, too low
                         {"公司章": ("missing", []), "負責人章": ("missing", [])})

    def test_the_cell_beside_the_label_was_not_found(self):
        table = [cell(0, 0, 200, label("公司章", 0, 0)), cell(1, 0, 200, label("負責人章", 1, 0))]
        self.assertEqual(self.check(["公司章", "負責人章"], [table], (), [(900, 100, 990, 190)]),
                         {"公司章": ("missing", []), "負責人章": ("stamped", [0])})

    def test_two_labels_in_one_cell(self):
        table = [cell(0, 0, 600, line("公司章：", 5, 5, 90, 25), line("負責人章：", 5, 60, 100, 80)), cell(1, 0, 600)]
        self.assertEqual(self.check(["公司章", "負責人章"], [table], (), [(300, 5, 380, 55)]),
                         {"公司章": ("unknown", [0]), "負責人章": ("unknown", [0])})

    def test_two_labels_on_one_row(self):
        lines = [line("公司章：", 50, 100, 150, 130), line("負責人章：", 400, 100, 520, 130)]
        self.assertEqual(self.check(["公司章", "負責人章"], (), lines, [(540, 60, 640, 160)]),
                         {"公司章": ("missing", []), "負責人章": ("stamped", [0])})

    def test_the_text_of_a_stamp_is_not_a_label(self):
        found = [(300, 300, 440, 440)]
        self.assertEqual(self.check(["公司章"], (), [line("公司章", 330, 350, 410, 380)], found), {})
        under = line("公司章", 330, 350, 410, 380, stamp="over")  # dark writing that the stamp lies over
        self.assertEqual(self.check(["公司章"], (), [under], found), {"公司章": ("stamped", [0])})

    def test_the_text_of_a_blue_stamp_is_not_a_label_either(self):
        table = [cell(0, 0, 200, label("主管", 0, 0)), cell(0, 200, 600, line("專用章", 320, 60, 380, 80, stamp="over"))]
        blue = stamps.Found((300, 5, 395, 97), "blue")
        self.assertEqual(self.check(["主管"], [table], (), [blue]), {"主管": ("stamped", [0])})

    def test_the_printed_frame_of_a_cell_is_not_a_stamp(self):
        table = [cell(0, 0, 200, label("負責人章", 0, 0)), cell(0, 200, 400, label("公司章", 0, 200)), cell(1, 0, 200), cell(1, 200, 400)]
        found = [(203, 4, 396, 98), (250, 110, 340, 190)]
        self.assertEqual(self.check(["負責人章", "公司章"], [table], (), found),
                         {"負責人章": ("missing", []), "公司章": ("stamped", [1])})

    def test_a_sentence_that_mentions_the_place(self):
        lines = [line("本單應加蓋收受單位確認章後由清除機構攜回並保存三年備查", 50, 100, 700, 130)]
        self.assertEqual(self.check(["收受單位確認章"], (), lines), {})
        place = stamp_check.places(["收受單位確認章"], (), [line("收受單位確認章與日期欄", 50, 300, 300, 330)], ())
        self.assertEqual([(found["label"], found["way"], found["status"]) for found in place],
                         [("收受單位確認章與日期欄", 1, "missing")])


if __name__ == "__main__":
    unittest.main()
