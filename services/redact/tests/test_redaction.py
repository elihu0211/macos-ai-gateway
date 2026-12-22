"""Finding personal data in a reading, placing the boxes, painting them.

    uv run --project services/redact python -m unittest discover -s services/redact/tests
"""
import importlib
import io
import json
import pathlib
import sys
import unittest
from collections import Counter
from typing import Any

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "clients" / "python" / "src"), str(ROOT / "services" / "redact" / "src")]

import redaction  # noqa: E402
from aigw_client import Line  # noqa: E402
from aigw_client.ocr import parse  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from redaction import Options, SizeMismatch, detect  # noqa: E402
from redaction.plan import regions_of, runs_up_or_down, text_findings  # noqa: E402


def spans(text, entities=redaction.ENTITIES):
    return [(h.kind, text[h.start:h.end]) for h in redaction.find(text, entities)]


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


def region(kind, box, score=0.9, text=""):
    return {"type": kind, "bbox": list(box), "score": score, "text": text}


def sideways(text, x0=50, y0=20, step=10, width=40):
    """A line that runs up the image, as on a page lying on its side: `step` px of height per character."""
    n = len(text)
    chars = [{"text": c, "confidence": 0.9, "polygon": [[x0, y0 + step * (n - i)], [x0, y0 + step * (n - i - 1)],
                                                         [x0 + width, y0 + step * (n - i - 1)],
                                                         [x0 + width, y0 + step * (n - i)]]} for i, c in enumerate(text)]
    return {"text": text, "confidence": 0.9, "bbox": [x0, y0, x0 + width, y0 + step * n], "polygon": [],
            "vertical": False, "chars": chars}


def reading(*lines, width=400, height=100, char_boxes=True, regions=()):
    result = {"text": "\n".join(item["text"] for item in lines), "lines": list(lines), "width": width,
              "height": height, "engine": "pp-ocr", "seconds": 0.1, "regions": list(regions)}
    return parse({"choices": [{"message": {"content": json.dumps(result)}}]}, char_boxes=char_boxes)


def boxes(findings):
    return [f.box for f in findings]


def counts(findings):
    return dict(Counter(f.kind for f in findings))


class Detect(unittest.TestCase):
    def test_national_id_needs_its_check_digit(self):
        self.assertTrue(redaction.valid_tw_id("A123456789"))
        self.assertTrue(redaction.valid_tw_id("a123456789"))
        self.assertFalse(redaction.valid_tw_id("A123456788"))
        self.assertFalse(redaction.valid_tw_id("A323456789"))  # the second character is 1 or 2
        self.assertEqual(spans("身分證字號：A123456789"), [("tw_id", "A123456789")])
        self.assertEqual(spans("身分證字號：A123456788"), [])

    def test_every_letter_value_agrees_with_the_official_table(self):
        # the table is data (rules.toml); this is the official one, and the check digit it gives for each letter
        official = {"A": 10, "B": 11, "C": 12, "D": 13, "E": 14, "F": 15, "G": 16, "H": 17, "I": 34, "J": 18,
                    "K": 19, "L": 20, "M": 21, "N": 22, "O": 35, "P": 23, "Q": 24, "R": 25, "S": 26, "T": 27,
                    "U": 28, "V": 29, "W": 32, "X": 30, "Y": 31, "Z": 33}
        for letter, value in official.items():
            tens, units = divmod(value, 10)
            partial = tens + units * 9 + 1 * 8 + sum(int(d) * w for d, w in zip("2345678", (7, 6, 5, 4, 3, 2, 1)))
            check = (-partial) % 10  # the first digit is 1, the next seven 2345678, the last is the check digit
            self.assertTrue(redaction.valid_tw_id(f"{letter}12345678{check}"), letter)
            self.assertFalse(redaction.valid_tw_id(f"{letter}12345678{(check + 1) % 10}"), letter)

    def test_full_width_and_expanding_characters_keep_their_place(self):
        self.assertEqual(spans("Ａ１２３４５６７８９"), [("tw_id", "Ａ１２３４５６７８９")])
        text = "㈱A123456789"  # NFKC turns the first character into three
        self.assertEqual([(h.start, h.end) for h in redaction.find(text)], [(1, 11)])

    def test_phones(self):
        self.assertEqual(spans("0912-345-678"), [("phone", "0912-345-678")])
        self.assertEqual(spans("0912345678"), [("phone", "0912345678")])
        self.assertEqual(spans("+886 912 345 678"), [("phone", "+886 912 345 678")])
        self.assertEqual(spans("tel 02-2345-6789"), [("phone", "02-2345-6789")])

    def test_phones_in_the_other_ways_they_are_written(self):
        self.assertEqual(spans("電話 (02) 2345 6789"), [("phone", "(02) 2345 6789")])
        self.assertEqual(spans("0800-123-456"), [("phone", "0800-123-456")])
        self.assertEqual(spans("04-2222-3333"), [("phone", "04-2222-3333")])
        self.assertEqual(spans("TEL:02 23456789 FAX:02 23456780"),
                         [("phone", "02 23456789"), ("phone", "02 23456780")])

    def test_numbers_that_are_not_phones_stay(self):
        for text in ("統一編號 04595257", "統編：12345678", "金額 NT$ 1,234,567 元", "2026/12/21", "民國115年12月21日",
                     "訂單編號 20261219001", "數量 12 單價 3,456 小計 41,472", "共 1234567890 元", "單價 91234567"):
            self.assertEqual(spans(text, ("phone",)), [], text)

    def test_email(self):
        self.assertEqual(spans("a.b+c@ex-ample.com.tw"), [("email", "a.b+c@ex-ample.com.tw")])

    def test_card_needs_luhn(self):
        self.assertEqual(spans("4111 1111 1111 1111"), [("card", "4111 1111 1111 1111")])
        self.assertEqual(spans("4111 1111 1111 1112"), [])

    def test_labelled_values_hide_the_value_and_keep_the_label(self):
        self.assertEqual(spans("銀行帳號 012-345-678901"), [("account", "012-345-678901")])
        self.assertEqual(spans("姓名：王小明"), [("name", "王小明")])

    def test_the_number_of_a_company_is_not_personal_data_and_stays(self):
        for text in ("統一編號：12345678", "統編 12345678", "公司統編：04595257 台北市"):
            self.assertEqual(spans(text, ("account",)), [], text)

    def test_a_resident_certificate_new_or_old(self):
        self.assertEqual(spans("居留證號：A800000014"), [("arc", "A800000014")])
        self.assertEqual(spans("B900000124"), [("arc", "B900000124")])  # the check digit alone is enough
        self.assertEqual(spans("B900000125"), [])
        self.assertEqual(spans("外僑居留證號碼 AB12345678"), [("arc", "AB12345678")])  # the old kind needs its label
        self.assertEqual(spans("AB12345678"), [])
        self.assertEqual(spans("A800000014", ("tw_id",)), [])  # a national ID has 1 or 2 there

    def test_a_passport_and_a_health_card_by_their_labels(self):
        self.assertEqual(spans("護照號碼：315123456"), [("passport", "315123456")])
        self.assertEqual(spans("護照 AB1234567"), [("passport", "AB1234567")])
        self.assertEqual(spans("護照號碼：申請中"), [])
        self.assertEqual(spans("健保卡號：0000 1234 5678"), [("health_card", "0000 1234 5678")])
        self.assertEqual(spans("健保IC卡號 000012345678"), [("health_card", "000012345678")])
        self.assertEqual(spans("健保卡號：12345"), [])

    def test_taiwan_addresses_from_the_county_down_to_the_floor(self):
        for address in ("台北市大安區忠孝東路四段123號5樓", "新北市板橋區文化路一段188巷20弄5號3樓之2",
                        "臺中市西屯區台灣大道三段99號", "南投縣埔里鎮中山路一段1號", "花蓮縣秀林鄉富世村中正路20號",
                        "新竹市東區光復路二段101號12樓", "高雄市左營區博愛二路777號"):
            self.assertEqual(spans(address), [("address", address)], address)

    def test_an_address_may_start_at_the_road_and_use_either_kind_of_numeral(self):
        self.assertEqual(spans("地址：中山路二段45號"), [("address", "中山路二段45號")])
        self.assertEqual(spans("忠孝東路4段12之3號"), [("address", "忠孝東路4段12之3號")])
        self.assertEqual(spans("中山路２段４５號"), [("address", "中山路２段４５號")])  # full-width digits

    def test_a_label_before_the_address_stays_unless_it_runs_into_the_road(self):
        self.assertEqual(spans("通訊地址：台北市中正區重慶南路一段122號"), [("address", "台北市中正區重慶南路一段122號")])
        # with no punctuation the road name may take a word or two of the label with it: more is painted, never less
        (_, found), = spans("收件地址中山路二段45號")
        self.assertTrue(found.endswith("中山路二段45號"))

    def test_what_is_not_a_home_address_is_left_alone(self):
        for text in ("高速公路2號出口", "鐵路3號", "道路4號", "第三號", "他走路過3號", "中山路", "台北市大安區"):
            self.assertEqual(spans(text, ("address",)), [], text)

    def test_ordinary_text_is_left_alone(self):
        self.assertEqual(spans("Delivery note No.2026-1219"), [])
        self.assertEqual(spans("Weight 230 kg, checked"), [])
        self.assertEqual(spans("覆核完成"), [])

    def test_only_the_asked_kinds_are_looked_for(self):
        text = "姓名：王小明 電話 0912-345-678 A123456789"
        self.assertEqual([kind for kind, _ in spans(text, ("phone",))], ["phone"])
        self.assertEqual([kind for kind, _ in spans(text, ("phone", "tw_id"))], ["phone", "tw_id"])
        self.assertEqual(spans(text, ()), [])

    def test_every_kind_a_caller_may_ask_for_has_a_pattern(self):
        self.assertEqual(set(redaction.ENTITIES), {"tw_id", "arc", "passport", "health_card", "phone", "email", "card", "account", "name", "address"})


