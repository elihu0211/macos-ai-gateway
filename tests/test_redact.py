import io
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "ocr" / "examples"))

from PIL import Image  # noqa: E402

import redact  # noqa: E402
from aigw_client import InvalidResponse  # noqa: E402
from aigw_client.ocr import parse  # noqa: E402


def spans(text):
    return [(h.kind, text[h.start:h.end]) for h in redact.find(text)]


def line(text, x0=10, y0=20, step=10, height=12, status=None, chars=True):
    """A line whose characters are `step` pixels wide, left to right from x0."""
    out = {"text": text, "confidence": 0.9, "bbox": [x0, y0, x0 + step * len(text), y0 + height],
           "polygon": [], "vertical": False}
    if status:
        out["status"] = status
    if chars:
        out["chars"] = [{"text": c, "confidence": 0.9, "polygon": [[x0 + step * i, y0], [x0 + step * (i + 1), y0],
                                                                   [x0 + step * (i + 1), y0 + height], [x0 + step * i, y0 + height]]}
                        for i, c in enumerate(text)]
    return out


def reading(*lines, width=400, height=100, char_boxes=True):
    result = {"text": "\n".join(item["text"] for item in lines), "lines": list(lines), "width": width,
              "height": height, "engine": "pp-ocr", "seconds": 0.1}
    return parse({"choices": [{"message": {"content": json.dumps(result)}}]}, char_boxes=char_boxes)


class Detect(unittest.TestCase):
    def test_national_id_needs_its_check_digit(self):
        self.assertTrue(redact.valid_tw_id("A123456789"))
        self.assertTrue(redact.valid_tw_id("a123456789"))
        self.assertFalse(redact.valid_tw_id("A123456788"))
        self.assertFalse(redact.valid_tw_id("A323456789"))  # the second character is 1 or 2
        self.assertEqual(spans("身分證字號：A123456789"), [("tw_id", "A123456789")])
        self.assertEqual(spans("身分證字號：A123456788"), [])

    def test_every_letter_value_agrees_with_the_official_table(self):
        official = {"A": 10, "B": 11, "C": 12, "D": 13, "E": 14, "F": 15, "G": 16, "H": 17, "I": 34, "J": 18,
                    "K": 19, "L": 20, "M": 21, "N": 22, "O": 35, "P": 23, "Q": 24, "R": 25, "S": 26, "T": 27,
                    "U": 28, "V": 29, "W": 32, "X": 30, "Y": 31, "Z": 33}
        self.assertEqual(redact.ID_LETTERS, official)

    def test_full_width_and_expanding_characters_keep_their_place(self):
        self.assertEqual(spans("Ａ１２３４５６７８９"), [("tw_id", "Ａ１２３４５６７８９")])
        text = "㈱A123456789"  # NFKC turns the first character into three
        self.assertEqual([(h.start, h.end) for h in redact.find(text)], [(1, 11)])

    def test_phones(self):
        self.assertEqual(spans("0912-345-678"), [("phone", "0912-345-678")])
        self.assertEqual(spans("0912345678"), [("phone", "0912345678")])
        self.assertEqual(spans("+886 912 345 678"), [("phone", "+886 912 345 678")])
        self.assertEqual(spans("tel 02-2345-6789"), [("phone", "02-2345-6789")])

    def test_email(self):
        self.assertEqual(spans("a.b+c@ex-ample.com.tw"), [("email", "a.b+c@ex-ample.com.tw")])

    def test_card_needs_luhn(self):
        self.assertEqual(spans("4111 1111 1111 1111"), [("card", "4111 1111 1111 1111")])
        self.assertEqual(spans("4111 1111 1111 1112"), [])

    def test_labelled_values_hide_the_value_and_keep_the_label(self):
        self.assertEqual(spans("統編：12345678"), [("account", "12345678")])
        self.assertEqual(spans("銀行帳號 012-345-678901"), [("account", "012-345-678901")])
        self.assertEqual(spans("姓名：王小明"), [("name", "王小明")])

    def test_ordinary_text_is_left_alone(self):
        self.assertEqual(spans("Delivery note No.2026-1219"), [])
        self.assertEqual(spans("Weight 230 kg, checked"), [])
        self.assertEqual(spans("覆核完成"), [])


