"""Amounts and dates that contradict one another (services/ocr/src/pipeline/checks.py). All of it is invented."""
import pathlib
import sys
import time
import unittest
from decimal import Decimal

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.checks import amount, capitals, dates, of_page  # noqa: E402


def row(y, *cells, **more):
    """Lines of one row: (text, x) pairs."""
    return [{"text": text, "bbox": [x, y, x + 20 * len(text), y + 30], **more} for text, x in cells]


def invoice(each="100.00", whole="200.00", subtotal="250.00", tax="0", total="250.00", words="貳佰伍拾元整"):
    return [*row(0, ("品名", 0), ("數量", 300), ("單價", 500), ("金額", 700)),
            *row(50, ("測試品甲", 0), ("2", 310), (each, 480), (whole, 680)),
            *row(100, ("測試品乙", 0), ("1", 310), ("50.00", 490), ("50.00", 690)),
            *row(150, ("銷售額合計", 450), (subtotal, 680)),
            *row(200, ("營業稅", 450), (tax, 700)),
            *row(250, ("總計", 450), (total, 680)),
            *row(300, (f"總計新台幣(中文大寫):{words}", 100))]


def codes(lines):
    return [finding.code for finding in of_page(lines)]


class Reading(unittest.TestCase):
    def test_amounts(self):
        for text, value in (("NT$3,480元", "3480"), ("$3480", "3480"), ("4,075.00", "4075.00"), ("２５０", "250")):
            self.assertEqual(amount(text), Decimal(value), text)
        for text in ("115/03/18", "2件", "1,10", "No.5", ""):
            self.assertIsNone(amount(text), text)

    def test_amounts_in_capitals(self):
        for text, value in (("參仟肆佰貳拾柒元整", 3427), ("壹萬零伍佰元", 10500), ("拾貳萬參仟圓整", 123000),
                            ("壹億貳仟萬元", 120000000)):
            self.assertEqual(capitals(text), value, text)
        for text in ("合計元整", "貳陸佰元", "貳仟", "佰萬元", "萬元整", "仟伍佰元整"):
            self.assertIsNone(capitals(text), text)

    def test_the_same_day_in_both_calendars(self):
        self.assertEqual(dates("115/03/18"), dates("2026-03-18 10:05"))
        self.assertEqual(dates("115年 3月 18日"), {(2026, 3, 18)})
        self.assertEqual(dates("26-03-18") | dates("026-03-18") | dates("115/13/18"), set())


class Invoice(unittest.TestCase):
    def test_one_that_adds_up(self):
        self.assertEqual(codes(invoice()), [])
        self.assertEqual(codes(invoice(tax="12", total="262.00", words="貳佰陸拾貳元整")), [])

    def test_each_thing_that_does_not(self):
        for name, changed, code in (("a row", {"each": "160.00"}, "amounts_do_not_multiply"),
                                    ("the sum of the rows", {"subtotal": "280.00", "total": "280.00", "words": "貳佰捌拾元整"},
                                     "amounts_do_not_add_up"),
                                    ("the tax", {"tax": "15"}, "amounts_do_not_add_up"),
                                    ("the capitals", {"words": "貳佰陸拾元整"}, "amount_in_words_differs")):
            with self.subTest(name):
                self.assertEqual(codes(invoice(**changed)), [code])

    def test_a_finding_names_its_lines_and_labels(self):
        lines = invoice(each="160.00")
        finding, = of_page(lines)
        self.assertEqual(finding.labels, ("數量", "單價", "金額"))
        self.assertEqual([lines[at]["text"] for at in finding.lines], ["2", "160.00", "200.00"])

    def test_what_cannot_be_read_gives_no_warning(self):
        self.assertEqual(codes(invoice(each="1O0.00", total="25?", words="貳佰伍0元整")), [])

    def test_a_total_with_more_in_it_than_the_items(self):
        items = [*row(0, ("品名", 0), ("數量", 300), ("單價", 500), ("金額", 700)),
                 *row(50, ("測試品", 0), ("2", 310), ("50", 510), ("100", 700))]
        for name, extra, total in (("折扣", "-10", "90"), ("運費", "60", "160"), ("稅", "5", "105")):
            with self.subTest(name):
                self.assertEqual(codes([*items, *row(100, (name, 0), (extra, 700)), *row(150, ("總計", 0), (total, 700))]), [])
        self.assertEqual(codes([*items, *row(150, ("總計", 0), ("90", 700))]), ["amounts_do_not_add_up"])

    def test_a_note_or_a_stamp_is_not_part_of_the_sums(self):
        self.assertEqual(codes([*invoice(), *row(250, ("總計", 900), ("999", 1000), note=1),
                                *row(300, ("總計", 900), ("999", 1000), stamp="text")]), [])