SRC = ROOT / "services" / "redact" / "src"


def rules_file(directory, text):
    path = pathlib.Path(directory) / "extra.toml"
    path.write_text(text, encoding="utf-8")
    return path


PLATE = """
[fields]
names = ["車牌", "車號"]

[[rule]]
kind = "plate"
detector = "pattern"
pattern = '(?<![A-Z0-9])([A-Z]{3}-\\d{4})(?!\\d)'

[[rule]]
kind = "plate"
detector = "labelled"
labels = ["車牌(?:號碼)?"]
value = '[A-Z0-9]{2,4}-[A-Z0-9]{2,4}'
"""


class Rules(unittest.TestCase):
    """What is looked for is data: rules.toml, and the file REDACT_RULES_FILE names, which adds to it."""

    def setUp(self):
        import tempfile
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def load(self, text):
        return redaction.load_rules(rules_file(self.directory.name, text))

    def error(self, text):
        with self.assertRaises(redaction.RuleError) as raised:
            self.load(text)
        return str(raised.exception)

    def test_a_file_adds_a_kind_and_keeps_every_other(self):
        rules = self.load(PLATE)
        self.assertEqual(rules.entities[:len(redaction.ENTITIES)], redaction.ENTITIES)
        self.assertEqual(rules.entities[-1], "plate")
        text = "車牌 ABC-1234 姓名：王小明"
        found = [(h.kind, text[h.start:h.end]) for h in rules.find(text)]
        self.assertIn(("plate", "ABC-1234"), found)
        self.assertIn(("name", "王小明"), found)
        self.assertEqual(rules.find("ABC-1234", ("name",)), [])

    def test_a_file_adds_names_of_fields_and_a_labelled_value_pairs_by_cell(self):
        rules = self.load(PLATE)
        self.assertTrue(rules.is_label("車牌："))
        self.assertTrue(rules.is_label("車號"))
        self.assertFalse(detect.is_label("車號"))  # the rules of the service are not changed by a loaded set
        self.assertEqual(rules.label_kinds("車牌號碼："), ["plate"])
        self.assertEqual(rules.value_span("plate", "AB-1234"), (0, 7))
        self.assertIsNone(rules.value_span("plate", "申請中"))

    def test_a_file_can_add_a_check_of_its_own(self):
        rules = self.load("""
[checksum.sample]
letters = "AB"
first_value = 0
letter_weights = [1, 1]
weights = [1, 1]
modulus = 5

[[rule]]
kind = "sample"
detector = "pattern"
pattern = '([AB]\\d{2})'
check = "sample"
second = "0123456789"
""")
        # A is 0, and 1 + 4 is 5: a multiple of 5; B is 1, and 1 + 2 + 3 is 6: not
        self.assertEqual([(h.kind, h.start) for h in rules.find("A14 B23")], [("sample", 0)])

    def test_a_bad_rule_says_which_file_and_which_rule(self):
        message = self.error('[[rule]]\nkind = "a"\ndetector = "pattern"\npattern = "x"\n\n'
                             '[[rule]]\nkind = "b"\ndetector = "pattern"\npattern = "("\n')
        self.assertIn("extra.toml rule 2 (b)", message)
        self.assertIn("regular expression", message)

    def test_every_way_a_rule_can_be_wrong_is_refused_at_load(self):
        cases = {
            "detector = \"guess\"": "unknown detector",
            "detector = \"pattern\"": "`pattern` is missing",
            "detector = \"pattern\"\npattern = \"(a)(b)\"": "2 groups",
            "detector = \"pattern\"\npattern = \"a\"\ncheck = \"nope\"": "unknown check",
            "detector = \"pattern\"\npattern = \"a\"\ntypo = 1": "unknown key",
            "detector = \"phonenumbers\"\nregion = \"ZZ\"\nleniency = \"VALID\"": "unknown region",
            "detector = \"phonenumbers\"\nregion = \"TW\"\nleniency = \"LOOSE\"": "unknown leniency",
            "detector = \"labelled\"\nlabels = []\nvalue = \"a\"": "not empty",
            "detector = \"address\"": "is missing",
        }
        for body, expected in cases.items():
            message = self.error(f'[[rule]]\nkind = "x"\n{body}\n')
            self.assertIn(expected, message, body)
            self.assertIn("rule 1 (x)", message, body)

    def test_a_kind_is_a_plain_word(self):
        self.assertIn("lower-case", self.error('[[rule]]\nkind = "Bad Kind"\ndetector = "pattern"\npattern = "a"\n'))

    def test_a_file_cannot_replace_what_is_there(self):
        self.assertIn("there is a check of this name already", self.error(
            '[checksum.tw_id]\nletters = "A"\nfirst_value = 0\nletter_weights = [1, 1]\nweights = [1]\nmodulus = 2\n'))
        self.assertIn("unknown key separators", self.error('[fields]\nseparators = "-"\nnames = ["x"]\n'))

    def test_a_file_that_is_missing_or_not_toml_is_refused(self):
        with self.assertRaises(redaction.RuleError) as raised:
            redaction.load_rules(pathlib.Path(self.directory.name) / "absent.toml")
        self.assertIn("absent.toml", str(raised.exception))
        self.assertIn("not valid TOML", self.error("this is = = not toml"))

    def test_the_service_reads_the_file_named_in_the_environment_when_it_starts(self):
        import os
        import subprocess
        code = "import redaction; print(' '.join(redaction.ENTITIES))"

        def start(path):
            paths = [ROOT / "lib", SRC, ROOT / "clients" / "python" / "src"]
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths)), "REDACT_RULES_FILE": str(path)}
            return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)

        good = start(rules_file(self.directory.name, PLATE))
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertTrue(good.stdout.split()[-1] == "plate", good.stdout)
        bad = start(rules_file(self.directory.name, '[[rule]]\nkind = "a"\ndetector = "guess"\n'))
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("extra.toml rule 1 (a): unknown detector", bad.stderr)


