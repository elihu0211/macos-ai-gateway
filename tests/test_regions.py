"""Sheets on top of one another, sticky notes and lines that lie on their side, on drawn pages with invented text."""
import pathlib
import sys
import unittest
import unittest.mock
from types import SimpleNamespace

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import notes, sheets  # noqa: E402
from pipeline.chars import char_quads  # noqa: E402
from pipeline.direction import Turned  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine, Segmented  # noqa: E402
from pipeline.layout import page_order  # noqa: E402
from pipeline.preprocessor import PreparedPage  # noqa: E402
from pipeline.regions import Regions  # noqa: E402
from recognizers.base import LineRead  # noqa: E402

BLACK, MINT = (45, 45, 50), (160, 235, 215)


def blank(height=1400, width=1000):
    return np.full((height, width, 3), 254, np.uint8)


def write(page, x0, y0, x1, height=24, ink=BLACK):
    """A row of strokes that look like characters to every rule here."""
    for x in range(x0, x1 - 12, 24):
        cv2.rectangle(page, (x, y0), (x + 14, y0 + height), ink, 3)
    return page


def text_page():
    page = blank()
    for y in range(80, 1300, 60):
        write(page, 60, y, 940)
    return page


def with_receipt(edge=12):
    """A receipt over the top left corner: its paper hides the rows, and its two edges are faint lines."""
    page = text_page()
    page[:600, :430] = 254
    page[:600, 430] = page[600, :431] = 254 - edge
    for y in range(100, 560, 70):
        write(page, 40, y, 380)
    return page


class Sheets(unittest.TestCase):
    def test_a_receipt_on_a_bill_is_found_by_its_edges(self):
        for name, page in (("a faint line", with_receipt()), ("a very faint line", with_receipt(5))):
            with self.subTest(name):
                (x0, y0, x1, y1), = sheets.find(page)
                self.assertEqual((x0, y0), (0, 0))
                self.assertLess(max(abs(x1 - 430), abs(y1 - 600)), 6)

    def test_what_is_no_sheet(self):
        ruled, pale = text_page(), blank()
        for ink, page in ((BLACK, ruled), ((236, 236, 236), pale)):
            for y in range(300, 901, 100):
                cv2.line(page, (100, y), (800, y), ink, 2)
            for x in (100, 330, 560, 800):
                cv2.line(page, (x, 300), (x, 900), ink, 2)
        for y in range(330, 900, 100):  # in the cells, close above the rulings
            for x in (120, 350, 580):
                write(pale, x, y + 40, x + 180)
        crease = text_page()
        crease[700, :] = 240
        nothing_cut = blank()
        nothing_cut[:600, 430] = nothing_cut[600, :431] = 240
        picture = text_page()
        picture[200:900, 80:520] = (70, 80, 90)
        picture[200:900, 80] = picture[200:900, 520] = picture[200, 80:521] = picture[900, 80:521] = 230
        frame = text_page()
        frame[200:700, 200:700] = 250
        frame[200:700, 200] = frame[200:700, 699] = frame[200, 200:700] = frame[699, 200:700] = 230
        for name, page in (("plain text", text_page()), ("dark rulings", ruled), ("pale rulings", pale),
                           ("a fold across the page", crease), ("a corner that cuts nothing off", nothing_cut),
                           ("a picture in a frame", picture), ("a printed frame", frame), ("a tiny image", blank(100, 100))):
            with self.subTest(name):
                self.assertEqual(sheets.find(page), [])


    def test_an_edge_among_many_like_it_proves_nothing(self):
        page = blank()
        for y in range(80, 1300, 60):
            write(page, 74, y, 434 if y < 600 else 940)  # the upper lines are short, as at the end of a paragraph
        page[:610, 430] = page[610, 430:] = 242
        self.assertEqual(len(sheets.find(page)), 1)  # on flat paper these two lines are the edges of a sheet
        # folds in the paper, or the stripes of a photographed screen: more lines like them on both sides
        for off in (-48, -32, -16, 16, 32, 48):
            page[:600, 430 + off] = np.minimum(page[:600, 430 + off], 242)
            page[610 + off, 440:] = np.minimum(page[610 + off, 440:], 242)
        self.assertEqual(sheets.find(page), [])