class Capitals(unittest.TestCase):
    """An amount in capitals is only held against the total when it is named as the total."""

    def test_the_total_in_capitals(self):
        total = row(0, ("總計", 0), ("5,000", 200))
        for name, words in (("its label on the line", row(100, ("合計新臺幣肆仟元整", 0))),
                            ("words before its label", row(100, ("本期總計新臺幣(大寫)：肆仟元整", 0))),
                            ("only 大寫", row(100, ("新臺幣（大寫）肆仟元整", 0))),
                            ("an amount in capitals", row(100, ("金額（大寫）：肆仟元", 0))),
                            ("its label to the left", row(100, ("實收金額", 0), ("新臺幣肆仟元整", 200))),
                            ("a label and the figures to the left", row(0, ("新臺幣肆仟元整", 400))),
                            ("below the total", row(40, ("新臺幣肆仟元整", 0))),
                            ("below its figures", row(40, ("新臺幣", 0), ("肆仟元整", 200)))):
            with self.subTest(name):
                self.assertEqual(codes([*total, *words]), ["amount_in_words_differs"])
        self.assertEqual(codes([*row(0, ("總計：5,000元（伍仟元整）", 0))]), [])

    def test_another_amount_is_not_the_total(self):
        for name, words in (("a sum insured", row(100, ("保險金額新臺幣貳佰萬元整", 0))),
                            ("the same in capitals", row(100, ("保險金額（大寫）：貳佰萬元整", 0))),
                            ("a sum insured to the right", row(100, ("保險金額", 0), ("貳佰萬元整", 200))),
                            ("a sum insured below its head", row(40, ("保險金額", 600)) + row(80, ("貳佰萬元整", 600))),
                            ("a fine", row(100, ("違者處新臺幣陸仟元以上參萬元以下罰鍰", 0))),
                            ("a limit", row(100, ("總額壹萬元以下免附", 0))),
                            ("a deposit", row(100, ("訂金新臺幣壹仟元整", 0))),
                            ("nothing names it", row(400, ("壹仟元整", 600))),
                            ("its beginning is missing", row(100, ("總計新臺幣佰萬元整", 0)))):
            with self.subTest(name):
                self.assertEqual(codes([*row(0, ("總計", 0), ("5,000", 200)), *words]), [])

    def test_a_long_number_takes_no_time(self):
        began = time.perf_counter()
        codes([*row(0, ("總計", 0), ("5,000", 200)), *row(100, ("總計" + "1" * 3000 + "甲壹仟元整", 0))])
        self.assertLess(time.perf_counter() - began, 1)

    def test_a_currency_over_and_over_takes_no_time(self):
        again = "$NT" * 1000
        began = time.perf_counter()
        self.assertIsNone(amount(f"NT{again}x"))
        self.assertEqual(amount(f"{again}$3,480元"), Decimal("3480"))
        codes([*row(0, ("總計", 0), ("5,000", 200)), *row(100, (f"總計{again}甲肆仟元整", 0))])
        self.assertLess(time.perf_counter() - began, 1)


class TwoSheets(unittest.TestCase):
    def page(self, paid="$3480", day="2026-03-18 10:05"):
        return [*row(0, ("總保險費", 0), ("3,480元", 200), ("NT", 150), sheet=1),
                *row(50, ("繳費日期", 0), ("115/03/18", 200), sheet=1),
                *row(0, ("收金額", 900), (paid, 1100), sheet=2), *row(50, (day, 900), sheet=2)]

    def test_the_receipt_agrees_with_the_bill(self):
        self.assertEqual(codes(self.page()), [])

    def test_another_amount_or_another_day(self):
        self.assertEqual(codes(self.page(paid="$3980")), ["sheet_amounts_differ"])
        self.assertEqual(codes(self.page(day="2026-03-15 10:05")), ["sheet_dates_differ"])

    def test_two_receipts_are_two_purchases(self):
        self.assertEqual(codes([*row(0, ("總計", 0), ("300", 200), sheet=1), *row(0, ("總計", 900), ("450", 1100), sheet=2)]), [])

    def test_a_date_that_is_cut_off_proves_nothing(self):
        self.assertEqual(codes(self.page(day="26-03-15 10:05")), [])


if __name__ == "__main__":
    unittest.main()