class Place(unittest.TestCase):
    def test_a_hit_paints_its_characters_and_nothing_else(self):
        # "ID:" is 3 characters of 10 px; the id is characters 3..12
        found = text_findings(reading(line("ID:A123456789 ok")), Options(pad=0, slack=0))
        self.assertEqual(counts(found), {"tw_id": 1})
        self.assertEqual(boxes(found), [(10 + 30, 20, 10 + 130, 32)])
        self.assertEqual({f.source for f in found}, {"text"})

    def test_padding_stays_inside_the_image(self):
        page = reading(line("A123456789", x0=0, y0=0), width=100, height=12)
        self.assertEqual(boxes(text_findings(page, Options(pad=5, slack=0))), [(0, 0, 100, 12)])

    def test_the_ends_of_character_boxes_are_widened_by_a_share_of_the_line_thickness(self):
        page = reading(line("ID:A123456789", height=40))
        (found,) = text_findings(page, Options(pad=2, slack=0.25))  # 0.25 * 40 = 10 px beats the 2 px of padding ...
        self.assertEqual(found.box, (10 + 30 - 10, 20 - 2, 10 + 130 + 10, 20 + 40 + 2))  # ... along the line only
        (found,) = text_findings(page, Options(pad=12, slack=0.25))  # a larger pad still wins
        self.assertEqual(found.box[0], 10 + 30 - 12)

    def test_on_a_page_lying_on_its_side_the_widening_runs_up_and_down_the_image(self):
        # 13 characters, 40 px tall and 10 px apart, read from the bottom to the top: the id is 10 of them
        page = reading(sideways("ID:A123456789"), width=200, height=200)
        (found,) = text_findings(page, Options(pad=2, slack=0.25))  # 0.25 * 40 = 10 px along the text, 2 across it
        self.assertEqual(found.box, (50 - 2, 20 - 10, 50 + 40 + 2, 20 + 100 + 10))

    def test_without_character_boxes_the_whole_line_goes(self):
        item = line("電話 0912-345-678", chars=False)
        found = text_findings(reading(item, char_boxes=False), Options(pad=0))
        self.assertEqual(counts(found), {"phone": 1})
        self.assertEqual(boxes(found), [tuple(item["bbox"])])

    def test_a_line_without_a_hit_is_not_painted(self):
        self.assertEqual(text_findings(reading(line("Weight 230 kg")), Options()), [])

    def test_review_lines_are_painted_only_when_asked(self):
        page = reading(line("A1234S6789", status="review"))
        self.assertEqual(text_findings(page, Options(pad=0)), [])
        found = text_findings(page, Options(pad=0, mask_review=True))
        self.assertEqual((counts(found), boxes(found)), ({"review": 1}, [(10, 20, 110, 32)]))

    def test_a_review_line_that_also_holds_a_hit_is_one_hit_not_two_findings(self):
        page = reading(line("A123456789", status="review"))
        self.assertEqual(counts(text_findings(page, Options(pad=0, mask_review=True))), {"tw_id": 1})

    def test_no_entities_means_no_text_is_painted(self):
        self.assertEqual(text_findings(reading(line("A123456789")), Options(entities=())), [])
        only_phones = text_findings(reading(line("A123456789 0912-345-678")), Options(entities=("phone",)))
        self.assertEqual(counts(only_phones), {"phone": 1})