class Notes(unittest.TestCase):
    def test_a_note_is_found_also_when_it_slants_over_a_table(self):
        page = text_page()
        cv2.line(page, (700, 0), (700, 1399), BLACK, 3)
        corners = cv2.boxPoints(((650, 500), (300, 90), -10))
        cv2.fillConvexPoly(page, corners.astype(np.int32), MINT)
        write(page, 560, 490, 700, 18)
        found, = notes.find(page)
        self.assertLess(np.abs(found.mean(0) - (650, 500)).max(), 5)

    def test_what_is_no_note(self):
        header = blank()
        cv2.rectangle(header, (100, 300), (440, 350), MINT, -1)
        cv2.rectangle(header, (100, 300), (440, 350), BLACK, 2)
        open_header = blank()
        cv2.rectangle(open_header, (100, 300), (640, 350), MINT, -1)
        for x in (120, 320, 520):
            write(open_header, x, 312, x + 60)
        marker = text_page()
        marker[78:106, 60:400] = np.minimum(marker[78:106, 60:400], (250, 245, 120))
        photo = blank()
        cv2.circle(photo, (500, 500), 90, MINT, -1)
        highlight = blank()
        cv2.rectangle(highlight, (120, 200), (420, 250), (210, 230, 245), -1)
        write(highlight, 140, 212, 400, 22, (40, 70, 140))
        picture = blank()
        wash = np.linspace(70, 200, 320, dtype=np.uint8)
        picture[300:620, 200:520] = np.stack([np.broadcast_to(wash, (320, 320)),
                                             np.broadcast_to(wash[::-1, None], (320, 320)),
                                             np.full((320, 320), 90, np.uint8)], axis=2)
        bar = blank()
        cv2.rectangle(bar, (200, 400), (520, 455), (220, 60, 40), -1)
        code = blank()
        cv2.rectangle(code, (200, 400), (420, 620), (170, 210, 235), -1)
        for y in range(410, 610, 16):
            for x in range(210, 410, 16):
                if (x + y) // 16 % 2 == 0:
                    cv2.rectangle(code, (x, y), (x + 10, y + 10), (40, 70, 120), -1)
        seal = blank()
        cv2.rectangle(seal, (200, 400), (320, 520), (240, 190, 195), -1)
        for x in (225, 270):
            write(seal, x, 425, x + 30, 30, (254, 254, 254))
            write(seal, x, 470, x + 30, 30, (254, 254, 254))
        for name, page in (("a header with rulings", header), ("a header without", open_header), ("a marker pen", marker),
                           ("coloured paper", np.full((1400, 1000, 3), MINT, np.uint8)), ("something round", photo),
                           ("plain text", text_page()), ("a printed highlight", highlight), ("a photograph", picture),
                           ("a printed bar", bar), ("a QR code", code), ("a pale solid seal", seal)):
            with self.subTest(name):
                self.assertEqual(notes.find(page), [])


def box(x0, y0, x1, y1):
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32)


class Parts(unittest.TestCase):
    def test_a_plain_page_is_not_touched(self):
        page, asked = text_page(), []
        regions = Regions.of(page)
        self.assertFalse(regions)
        regions.detect(page, lambda image: asked.append(image) or [])
        self.assertIs(asked[0], page)
        self.assertEqual(len(asked), 1)

    def test_every_part_is_looked_at_alone(self):
        page = with_receipt()
        page[1000:1090, 600:900] = MINT
        regions, seen = Regions.of(page), []
        self.assertEqual((len(regions.upper), len(regions.notes)), (1, 1))

        def detector(image):
            seen.append(image)
            return [box(20, 20, 200, 50)]

        lines = regions.detect(page, detector)
        self.assertEqual([regions.place(line) for line in lines[1:]], [(2, None), (1, 1)])
        self.assertLess(254 - int(seen[0][:600, :420].min()), 3)  # nothing of the receipt is left on the bill
        self.assertGreater(int(seen[0][1000:1090, 600:900].min()), 250)
        self.assertLess(max(seen[1].shape[:2]), 640)

    def test_a_line_that_ends_at_the_receipt_is_cut_off(self):
        regions = Regions(upper=[box(0, 0, 430, 620)])
        self.assertEqual([regions.cut_off(line) for line in (
            box(434, 80, 940, 110), box(500, 80, 940, 110), box(60, 700, 940, 730), box(40, 100, 380, 130))],
            [True, False, False, False])


def line(name, x0, y0, x1, y1, **more):
    return {"text": name, "bbox": [x0, y0, x1, y1], **more}


class Order(unittest.TestCase):
    def test_sheets_then_what_runs_up_the_page_then_notes(self):
        page = [line("bill 2", 500, 200, 900, 230, sheet=1), line("receipt", 0, 100, 300, 130, sheet=2),
                line("note", 0, 0, 100, 30, sheet=1, note=1), line("bill 1", 500, 100, 900, 130, sheet=1),
                line("margin", 950, 100, 980, 600, sheet=1, upward=True)]
        self.assertEqual([part["text"] for part in page_order(page)], ["bill 1", "bill 2", "margin", "receipt", "note"])

    def test_a_sheet_at_an_angle_of_its_own_keeps_its_rows(self):
        def line(x, y, width, text, **more):  # on a sheet that climbs 1.5 pixels in 100 to the right
            corners = [(x, y), (x + width, y), (x + width, y + 40), (x, y + 40)]
            polygon = [(px, py - 0.015 * px) for px, py in corners]
            ys = [py for _, py in polygon]
            return {"text": text, "polygon": polygon, "bbox": [x, min(ys), x + width, max(ys)], **more}

        page = [line(100, 300, 280, "term"), line(450, 300, 540, "one day"), line(1030, 300, 240, "premium"),
                line(1280, 300, 45, "NT"), line(1370, 300, 160, "3,480"), line(100, 350, 280, "next"),
                line(1370, 350, 160, "last"), line(0, 0, 200, "receipt", sheet=2)]
        self.assertEqual([part["text"] for part in page_order(page[::-1])],
                         ["term", "one day", "premium", "NT", "3,480", "next", "last", "receipt"])


