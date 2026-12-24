"""Red stamps over dark writing, on drawn pages: what is taken for a stamp and which lines are looked for again."""
import pathlib
import sys
import unittest
import unittest.mock
from types import SimpleNamespace

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import stamps  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from pipeline.preprocessor import PreparedPage  # noqa: E402
from recognizers.base import LineRead  # noqa: E402

RED, BLUE, BLACK = (205, 45, 50), (50, 70, 200), (45, 45, 50)


def box(x0, y0, x1, y1):
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32)


NAME, OTHER = box(290, 290, 520, 350), box(290, 690, 520, 750)  # two lines of writing


def blank(paper=(250, 250, 248)):
    return np.full((1000, 800, 3), paper, np.uint8)


def write(page, line, ink=BLACK):
    """Strokes all along the line, 10 pixels inside it."""
    (x0, y0), (x1, y1) = line[0].astype(int) + 10, line[2].astype(int) - 10
    for x in range(x0, x1 - 10, 24):
        cv2.line(page, (x, y0), (x + 10, y1), ink, 5)
        cv2.line(page, (x, (y0 + y1) // 2), (x + 16, (y0 + y1) // 2), ink, 5)
    return page


def stamp(page, centre=(400, 330), ink=RED, solid=False):
    """A ring with characters in its upper half, or a seal of solid ink. Dark writing stays dark under it."""
    layer = np.full_like(page, 255)
    x, y = centre
    if solid:
        cv2.rectangle(layer, (x - 70, y - 70), (x + 70, y + 70), ink, -1)
    else:
        cv2.circle(layer, centre, 75, ink, 5)
        for at in range(x - 30, x + 31, 20):
            cv2.line(layer, (at, y - 55), (at, y - 35), ink, 5)
    return (page.astype(np.float32) * layer / 255).astype(np.uint8)


class Separate(unittest.TestCase):
    def separate(self, page, before, again=()):
        """-> (page to cut from, lines, parts, the pages the detector was asked about)"""
        asked = []

        def detect(image):
            asked.append(image)
            return list(again)

        self.before = page.copy()
        out = stamps.separate(page, list(before), detect)
        np.testing.assert_array_equal(page, self.before)  # other lines are cut from the page as it came
        return *out, asked

    def untouched(self, page, lines):
        to_cut, found, parts, asked = self.separate(page, lines)
        self.assertIs(to_cut, page)
        self.assertEqual((len(found), parts, asked), (len(lines), [None] * len(lines), []))

    def assertLines(self, found, expected):
        self.assertEqual([line.tolist() for line in found], [line.tolist() for line in expected])

    def test_the_line_under_a_stamp_is_exchanged_and_the_others_stay(self):
        page = stamp(write(write(blank(), NAME), OTHER))
        whole = box(288, 288, 522, 352)
        lifted, found, parts, asked = self.separate(
            page, [box(290, 290, 340, 350), box(330, 270, 520, 350), OTHER], [whole, OTHER + 1])
        self.assertLines(found, [OTHER, whole])
        self.assertEqual((parts, len(asked)), ([None, "over"], 1))
        self.assertIs(asked[0], lifted)

    def test_the_lines_of_a_narrow_cell_are_not_writing_that_was_missed(self):
        page = write(blank(), NAME)
        cv2.rectangle(page, (292, 292), (700, 348), BLACK, 3)
        inner = box(296, 297, 520, 343)
        found, parts = self.separate(stamp(page), [NAME], [inner])[1:3]
        self.assertLines(found, [inner])
        self.assertEqual(parts, ["over"])

    def test_the_ink_goes_and_the_writing_stays(self):
        for name, paper, solid in (("ring", (250, 250, 248), False), ("seal", (250, 250, 248), True),
                                   ("pink paper", (246, 205, 214), False)):
            with self.subTest(name):
                written = write(blank(paper), NAME)
                page = stamp(written, solid=solid)
                lifted = self.separate(page, [NAME], [NAME])[0]
                strokes = cv2.erode((written[..., 0] < 100).astype(np.uint8), np.ones((3, 3))) > 0
                strokes[:, :330] = strokes[:, 470:] = False
                empty = cv2.dilate((written[..., 0] < 200).astype(np.uint8), np.ones((5, 5))) == 0
                self.assertLess(lifted[strokes].max(), 90)
                self.assertLess(np.abs(lifted[empty].astype(int) - paper).max(), 12)

    def test_a_blue_stamp_marks_the_line_and_stays(self):
        """A scan blends the stamp into the writing, so the blue is left and the line is for a person."""
        page = stamp(write(blank(), NAME), ink=BLUE)
        lifted, found, parts, asked = self.separate(page, [NAME, OTHER], [NAME])
        self.assertLines(found, [OTHER, NAME])
        self.assertEqual((parts, len(asked)), ([None, "over"], 1))
        np.testing.assert_array_equal(lifted, page)

    def test_writing_that_a_blue_stamp_has_lightened_is_still_under_it(self):
        """A scan mixes the stamp into the ink, so the writing is dark in every channel and not in blue alone."""
        page = write(blank(), NAME, (110, 112, 130))
        cv2.line(page, (200, 320), (600, 320), BLACK, 2)
        cv2.circle(page, (400, 330), 75, BLUE, 5)
        for at in range(370, 431, 20):
            cv2.line(page, (at, 275), (at, 295), BLUE, 5)
        found = stamps.over_writing(page, stamps.paper_around(page), stamps.BLUE)
        self.assertEqual(len(found), 1)

    def test_a_blue_ring_around_black_text_is_not_a_stamp(self):
        page = blank()
        cv2.circle(page, (400, 330), 75, BLUE, 5)
        write(page, NAME)
        self.assertEqual(stamps.over_writing(page, stamps.paper_around(page), stamps.BLUE), [])

    def test_a_blue_banner_is_not_a_stamp(self):
        page = write(blank(), OTHER)
        cv2.rectangle(page, (80, 280), (720, 420), BLUE, -1)
        write(page, NAME, (245, 245, 245))
        self.untouched(page, [NAME, OTHER])

    def test_what_somebody_wrote_with_a_blue_pen_stays(self):
        signature = write(blank(), NAME)
        cv2.polylines(signature, [np.array([(300, 380), (340, 270), (380, 390), (430, 260), (470, 380), (520, 300)])],
                      False, BLUE, 6)
        for name, page in (("blue writing", write(blank(), NAME, BLUE)), ("a signature over print", signature)):
            with self.subTest(name):
                self.untouched(page, [NAME])

    def test_a_form_printed_in_red_photographed_at_an_angle(self):
        """Its lines must not join the stamp to the rest of the form."""
        page = write(blank(), OTHER)
        for y in range(200, 900, 100):
            cv2.line(page, (100, y), (700, y + 50), RED, 3)
        page = stamp(write(page, NAME), centre=(400, 320))
        found = stamps.over_writing(page, stamps.paper_around(page))
        self.assertEqual(len(found), 1)
        x0, y0, x1, y1 = found[0].box
        self.assertLess(max(x1 - x0, y1 - y0), 250)

    def test_the_stamps_own_characters_are_told_apart(self):
        page = stamp(write(blank(), NAME))
        own = box(360, 270, 440, 298)
        _, found, parts, _ = self.separate(page, [own, NAME], [NAME])
        self.assertLines(found, [own, NAME])
        self.assertEqual(parts, ["text", "over"])

    def test_writing_that_is_not_found_again_is_not_lost(self):
        _, found, parts, _ = self.separate(stamp(write(blank(), NAME)), [NAME], [])
        self.assertLines(found, [NAME])
        self.assertEqual(parts, ["over"])

    def test_a_patch_found_as_one_high_line_replaces_nothing(self):
        page = write(stamp(write(blank(), NAME)), box(290, 390, 520, 450))
        rows = [NAME, box(290, 390, 520, 450)]
        _, found, parts, _ = self.separate(page, rows, [box(250, 240, 560, 480)])
        self.assertLines(found, rows)
        self.assertEqual(parts, ["over", "over"])

    def test_no_stamp_over_dark_writing(self):
        label = box(290, 290, 400, 350)
        ruled = write(blank(), OTHER)
        for y in range(200, 900, 100):
            cv2.line(ruled, (100, y), (700, y), RED, 3)
        for x in (100, 280, 700):
            cv2.line(ruled, (x, 200), (x, 800), RED, 3)
        for name, page, lines in (("plain page", write(blank(), NAME), [NAME]),
                                  ("stamp on empty paper", stamp(write(blank(), OTHER)), [box(360, 270, 440, 298), OTHER]),
                                  ("written in red", write(blank(), NAME, RED), [NAME]),
                                  ("red label beside dark writing",
                                   write(write(blank(), label, RED), box(400, 290, 520, 350)), [NAME]),
                                  ("form printed in red", ruled, [OTHER]),
                                  ("grey page", stamp(write(blank(), NAME), ink=(120, 120, 120)), [NAME])):
            with self.subTest(name):
                self.untouched(page, lines)

    def test_a_red_thing_in_a_picture_is_not_a_stamp(self):
        page = write(blank(), OTHER)
        cv2.rectangle(page, (200, 150), (600, 550), (60, 70, 40), -1)
        cv2.circle(page, (400, 350), 80, RED, -1)
        cv2.circle(page, (400, 350), 15, (60, 20, 10), -1)
        self.untouched(page, [box(390, 330, 420, 360), OTHER])

    def test_the_red_table_a_page_lies_on_is_not_a_stamp(self):
        """In a photo it can show on every side or in one corner, and its outline takes in the lines of the page."""
        for sides, corners in (("all", [(60, 60), (740, 50), (750, 950), (50, 940)]),
                               ("top and right", [(-5, 120), (700, -5), (640, 1005), (-5, 1005)])):
            table = np.full((1000, 800), 255, np.uint8)
            cv2.fillConvexPoly(table, np.array(corners, np.int32), 0)
            page = write(write(blank(), NAME), OTHER)
            page[table > 0] = (150, 50, 55)
            with self.subTest(sides):
                self.untouched(page, [NAME, OTHER])
                stamped = stamp(page)
                found = stamps.over_writing(stamped, stamps.paper_around(stamped))
                self.assertEqual(len(found), 1)

    def test_a_stamp_away_from_every_line_is_left_alone(self):
        self.untouched(stamp(write(blank(), NAME)), [OTHER])

    def test_roi_redetects_only_around_the_stamp_and_maps_coordinates_back(self):
        page = stamp(write(write(blank(), NAME), OTHER))
        asked = []
        whole = box(288, 288, 522, 352)

        def detect(image):
            asked.append(image.shape[:2])
            # find the black strokes of NAME inside the cropped ROI (same offset as whole - roi_origin)
            ys, xs = np.where(image[..., 0] < 100)
            rx0, ry0 = int(NAME[0, 0] + 7) - int(xs.min()), int(NAME[0, 1] + 7) - int(ys.min())
            return [whole - np.array([rx0, ry0], np.float32)]

        _, found, parts = stamps.separate(page, [box(290, 290, 340, 350), box(330, 270, 520, 350), OTHER],
                                          detect, roi=True)
        self.assertEqual(len(asked), 1)
        self.assertLess(asked[0][0] * asked[0][1], page.shape[0] * page.shape[1] * 0.55)
        self.assertLines(found, [OTHER, whole])
        self.assertEqual(parts, [None, "over"])

    def test_roi_falls_back_to_full_page_when_stamps_cover_most_of_it(self):
        page = stamp(stamp(write(write(blank(), NAME), OTHER), centre=(120, 120)), centre=(680, 880))
        top = box(30, 80, 210, 150)
        bottom = box(590, 840, 770, 910)
        write(page, top)
        write(page, bottom)
        page = stamp(stamp(page, centre=(120, 120)), centre=(680, 880))
        asked = []

        def detect(image):
            asked.append(image.shape[:2])
            return [top, bottom]

        stamps.separate(page, [top, bottom], detect, roi=True)
        self.assertEqual(asked, [page.shape[:2]])


class Reading(unittest.TestCase):
    def test_a_line_under_a_stamp_is_for_a_person(self):
        """pp-ocr has no second reading to compare: the stamp alone marks the line. Places stay those of the page."""
        page = stamp(write(write(blank(), NAME), OTHER))
        engine = DualReadEngine.__new__(DualReadEngine)
        found = [[NAME, OTHER], [NAME, OTHER]]
        crops = []

        def read(images, banned=""):
            crops.extend(images)
            return [LineRead(text, (0.9,) * len(text)) for text in ("下", "上")]  # the line found again is the last

        def detector(image):
            if image.shape[:2] == page.shape[:2]:
                return found.pop()
            # ROI re-detection: translate NAME into crop-local coordinates using the ink strokes
            ys, xs = np.where(image[..., 0] < 100)
            rx0, ry0 = int(NAME[0, 0] + 7) - int(xs.min()), int(NAME[0, 1] + 7) - int(ys.min())
            return [NAME - np.array([rx0, ry0], np.float32)]

        for name, value in (("orientation", None), ("detector", detector),
                            ("reader_a", SimpleNamespace(read=read)), ("versions", dict),
                            ("config", SimpleNamespace(preprocess=SimpleNamespace(enlarge_below=0, deskew=False)))):
            setattr(engine, name, value)
        with unittest.mock.patch("pipeline.dual_read_engine.prepare",
                                 lambda image, options, turn: PreparedPage(image, np.eye(3), 0.0)):
            result = engine.read_single(page)
        self.assertEqual(result["review"], 1)
        self.assertEqual([(line["text"], line.get("status"), line.get("marked"), line.get("stamp"), line["bbox"])
                          for line in result["lines"]],
                         [("上", "review", "上", "over", [290, 290, 520, 350]), ("下", None, None, None, [290, 690, 520, 750])])
        self.assertLess(np.ptp(crops[1].astype(int), axis=2).max(), 12)  # no red is left in the crop


if __name__ == "__main__":
    unittest.main()