class Cells(unittest.TestCase):
    """A form keeps the label in one cell and the value in the next, so they are two lines of the reading."""

    def found(self, *lines, **options):
        return text_findings(reading(*lines, width=600, height=200), Options(pad=0, slack=0, **options))

    def test_the_value_to_the_right_of_a_label_cell_is_found_and_the_label_is_not(self):
        out = self.found(line("姓名：", x0=10, y0=20), line("王小明", x0=200, y0=20))
        self.assertEqual([(f.kind, f.box) for f in out], [("name", (200, 20, 230, 32))])
        out = self.found(line("護照號碼", x0=10, y0=20), line("315123456", x0=200, y0=22))  # a little lower
        self.assertEqual([(f.kind, f.box) for f in out], [("passport", (200, 22, 290, 34))])
        out = self.found(line("健保卡號：", x0=10), line("0000 1234 5678", x0=200))
        self.assertEqual(counts(out), {"health_card": 1})

    def test_a_reading_without_character_boxes_pairs_the_cells_too(self):
        # apple-vision gives no boxes for the characters: it used to fail on the first label of a form
        plain = reading(line("姓名：", x0=10, y0=20, chars=False), line("王小明", x0=200, y0=20, chars=False),
                        width=600, height=200, char_boxes=False)
        out = text_findings(plain, Options(pad=0, slack=0))
        self.assertEqual([(f.kind, f.box) for f in out], [("name", (200, 20, 230, 32))])  # the line, whole

    def test_a_tall_line_without_character_boxes_is_taken_for_one_that_runs_up_or_down(self):
        tall = reading(line("姓名：", x0=10, y0=20, chars=False), width=600, height=200, char_boxes=False).lines[0]
        self.assertFalse(runs_up_or_down(tall))
        upright = Line(text="姓名：", confidence=0.9, bbox=(10, 20, 22, 56), polygon=(), vertical=False, status=None,
                       marked=None, chars=None)
        self.assertTrue(runs_up_or_down(upright))

    def test_a_value_that_the_line_finds_by_itself_is_painted_once(self):
        out = self.found(line("居留證號：", x0=10), line("A800000014", x0=200))
        self.assertEqual([(f.kind, f.box) for f in out], [("arc", (200, 20, 300, 32))])

    def test_a_label_with_an_empty_cell_does_not_take_the_next_field(self):
        out = self.found(line("姓名：", x0=10, y0=20), line("備註", x0=10, y0=60), line("王小明", x0=200, y0=60))
        self.assertEqual(out, [])  # 王小明 is in the row of 備註, not of 姓名

    def test_a_row_of_headings_takes_the_values_under_them_and_never_a_heading(self):
        out = self.found(line("姓名", x0=10, y0=20), line("電話", x0=200, y0=20), line("王小明", x0=10, y0=50))
        self.assertEqual([(f.kind, f.box) for f in out], [("name", (10, 50, 40, 62))])
        self.assertEqual(self.found(line("姓名", x0=10), line("電話", x0=200)), [])  # nothing under them

    def test_what_is_not_the_shape_of_the_value_is_left_alone(self):
        self.assertEqual(self.found(line("姓名：", x0=10), line("尚未填寫的欄位", x0=200)), [])  # too long for a name
        self.assertEqual(self.found(line("護照號碼：", x0=10), line("無", x0=200)), [])
        self.assertEqual(self.found(line("姓名：", x0=10), line("王小明", x0=200), entities=("phone",)), [])

    def test_a_label_does_not_reach_across_the_page_or_up(self):
        self.assertEqual(self.found(line("王小明", x0=10, y0=20), line("姓名：", x0=200, y0=20)), [])  # value is left
        self.assertEqual(self.found(line("姓名：", x0=10, y0=20), line("王小明", x0=10, y0=100)), [])  # not beside, no heading row


class Snap(unittest.TestCase):
    """A box that ends a few pixels short of its characters is widened to take in what sticks out."""

    def page(self, *inks):
        page = Image.new("RGB", (400, 100), "white")
        draw = ImageDraw.Draw(page)
        for box in inks:
            draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill="black")  # the end of a box is not in it
        return page

    def found(self, page):
        (finding,) = redaction.analyze(page, reading(line("A123456789")), Options(pad=0, slack=0))
        return finding.box

    def test_ink_that_sticks_out_at_the_ends_is_taken_in(self):
        self.assertEqual(self.found(self.page((7, 20, 113, 32))), (7, 20, 113, 32))  # three pixels each side

    def test_a_box_that_is_right_stays_and_so_does_a_clean_margin(self):
        self.assertEqual(self.found(self.page((10, 20, 110, 32))), (10, 20, 110, 32))
        self.assertEqual(self.found(self.page((10, 20, 110, 32), (125, 20, 130, 32))), (10, 20, 110, 32))  # a gap

    def test_a_ruled_line_beside_the_value_is_not_part_of_it(self):
        self.assertEqual(self.found(self.page((10, 20, 110, 32), (110, 0, 112, 100))), (10, 20, 110, 32))  # touching it
        self.assertEqual(self.found(self.page((10, 20, 112, 32), (113, 0, 115, 100))), (10, 20, 112, 32))  # after ink

    def test_it_never_goes_further_than_the_limit(self):
        self.assertEqual(self.found(self.page((10, 20, 140, 32))), (10, 20, 120, 32))


class Paint(unittest.TestCase):
    def png(self, size=(400, 100), mode="RGB", color: str | tuple[int, ...] = "white"):
        buffer = io.BytesIO()
        Image.new(mode, size, color).save(buffer, "PNG")
        return Image.open(io.BytesIO(buffer.getvalue()))

    def test_the_data_is_gone_and_the_rest_is_untouched(self):
        out, found = redaction.redact(self.png(), reading(line("A123456789 ok")), Options(pad=0, slack=0))
        self.assertEqual(counts(found), {"tw_id": 1})
        self.assertEqual(out.getpixel((50, 25)), (0, 0, 0))   # inside the id
        self.assertEqual(out.getpixel((150, 25)), (255, 255, 255))  # "ok"
        self.assertEqual(out.getpixel((50, 80)), (255, 255, 255))

    def test_nothing_of_the_original_travels_with_it(self):
        page = self.png(mode="RGBA", color=(255, 255, 255, 0))
        page.info["Comment"] = "A123456789"
        out, _ = redaction.redact(page, reading(line("A123456789")), Options(pad=0, slack=0))
        self.assertEqual(out.mode, "RGB")
        self.assertEqual(out.info, {})
        buffer = io.BytesIO()
        out.save(buffer, "PNG")
        self.assertNotIn(b"A123456789", buffer.getvalue())

    def test_a_reading_of_another_size_is_refused(self):
        with self.assertRaises(SizeMismatch):
            redaction.redact(self.png(size=(200, 100)), reading(line("A123456789")))
        with self.assertRaises(SizeMismatch):
            redaction.analyze(self.png(size=(200, 100)), reading(line("A123456789")))

    def test_exif_orientation_is_applied_before_the_boxes_are_used(self):
        page = Image.new("RGB", (100, 400), "white")  # stored sideways ...
        exif = Image.Exif()
        exif[0x0112] = 6  # ... and turned upright by the viewer: 400 x 100
        buffer = io.BytesIO()
        page.save(buffer, "JPEG", exif=exif)
        out, _ = redaction.redact(Image.open(io.BytesIO(buffer.getvalue())), reading(line("A123456789")),
                                  Options(pad=0))
        self.assertEqual(out.size, (400, 100))

    def test_analysing_finds_what_painting_would_without_painting(self):
        page = self.png()
        found = redaction.analyze(page, reading(line("A123456789 ok")), Options(pad=0, slack=0))
        self.assertEqual(boxes(found), [(10, 20, 110, 32)])
        self.assertEqual(page.getpixel((50, 25)), (255, 255, 255))