class Direction(unittest.TestCase):
    def test_lines_are_put_together_on_one_paper_only(self):
        page = write(write(write(text_page(), 60, 100, 300), 60, 160, 300), 60, 700, 300)
        regions = Regions(upper=[box(0, 0, 430, 600)], notes=[box(700, 0, 950, 300)])
        segmented = Segmented(PreparedPage(page, np.eye(3), 0.0), 0, regions, (page, page), (page, page))
        for at in (box(60, 100, 300, 124), box(60, 700, 300, 724), box(720, 80, 930, 104), box(60, 160, 300, 184),
                   box(60, 760, 300, 784)):
            segmented.add(at, None)
        segmented.stamped[3], segmented.upward[4] = "over", True
        reads = [LineRead(text, (0.9,)) for text in "甲乙丙丁戊"]
        asked = []

        def set_right(polygons, vertical, some):
            asked.append("".join(read.text for read in some))
            return Turned([1], [box(60, 160, 300, 184)]) if "丁" in asked[-1] else Turned([], [])

        engine = DualReadEngine.__new__(DualReadEngine)
        setattr(engine, "reader_a", SimpleNamespace(read=lambda crops, banned="": [LineRead("新", (0.9,))] * len(crops)))
        with unittest.mock.patch("pipeline.dual_read_engine.set_right", set_right):
            found, again, kept = engine._set_right(segmented, reads, "")
        self.assertEqual(sorted(asked), ["丙", "乙", "甲丁"])  # not 戊, which runs up the page
        self.assertEqual((kept, "".join(read.text for read in again)), ([0, 1, 2, 4], "甲乙丙戊新"))
        self.assertEqual((found.upward, found.stamped), ([False, False, False, True, False], [None] * 4 + ["over"]))


class Sideways(unittest.TestCase):
    def engine(self, polygons, up, down):
        """An engine whose reader A knows a crop by its first dark column: writing that runs up starts at the bottom."""
        engine = DualReadEngine.__new__(DualReadEngine)
        self.crops = []

        def read(images, banned=""):
            self.crops.append(images)
            return [(up if image[:, :image.shape[1] // 4].min() < 100 else down) for image in images]

        for name, value in (("orientation", None), ("detector", lambda image: polygons),
                            ("reader_a", SimpleNamespace(read=read)), ("versions", dict),
                            ("config", SimpleNamespace(preprocess=SimpleNamespace(enlarge_below=0, deskew=False)))):
            setattr(engine, name, value)
        return engine

    def read(self, engine, page):
        from recognizers.base import ReadOptions

        with unittest.mock.patch("pipeline.dual_read_engine.prepare",
                                 lambda image, options, turn: PreparedPage(image, np.eye(3), 0.0)):
            return engine.read_single(page, ReadOptions(char_boxes=True))["lines"]

    def page(self):
        page = blank()
        cv2.rectangle(page, (510, 560), (530, 590), BLACK, -1)  # the first character, at the bottom
        return page

    def test_a_line_that_runs_up_is_turned_for_every_reader(self):
        spans = ((0.0, 0.5), (0.5, 1.0))
        sure, unsure = LineRead("甲乙", (0.95, 0.95), spans), LineRead("口", (0.3,), ((0.0, 1.0),))
        found, = self.read(self.engine([box(500, 300, 540, 600)], sure, unsure), self.page())
        self.assertEqual((found["text"], found["upward"], found["vertical"]), ("甲乙", True, False))
        self.assertEqual(found["bbox"], [500, 300, 540, 600])
        self.assertEqual(found["polygon"][0], [500, 600])  # where the text begins
        self.assertEqual(self.crops[-1][0].shape[:2], (40, 300))
        first, second = (np.array(char["polygon"]) for char in found["chars"])
        self.assertGreater(first[:, 1].mean(), second[:, 1].mean())  # the first character is the lower one

    def test_a_column_stays_a_column(self):
        for name, up, down in (("as sure both ways", LineRead("甲乙", (0.9, 0.9)), LineRead("丙丁", (0.8, 0.8))),
                               ("not sure", LineRead("甲乙", (0.6, 0.6)), LineRead("丙", (0.1,))),
                               ("only dots", LineRead("••", (0.9, 0.9)), LineRead("•", (0.2,)))):
            with self.subTest(name):
                found, = self.read(self.engine([box(500, 300, 540, 600)], up, down), self.page())
                self.assertNotIn("upward", found)
                self.assertTrue(found["vertical"])
                self.assertEqual(found["polygon"][0], [500, 300])

    def test_character_boxes_follow_a_turned_polygon(self):
        turned = np.roll(box(500, 300, 540, 600), 1, axis=0)
        quad, = char_quads(turned, False, [(0.0, 0.1)])
        self.assertEqual((quad.min(0).tolist(), quad.max(0).tolist()), ([500, 570], [540, 600]))


if __name__ == "__main__":
    unittest.main()
