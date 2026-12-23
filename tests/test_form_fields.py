"""Fields from the lines of a form: beside a label in a table, or after "label:" on a line. All values are made up."""
import pathlib
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.form_fields import Place, of_lines, of_table  # noqa: E402
from pipeline.structure import Region, Structure  # noqa: E402


def line(text, x0=0, y0=0, x1=10, y1=10, **more):
    return {"text": text, "bbox": [x0, y0, x1, y1], **more}


def cell(text, column, row, rowspan=1):
    """A cell of 100 by 20 pixels, or higher."""
    box = (100 * column, 20 * row, 100 * column + 100, 20 * (row + rowspan))
    return Place(box, row, rowspan, [line(text, *box)] if text else [])


def table(*rows):
    return [cell(text, column, at) for at, row in enumerate(rows) for column, text in enumerate(row)]


def read(fields):
    return [(field["key"], field["value"]) for field in fields]


class InTables(unittest.TestCase):
    def test_label_and_value_side_by_side(self):
        cells = table(["姓名", "王小明"], ["地址：", ""], ["重量", "230公斤", "日期", "115年12月19日"])
        fields = of_table(cells)
        self.assertEqual(read(fields), [("姓名", "王小明"), ("地址", ""), ("重量", "230公斤"), ("日期", "115年12月19日")])
        self.assertEqual([field["bbox"] for field in fields[:2]], [[100, 0, 200, 20], [100, 20, 200, 40]])

    def test_a_title_and_a_label_inside_the_cell(self):
        self.assertEqual(read(of_table(table(["登記表"], ["編號：A-7", "頁次：1"], ["姓名", "王小明"]))),
                         [("編號", "A-7"), ("頁次", "1"), ("姓名", "王小明")])

    def test_a_value_on_several_lines_keeps_its_place_and_its_doubt(self):
        value = [line("臺北市⟦信|言⟧義區", 100, 0, 180, 9, plain="臺北市信義區", review=True, confidence=0.4),
                 line("虛構路1號", 100, 10, 150, 19, confidence=0.9)]
        cells = [Place((0, 0, 100, 20), 0, 1, [line("地址")]), Place((100, 0, 200, 20), 0, 1, value)]
        self.assertEqual(of_table(cells), [{"key": "地址", "value": "臺北市信義區虛構路1號", "confidence": 0.4,
                                            "bbox": [100, 0, 180, 19], "review": True}])

    def test_the_characters_of_a_stamp_are_not_the_value(self):
        name = line("王小明", 100, 5, 160, 15, stamp="over", review=True)
        seal = line("覆核", 150, 0, 190, 8, stamp="text")
        label = Place((0, 0, 100, 20), 0, 1, [line("姓名")])
        value = (100, 0, 200, 20)
        self.assertEqual(of_table([label, Place(value, 0, 1, [name, seal])]),
                         [{"key": "姓名", "value": "王小明", "confidence": None, "bbox": [100, 5, 160, 15], "review": True}])
        self.assertEqual(read(of_table([label, Place(value, 0, 1, [seal])])), [("姓名", "覆核")])  # nothing else is there

    def test_the_same_label_in_two_groups(self):
        cells = [cell("產出", 0, 0, 2), cell("名稱", 1, 0), cell("甲廠", 2, 0), cell("電話", 1, 1), cell("甲", 2, 1),
                 cell("收受", 0, 2, 2), cell("名稱", 1, 2), cell("乙廠", 2, 2), cell("地址", 1, 3), cell("乙", 2, 3)]
        self.assertEqual(read(of_table(cells)), [("產出／名稱", "甲廠"), ("電話", "甲"), ("收受／名稱", "乙廠"), ("地址", "乙")])

    def test_a_list_of_items_has_no_fields(self):
        self.assertEqual(of_table(table(["品名", "數量", "單位"], ["鐵", "3", "噸"])), [])
        self.assertEqual(of_table(table(["品名", "數量", "單位", "備註"], ["鐵", "3", "噸", ""], ["銅", "4", "噸", ""])), [])
        self.assertEqual(of_table(table(["115年12月19日", "甲"], ["115年12月20日", "乙"])), [])


class OnLines(unittest.TestCase):
    def test_label_and_value_on_one_line(self):
        lines = [line("姓 名：王小明 電話: 02-2720-0000"), line("時間：上午 10:30"), line("網址：https://example.com")]
        self.assertEqual(read(of_lines(lines)), [("姓 名", "王小明"), ("電話", "02-2720-0000"), ("時間", "上午 10:30"),
                                                 ("網址", "https://example.com")])

    def test_plain_text_is_not_a_field(self):
        for text in ("10:30 開會", "https://example.com", "經查尚無違反規定之情事", "依據一百一十五年度第十二次會議紀錄之決議內容辦理如下：甲"):
            self.assertEqual(of_lines([line(text)]), [], text)

    def test_a_value_in_a_box_of_its_own(self):
        label, value = line("姓名：", 0, 0, 40, 20), line("王小明", 50, 2, 100, 20, review=True)
        self.assertEqual(of_lines([label, line("下一行", 50, 40, 100, 60), value]),
                         [{"key": "姓名", "value": "王小明", "confidence": None, "bbox": [50, 2, 100, 20], "review": True}])
        for other in (line("遠處", 300, 0, 340, 20), line("電話：1", 50, 0, 100, 20)):
            self.assertEqual(read(of_lines([label, other]))[0], ("姓名", ""))
        self.assertEqual(read(of_lines([label, line("覆核", 45, 0, 60, 20, stamp="text"), value])), [("姓名", "王小明")])


class OnAPage(unittest.TestCase):
    def test_boxes_are_on_the_page_and_marks_are_not_in_the_value(self):
        page = np.full((200, 400, 3), 255, np.uint8)
        for left, right in ((40, 140), (140, 360)):
            for top in (60, 100):
                cv2.rectangle(page, (left, top), (right, top + 40), (0, 0, 0), 2)
        structure = Structure.__new__(Structure)
        setattr(structure, "layout", lambda image: [Region("table", 0.9, (40, 60, 360, 140), 1)])
        lines = [line("編號：7", 40, 10, 100, 30, confidence=0.8), line("姓名", 50, 70, 90, 90), line("王小明", 150, 70, 210, 90),
                 line("重量", 50, 110, 90, 130),
                 line("230公斤", 150, 110, 220, 130, marked="⟦230|280⟧公斤", status="review")]
        out = structure.describe(page, {"lines": lines})
        self.assertIn("<td>⟦230|280⟧公斤</td>", out["text"])
        self.assertEqual(out["fields"], [
            {"key": "編號", "value": "7", "confidence": 0.8, "bbox": [40, 10, 100, 30], "review": False},
            {"key": "姓名", "value": "王小明", "confidence": None, "bbox": [150, 70, 210, 90], "review": False},
            {"key": "重量", "value": "230公斤", "confidence": None, "bbox": [150, 110, 220, 130], "review": True}])


if __name__ == "__main__":
    unittest.main()