def paper(size=(400, 100), colour=(243, 238, 224), noise=0, seed=7):
    """A page of paper, with grain when `noise` is above 0."""
    import numpy as np

    page = np.full((size[1], size[0], 3), colour, np.int16)
    if noise:
        page += np.random.default_rng(seed).integers(-noise, noise + 1, page.shape, dtype=np.int16)
    return Image.fromarray(np.clip(page, 0, 255).astype(np.uint8))


class Erase(unittest.TestCase):
    """The other way to erase: what is left looks like the paper around it."""

    def drawn(self, page, box=(40, 30, 160, 60), ink=(20, 20, 30)):
        ImageDraw.Draw(page).rectangle((box[0] + 4, box[1] + 4, box[2] - 4, box[3] - 4), fill=ink)  # the "text"
        return box

    def mean(self, image, box):
        import numpy as np

        x0, y0, x1, y1 = box
        return np.asarray(image)[y0:y1, x0:x1].reshape(-1, 3).mean(axis=0)

    def test_flat_paper_is_filled_with_its_own_colour_and_the_rest_is_untouched(self):
        page = paper()
        box = self.drawn(page)
        out = redaction.erase(page, [box])
        self.assertEqual({out.getpixel(p) for p in ((50, 40), (100, 45), (155, 55))}, {(243, 238, 224)})
        self.assertEqual(out.getpixel((10, 10)), (243, 238, 224))
        before, after = page.copy(), out
        ImageDraw.Draw(before).rectangle(box, fill=(243, 238, 224))
        self.assertEqual(before.tobytes(), after.tobytes())  # nothing outside the box changed

    def test_grainy_paper_comes_out_the_same_shade_and_no_darker_than_its_grain(self):
        page = paper(noise=8)
        box = self.drawn(page)
        out = redaction.erase(page, [box])
        import numpy as np

        inside = np.asarray(out)[box[1]:box[3], box[0]:box[2]]
        self.assertLess(abs(float(self.mean(out, box)[0]) - 243), 3)
        self.assertGreater(int(inside.min()), 243 - 40)  # no trace of the ink, which was 20

    def test_a_shaded_background_is_carried_across_the_hole(self):
        import numpy as np

        ramp = np.tile(np.linspace(120, 250, 400, dtype=np.uint8), (100, 1))
        page = Image.fromarray(np.stack([ramp, ramp, ramp], axis=-1))
        box = self.drawn(page, box=(150, 30, 250, 60), ink=(0, 0, 0))
        out = np.asarray(redaction.erase(page, [box])).astype(int)
        expected = np.asarray(Image.fromarray(np.stack([ramp] * 3, axis=-1))).astype(int)
        hole = (slice(30, 60), slice(150, 250))
        self.assertLess(abs(out[hole] - expected[hole]).mean(), 12)  # still the slope, not a flat patch or a smear

    def test_what_is_next_to_the_box_does_not_leak_in_and_another_hole_is_not_sampled(self):
        page = paper()
        left = self.drawn(page, box=(20, 30, 120, 60))
        right = self.drawn(page, box=(122, 30, 220, 60))  # two fields side by side, both to be erased
        out = redaction.erase(page, [left, right])
        self.assertEqual({out.getpixel(p) for p in ((30, 40), (110, 50), (130, 40), (210, 50))}, {(243, 238, 224)})

    def test_a_line_of_the_form_outside_the_box_stays(self):
        page = paper()
        ImageDraw.Draw(page).line((0, 75, 399, 75), fill=(40, 40, 40), width=2)
        box = self.drawn(page)
        out = redaction.erase(page, [box])
        self.assertEqual(out.getpixel((100, 75)), (40, 40, 40))

    def test_a_box_beyond_the_page_or_with_no_paper_around_it_still_goes(self):
        page = Image.new("RGB", (60, 40), (0, 0, 0))
        out = redaction.erase(page, [(-10, -10, 100, 100)])  # the whole page, so nothing to sample
        self.assertEqual(set(out.get_flattened_data()), {(255, 255, 255)})
        self.assertEqual(redaction.erase(paper((60, 40)), [(30, 30, 30, 35)]).size, (60, 40))  # empty box

    def test_it_is_built_from_pixels_alone(self):
        page = paper().convert("RGBA")
        page.info["Comment"] = "A123456789"
        out = redaction.erase(page, [(40, 30, 160, 60)])
        self.assertEqual((out.mode, out.info), ("RGB", {}))

    def test_redact_with_the_background_fill_leaves_no_black_and_no_trace(self):
        page = paper(noise=5)
        out, found = redaction.redact(page, reading(line("A123456789 ok")), Options(pad=2, slack=0, fill="background"))
        self.assertEqual(counts(found), {"tw_id": 1})
        x0, y0, x1, y1 = found[0].box
        import numpy as np

        self.assertGreater(int(np.asarray(out)[y0:y1, x0:x1].min()), 200)  # paper, with its grain
        black, _ = redaction.redact(page, reading(line("A123456789 ok")), Options(pad=2, slack=0))
        self.assertEqual(black.getpixel((x0 + 5, y0 + 5)), (0, 0, 0))  # the default is still black

    def test_an_unknown_fill_is_refused(self):
        with self.assertRaises(ValueError):
            redaction.paint(paper(), [(0, 0, 10, 10)], "white")


PAPER, RULE, DARK = (243, 238, 224), (30, 30, 30), (20, 20, 20)


def form():
    """A cell of a table on paper: two lines across the page (rows 60-61 and 120-121), three down it (columns 20-21,
    200-201 and 380-381), and nothing in it yet."""
    page = paper((400, 160))
    draw = ImageDraw.Draw(page)
    for y in (60, 120):
        draw.rectangle((20, y, 380, y + 1), fill=RULE)
    for x in (20, 200, 380):
        draw.rectangle((x, 60, x + 1, 121), fill=RULE)
    return page