class Place(unittest.TestCase):
    def test_a_hit_paints_its_characters_and_nothing_else(self):
        # "ID:" is 3 characters of 10 px; the id is characters 3..12
        text = "ID:A123456789 ok"
        boxes, found = redact.boxes_of(reading(line(text)), pad=0)
        self.assertEqual(found, {"tw_id": 1})
        self.assertEqual(boxes, [(10 + 30, 20, 10 + 130, 32)])

    def test_padding_stays_inside_the_image(self):
        boxes, _ = redact.boxes_of(reading(line("A123456789", x0=0, y0=0), width=100, height=12), pad=5)
        self.assertEqual(boxes, [(0, 0, 100, 12)])

    def test_without_character_boxes_the_whole_line_goes(self):
        item = line("電話 0912-345-678", chars=False)
        boxes, found = redact.boxes_of(reading(item, char_boxes=False), pad=0)
        self.assertEqual(found, {"phone": 1})
        self.assertEqual(boxes, [tuple(item["bbox"])])

    def test_a_line_without_a_hit_is_not_painted(self):
        self.assertEqual(redact.boxes_of(reading(line("Weight 230 kg")))[0], [])

    def test_review_lines_are_painted_only_when_asked(self):
        page = reading(line("A1234S6789", status="review"))
        self.assertEqual(redact.boxes_of(page, pad=0)[0], [])
        self.assertEqual(redact.boxes_of(page, pad=0, mask_review=True)[0], [(10, 20, 110, 32)])


class Paint(unittest.TestCase):
    def png(self, size=(400, 100), mode="RGB", color="white"):
        buffer = io.BytesIO()
        Image.new(mode, size, color).save(buffer, "PNG")
        return Image.open(io.BytesIO(buffer.getvalue()))

    def test_the_data_is_gone_and_the_rest_is_untouched(self):
        page = self.png()
        out, found = redact.redact(page, reading(line("A123456789 ok")), pad=0)
        self.assertEqual(found, {"tw_id": 1})
        self.assertEqual(out.getpixel((50, 25)), (0, 0, 0))   # inside the id
        self.assertEqual(out.getpixel((150, 25)), (255, 255, 255))  # "ok"
        self.assertEqual(out.getpixel((50, 80)), (255, 255, 255))

    def test_nothing_of_the_original_travels_with_it(self):
        page = self.png(mode="RGBA", color=(255, 255, 255, 0))
        page.info["Comment"] = "A123456789"
        out, _ = redact.redact(page, reading(line("A123456789")), pad=0)
        self.assertEqual(out.mode, "RGB")
        self.assertEqual(out.info, {})
        buffer = io.BytesIO()
        out.save(buffer, "PNG")
        self.assertNotIn(b"A123456789", buffer.getvalue())

    def test_a_reading_of_another_size_is_refused(self):
        with self.assertRaises(InvalidResponse):
            redact.redact(self.png(size=(200, 100)), reading(line("A123456789")))

    def test_exif_orientation_is_applied_before_the_boxes_are_used(self):
        page = Image.new("RGB", (100, 400), "white")  # stored sideways ...
        exif = Image.Exif()
        exif[0x0112] = 6  # ... and turned upright by the viewer: 400 x 100
        buffer = io.BytesIO()
        page.save(buffer, "JPEG", exif=exif)
        out, _ = redact.redact(Image.open(io.BytesIO(buffer.getvalue())), reading(line("A123456789")), pad=0)
        self.assertEqual(out.size, (400, 100))


if __name__ == "__main__":
    unittest.main()