def write(page, top, bottom, left=210, right=310):
    """Something that looks like writing, which is thin strokes, from `top` to `bottom`."""
    draw = ImageDraw.Draw(page)
    for x in range(left, right, 6):
        draw.rectangle((x, top, x + 2, bottom), fill=DARK)


def cell_reading():
    """The OCR's reading of the value that is written in `form`: ten characters, 10 px each, from x=210."""
    return reading(line("A123456789", x0=210, y0=64, step=10, height=12), width=400, height=160)


class TableLines(unittest.TestCase):
    """The lines of a table belong to the form, not to the value that is written in it."""

    def written(self):
        page = form()
        write(page, 64, 76)
        return page

    def test_the_lines_of_a_table_are_found_and_text_is_not_one(self):
        from redaction.rulings import rulings

        page = paper((400, 160))
        draw = ImageDraw.Draw(page)
        draw.rectangle((20, 30, 200, 31), fill=RULE)                      # a line across
        draw.rectangle((300, 40, 301, 140), fill=RULE)                    # a line down
        draw.rectangle((20, 60, 120, 72), fill=DARK)                      # a block of ink, as heavy type is
        draw.rectangle((330, 30, 340, 31), fill=RULE)                     # a stroke too short to be a line
        draw.rectangle((20, 100, 200, 101), fill=(200, 30, 30))           # a red line is a stamp's frame
        lines = rulings(page)
        self.assertTrue(lines.horizontal[30, 100] and not lines.vertical[30, 100])
        self.assertTrue(lines.vertical[90, 300] and not lines.horizontal[90, 300])
        self.assertFalse(lines.both[66, 60])
        self.assertFalse(lines.both[30, 335])
        self.assertFalse(lines.both[100, 100])
        self.assertFalse(lines.both[10, 10])

    def test_a_light_grey_line_counts_too(self):
        from redaction.rulings import rulings

        page = paper((400, 160), colour=(255, 255, 255))
        ImageDraw.Draw(page).rectangle((20, 50, 380, 51), fill=(221, 221, 221))
        self.assertTrue(rulings(page).horizontal[50, 200])

    def test_the_margin_of_a_box_stops_at_a_line_and_does_not_go_over_it_into_the_next_cell(self):
        found = redaction.analyze(self.written(), cell_reading(), Options(pad=6, slack=0))
        (finding,) = found
        x0, y0, x1, y1 = finding.box
        self.assertEqual((x0, x1, y1), (204, 316, 82))  # the other sides have room: the margin is as asked
        self.assertEqual(y0, 63)  # asked for 58, but the line is at 60 and 61: stops just under it

    def test_with_black_the_line_and_the_cell_above_it_are_untouched(self):
        page = self.written()
        out, _ = redaction.redact(page, cell_reading(), Options(pad=6, slack=0))
        before, after = np.asarray(page), np.asarray(out)
        self.assertTrue((after[64:77, 210:311][:, ::6] == 0).all())  # the value is gone
        self.assertTrue((after[:63] == before[:63]).all())  # the line and everything above it

    def test_with_background_the_line_and_the_cell_above_it_are_untouched(self):
        page = self.written()
        out, _ = redaction.redact(page, cell_reading(), Options(pad=6, slack=0, fill="background"))
        before, after = np.asarray(page), np.asarray(out)
        self.assertTrue((after[64:77, 210:311] == PAPER).all())
        self.assertTrue((after[:63] == before[:63]).all())

    def test_a_line_that_goes_through_the_value_is_kept_and_the_value_is_not(self):
        for fill in ("black", "background"):
            page = form()
            write(page, 52, 70)  # the writing runs over the line at rows 60-61
            reading_over = reading(line("A123456789", x0=210, y0=52, step=10, height=18), width=400, height=160)
            out, _ = redaction.redact(page, reading_over, Options(pad=4, slack=0, fill=fill))
            after = np.asarray(out)
            self.assertTrue((after[60:62, 206:314] == np.asarray(page)[60:62, 206:314]).all(), fill)
            self.assertTrue((after[60:62, 206:314] < 60).all(), fill)  # the line goes on across the box, dark as it was
            self.assertEqual(after[50, 250].tolist(), [0, 0, 0] if fill == "black" else list(PAPER))
            self.assertTrue((after[56:59, 206:314][:, ::6] == (0 if fill == "black" else PAPER)).all(), fill)  # it is gone

    def test_a_line_that_begins_and_ends_inside_the_box_is_part_of_what_is_erased(self):
        page = self.written()
        ImageDraw.Draw(page).rectangle((214, 69, 300, 70), fill=DARK)  # struck through
        out, _ = redaction.redact(page, cell_reading(), Options(pad=2, slack=0))
        self.assertTrue((np.asarray(out)[69:71, 214:301] == 0).all())

    def test_a_seal_is_painted_over_the_lines_under_it(self):
        page = form()
        found = reading(line("ok"), regions=[region("seal", (190, 70, 215, 100))], width=400, height=160)
        out, _ = redaction.redact(page, found, Options(pad=0, visual=("seal",)), must_not_look)
        self.assertEqual(out.getpixel((200, 85)), (0, 0, 0))  # a seal is not a value in a cell: all of it goes

    def test_what_is_kept_is_only_ever_inside_a_box_of_text(self):
        from redaction.rulings import protected, rulings

        page = form()
        lines = rulings(page)
        keep = protected(lines, [(190, 70, 215, 100)])
        self.assertTrue(keep[85, 200] and keep[85, 201])  # the line down is the table's, wherever the box is
        self.assertFalse(keep[85, 210])
        self.assertFalse(protected(lines, [(100, 70, 150, 100)]).any())  # no line there at all


class Ripple(unittest.TestCase):
    """What a JPEG leaves around a stroke, a few pixels beyond the box, is a shadow of the writing."""

    box = (60, 40, 140, 60)

    def page(self):
        page = paper((200, 100))
        ImageDraw.Draw(page).rectangle((60, 40, 139, 59), fill=DARK)  # the ink is the box, and ends where it ends
        return page

    def test_faint_ripple_around_the_box_is_made_paper_too(self):
        page = self.page()
        pixels = page.load()
        assert pixels is not None
        for x in range(58, 144):  # faint ink along two sides of the box, the ripple of the strokes
            for y in (38, 39):
                pixels[x, y] = (229, 224, 210)
        for y in range(40, 60):
            for x in (58, 59):
                pixels[x, y] = (229, 224, 210)
        out = redaction.erase(page, [self.box])
        for x, y in ((100, 38), (100, 39), (58, 50), (59, 50)):
            self.assertEqual(out.getpixel((x, y)), PAPER)

    def test_it_stops_beyond_the_reach_and_at_ink_so_a_neighbour_is_not_touched(self):
        page = self.page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((145, 20, 146, 80), fill=RULE)  # a line 5 px from the box
        pixels = page.load()
        assert pixels is not None
        faint = (229, 224, 210)
        for x, y in ((100, 31), (100, 69), (143, 50)):  # beyond the reach; and next to a line, which is its soft edge
            pixels[x, y] = faint
        out = redaction.erase(page, [self.box])
        for x, y in ((100, 31), (100, 69), (143, 50)):
            self.assertEqual(out.getpixel((x, y)), faint, (x, y))
        self.assertEqual(out.getpixel((145, 50)), RULE)

    def test_a_light_line_beside_the_box_is_left_when_the_caller_knows_it_is_one(self):
        from redaction.rulings import rulings

        page = paper((200, 100), colour=(255, 255, 255))
        draw = ImageDraw.Draw(page)
        draw.rectangle((60, 40, 139, 59), fill=DARK)
        draw.rectangle((30, 62, 170, 62), fill=(222, 222, 222))  # a light line, 3 px under the box
        lines = rulings(page).both
        self.assertTrue(lines[62, 100])
        self.assertEqual(redaction.erase(page, [self.box], None, lines).getpixel((100, 62)), (222, 222, 222))
        self.assertEqual(redaction.erase(page, [self.box]).getpixel((100, 62)), (255, 255, 255))  # not known: it is ripple

    def test_the_grain_of_the_paper_is_not_taken_for_ripple(self):
        page = paper((200, 100), noise=8)
        ImageDraw.Draw(page).rectangle((60, 40, 139, 59), fill=DARK)
        out = redaction.erase(page, [self.box])
        x0, y0, x1, y1 = self.box
        ring = np.zeros((100, 200), bool)
        ring[y0 - 4:y1 + 4, x0 - 4:x1 + 4] = True
        ring[y0:y1, x0:x1] = False
        self.assertTrue((np.asarray(out)[ring] == np.asarray(page)[ring]).all())


def must_not_look(*_):
    raise AssertionError("the detector was asked for something no one wanted")


class Visual(unittest.TestCase):
    page = Image.new("RGB", (400, 100), "white")

    def test_only_the_asked_kinds_of_region_are_painted(self):
        page = reading(line("ok"), regions=[
            region("seal", (10, 10, 50, 50)), region("image", (100, 10, 150, 60)),
            region("header_image", (200, 10, 250, 60)), region("text", (0, 0, 400, 100)),
            region("table", (0, 0, 10, 10))])
        self.assertEqual(regions_of(page, ("seal",)), [("seal", (10, 10, 50, 50))])
        self.assertEqual(regions_of(page, ("image",)), [("image", (100, 10, 150, 60)), ("image", (200, 10, 250, 60))])
        self.assertEqual(regions_of(page, ()), [])
        self.assertEqual(regions_of(page, ("faces", "barcodes")), [])

    def test_a_seal_is_painted_and_the_detector_is_left_alone(self):
        page = reading(line("ok"), regions=[region("seal", (100, 20, 140, 60))])
        out, found = redaction.redact(self.page, page, Options(pad=2, visual=("seal",)), must_not_look)
        self.assertEqual(counts(found), {"seal": 1})
        self.assertEqual([f.source for f in found], ["layout"])
        self.assertEqual(out.getpixel((120, 40)), (0, 0, 0))
        self.assertEqual(out.getpixel((98, 40)), (0, 0, 0))     # the padding
        self.assertEqual(out.getpixel((96, 40)), (255, 255, 255))

    def test_regions_are_ignored_unless_asked_for(self):
        page = reading(line("ok"), regions=[region("seal", (100, 20, 140, 60))])
        out, found = redaction.redact(self.page, page, Options(), must_not_look)
        self.assertEqual(found, [])
        self.assertEqual(out.getpixel((120, 40)), (255, 255, 255))

    def test_faces_and_barcodes_come_from_the_detector_and_a_face_gets_a_wider_margin(self):
        asked = []

        def detect(image, kinds):
            asked.append(list(kinds))
            return [("faces", (100, 20, 140, 60)), ("barcodes", (200, 20, 240, 60))]

        out, found = redaction.redact(self.page, reading(line("ok")), Options(pad=4, visual=("faces", "barcodes")), detect)
        self.assertEqual(asked, [["faces", "barcodes"]])
        self.assertEqual(counts(found), {"faces": 1, "barcodes": 1})
        self.assertEqual({f.source for f in found}, {"vision"})
        self.assertEqual(out.getpixel((92, 40)), (0, 0, 0))       # 40 px face: 8 px margin
        self.assertEqual(out.getpixel((90, 40)), (255, 255, 255))
        self.assertEqual(out.getpixel((196, 40)), (0, 0, 0))      # barcode: the padding only
        self.assertEqual(out.getpixel((194, 40)), (255, 255, 255))

    def test_the_detector_is_asked_only_for_what_was_wanted(self):
        asked = []

        def detect(image, kinds):
            asked.append(list(kinds))
            return []

        redaction.redact(self.page, reading(line("ok")), Options(visual=("barcodes", "seal")), detect)
        self.assertEqual(asked, [["barcodes"]])

    def test_a_detector_that_cannot_run_stops_everything(self):
        def detect(image, kinds):
            raise redaction.NoVision("no Vision here")

        with self.assertRaises(redaction.NoVision):
            redaction.redact(self.page, reading(line("A123456789")), Options(visual=("faces",)), detect)

    def test_vision_boxes_become_pixels_from_the_top_left(self):
        self.assertEqual(redaction.from_vision(0.125, 0.25, 0.5, 0.25, 800, 400), (100, 200, 500, 300))
        self.assertEqual(redaction.from_vision(-0.01, -0.01, 1.1, 1.1, 100, 100), (0, 0, 100, 100))

    def test_what_a_caller_may_ask_for_is_what_is_implemented(self):
        self.assertEqual(redaction.VISUAL, ("seal", "image", "red_seal", "faces", "barcodes"))


def seal_page(size=(1000, 700), centre=(700, 200), radius=90, colour=(205, 25, 30), shape="round"):
    """A white page with a red seal: a ring (or a square frame), and strokes inside it that do not touch it."""
    import cv2
    import numpy as np

    page = np.full((size[1], size[0], 3), 255, np.uint8)
    cx, cy = centre
    draw = tuple(int(c) for c in colour)
    if shape == "round":
        cv2.circle(page, (cx, cy), radius, draw, 6)
    else:
        cv2.rectangle(page, (cx - radius, cy - radius), (cx + radius, cy + radius), draw, 6)
    for dx in (-radius // 2, radius // 4):  # the characters of the name
        cv2.rectangle(page, (cx + dx, cy - radius // 2), (cx + dx + radius // 4, cy + radius // 2), draw, -1)
    return Image.fromarray(page), (cx - radius - 3, cy - radius - 3, cx + radius + 3, cy + radius + 3)


class Colour(unittest.TestCase):
    def inside(self, found, expected, slack=6):
        self.assertEqual(len(found), 1, found)
        self.assertTrue(all(abs(a - b) <= slack for a, b in zip(found[0], expected)), (found, expected))

    def test_a_round_and_a_square_seal_are_found_where_they_are(self):
        for shape in ("round", "square"):
            page, expected = seal_page(shape=shape)
            self.inside(redaction.red_boxes(page), expected)

    def test_a_pale_seal_is_still_red_but_orange_and_blue_ink_are_not(self):
        self.inside(redaction.red_boxes(seal_page(colour=(215, 110, 115))[0]), seal_page()[1])  # a faded stamp
        self.assertEqual(redaction.red_boxes(seal_page(colour=(255, 140, 0))[0]), [])  # orange
        self.assertEqual(redaction.red_boxes(seal_page(colour=(20, 40, 200))[0]), [])  # blue
        self.assertEqual(redaction.red_boxes(seal_page(colour=(20, 20, 20))[0]), [])  # black

    def test_skin_and_wood_are_not_red_ink(self):
        for colour in ((224, 172, 138), (150, 90, 60), (120, 70, 40)):  # skin, a light and a dark brown
            self.assertEqual(redaction.red_boxes(seal_page(colour=colour)[0]), [], colour)

    def test_a_page_with_no_red_has_nothing(self):
        self.assertEqual(redaction.red_boxes(Image.new("RGB", (800, 600), "white")), [])

    def test_a_line_of_red_text_or_a_speck_is_too_small_or_too_long_to_be_a_stamp(self):
        import cv2
        import numpy as np

        page = np.full((700, 1000, 3), 255, np.uint8)
        cv2.rectangle(page, (50, 50), (600, 78), (205, 25, 30), -1)  # a line of red text
        cv2.rectangle(page, (50, 300), (66, 316), (205, 25, 30), -1)  # a speck
        self.assertEqual(redaction.red_boxes(Image.fromarray(page)), [])

    def test_two_seals_are_two_boxes_and_a_star_inside_a_ring_is_not_a_third(self):
        page, _ = seal_page(centre=(250, 200))
        second, _ = seal_page(centre=(700, 450), shape="square")
        both = Image.fromarray(np.minimum(np.asarray(page), np.asarray(second)))
        self.assertEqual(len(redaction.red_boxes(both)), 2)

    def test_the_boxes_are_in_pixels_of_the_page_however_large_it_is(self):
        page, expected = seal_page(size=(4000, 2800), centre=(2800, 800), radius=360)
        self.inside(redaction.red_boxes(page), expected, slack=16)

    def test_a_red_seal_is_painted_and_nothing_else_is_asked_of_the_detectors(self):
        page, (x0, y0, x1, y1) = seal_page()
        out, found = redaction.redact(page, reading(line("ok"), width=1000, height=700),
                                      Options(pad=4, visual=("red_seal",)), must_not_look)
        self.assertEqual((counts(found), [f.source for f in found]), ({"red_seal": 1}, ["color"]))
        self.assertEqual(out.getpixel(((x0 + x1) // 2, (y0 + y1) // 2)), (0, 0, 0))
        self.assertEqual(out.getpixel((100, 600)), (255, 255, 255))

    def test_without_the_kind_nothing_red_is_touched(self):
        page, (x0, y0, x1, y1) = seal_page()
        out, found = redaction.redact(page, reading(line("ok"), width=1000, height=700), Options(), must_not_look)
        self.assertEqual(found, [])
        self.assertEqual(out.getpixel((x0 + 3, y0 + 80)), (205, 25, 30))


def qr_page(message=b"https://example.invalid/fake-token", at=(300, 100), module=8):
    """A white page with a QR code on it, made by Core Image."""
    Quartz: Any = importlib.import_module("Quartz")  # pyobjc has no types
    Foundation: Any = importlib.import_module("Foundation")
    NSData, NSMutableData = Foundation.NSData, Foundation.NSMutableData

    flt = Quartz.CIFilter.filterWithName_("CIQRCodeGenerator")
    flt.setValue_forKey_(NSData.dataWithBytes_length_(message, len(message)), "inputMessage")
    out = flt.outputImage()
    picture = Quartz.CIContext.contextWithOptions_(None).createCGImage_fromRect_(out, out.extent())
    data = NSMutableData.data()
    target = Quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    Quartz.CGImageDestinationAddImage(target, picture, None)
    Quartz.CGImageDestinationFinalize(target)
    code = Image.open(io.BytesIO(bytes(data))).convert("RGB")
    code = code.resize((code.width * module, code.height * module), Image.Resampling.NEAREST)
    page = Image.new("RGB", (600, 400), "white")
    page.paste(code, at)
    return page, (at[0], at[1], at[0] + code.width, at[1] + code.height)


@unittest.skipUnless(sys.platform == "darwin", "Apple Vision")
class RealVision(unittest.TestCase):
    def test_a_qr_code_is_found_where_it_is_and_gone_once_painted(self):
        page, (x0, y0, x1, y1) = qr_page()
        found = redaction.vision_boxes(page, ["barcodes"])
        self.assertEqual([kind for kind, _ in found], ["barcodes"])
        left, top, right, bottom = found[0][1]
        self.assertTrue(x0 <= left <= x0 + 16 and y0 <= top <= y0 + 16, found)
        self.assertTrue(x1 - 16 <= right <= x1 and y1 - 16 <= bottom <= y1, found)

        out, painted = redaction.redact(page, reading(width=600, height=400), Options(visual=("barcodes",)))
        self.assertEqual(counts(painted), {"barcodes": 1})
        self.assertEqual(redaction.vision_boxes(out, ["barcodes"]), [])

    def test_a_blank_page_has_nothing_to_find(self):
        self.assertEqual(redaction.vision_boxes(Image.new("RGB", (300, 200), "white"), ["faces", "barcodes"]), [])


if __name__ == "__main__":
    unittest.main()
