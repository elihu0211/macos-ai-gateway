"""`document_annotation_format`: a JSON Schema filled from the fields that were read. All values are made up."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from fastapi import HTTPException  # noqa: E402

from annotation import MAX_PROPERTIES, Annotation  # noqa: E402

TEXT = {"type": "string"}


def wrapped(schema):
    return {"type": "json_schema", "json_schema": {"name": "form", "schema": schema}}


def page(number=1, /, **values):
    return {"page": number, "fields": [{"key": key, "value": value, "confidence": None, "bbox": None, "review": False}
                                       for key, value in values.items()]}


def fill(properties, *pages, **more):
    filled, warnings = Annotation(wrapped({"type": "object", "properties": properties, **more})).fill(pages)
    json.dumps(filled, allow_nan=False)
    return filled, [(warning["code"].removeprefix("annotation_"), warning["field"]) for warning in warnings]


class Labels(unittest.TestCase):
    def test_by_name_title_or_description(self):
        asked = {"姓名": TEXT, "phone": {**TEXT, "title": "聯絡電話"}, "address": {**TEXT, "description": "地 址："}}
        self.assertEqual(fill(asked, page(**{"姓名": "王小明", "聯絡電話": "02-2720-0000", "地址": "虛構路1號"})),
                         ({"姓名": "王小明", "phone": "02-2720-0000", "address": "虛構路1號"}, []))

    def test_a_label_that_is_not_the_same_is_named(self):
        read = page(聯絡電話="02-2720-0000", 廢藥物名稱="一般事業廢棄物")
        self.assertEqual(fill({"電話": TEXT, "廢棄物名稱": TEXT}, read),
                         ({"電話": "02-2720-0000", "廢棄物名稱": "一般事業廢棄物"}, [("label", "電話"), ("label", "廢棄物名稱")]))

    def test_what_is_missing_or_has_two_answers_is_null(self):
        read = page(公司電話="1", 聯絡電話="2")
        self.assertEqual(fill({"電話": TEXT, "日期": TEXT}, read), ({"電話": None, "日期": None}, [("ambiguous", "電話"), ("missing", "日期")]))

    def test_every_page_is_looked_at(self):
        self.assertEqual(fill({"姓名": TEXT}, page(姓名=""), page(2, 姓名="王小明")), ({"姓名": "王小明"}, []))
        self.assertEqual(fill({"姓名": TEXT}, page(姓名="王小明"), page(2, 姓名="李小華")), ({"姓名": None}, [("ambiguous", "姓名")]))

    def test_the_label_of_the_next_column_is_not_a_value(self):
        self.assertEqual(fill({"姓名": TEXT, "電話": TEXT}, page(姓名="電話"))[0], {"姓名": None, "電話": None})

    def test_a_doubtful_value_is_named(self):
        read = page(姓名="王小明")
        read["fields"][0]["review"] = True
        self.assertEqual(fill({"姓名": TEXT}, read), ({"姓名": "王小明"}, [("review", "姓名")]))


class Types(unittest.TestCase):
    def test_one_number_in_the_text(self):
        for text, kind, value in (("230 公斤", "integer", 230), ("１，２００.5 元", "number", 1200.5), ("-3", "integer", -3),
                                  ("2.5", "integer", None), ("115年12月19日", "number", None), ("9" * 400, "number", None)):
            filled, warnings = fill({"重量": {"type": kind}}, page(重量=text))
            self.assertEqual((filled["重量"], warnings), (value, [] if value is not None else [("type", "重量")]), text)
        self.assertEqual(fill({"重量": {"type": "number"}}, page(重量="")), ({"重量": None}, []))

    def test_an_enum(self):
        kind = {"enum": ["一般事業廢棄物", "有害事業廢棄物"]}
        self.assertEqual(fill({"類別": kind}, page(類別="一般 事業廢棄物")), ({"類別": "一般事業廢棄物"}, []))
        self.assertEqual(fill({"類別": kind}, page(類別="其他")), ({"類別": None}, [("type", "類別")]))

    def test_what_the_sdk_helpers_write(self):
        person = {"type": "object", "properties": {"姓名": {"anyOf": [TEXT, {"type": "null"}], "title": "Name"},
                                                   "重量": {"type": ["number", "null"]}}}
        self.assertEqual(fill({"person": {"$ref": "#/$defs/Person"}}, page(姓名="王小明", 重量="230公斤"),
                              **{"$defs": {"Person": person}}), ({"person": {"姓名": "王小明", "重量": 230}}, []))


class Everything(unittest.TestCase):
    def test_a_schema_that_names_nothing_gets_all_fields(self):
        read = page(姓名="王小明", 地址="")
        for open_schema in ({"type": "object"}, {"type": "object", "additionalProperties": TEXT}):
            self.assertEqual(Annotation(wrapped(open_schema)).fill([read]), ({"姓名": "王小明", "地址": ""}, []))
        self.assertEqual(fill({}, read, additionalProperties=False), ({}, []))

    def test_the_rest_beside_what_is_named(self):
        read = [page(姓名="王小明", 地址="甲"), page(2, 地址="乙")]
        self.assertEqual(fill({"name": {**TEXT, "title": "姓名"}}, *read, additionalProperties=True),
                         ({"name": "王小明", "地址": "甲"}, [("repeated", "地址")]))


class Refused(unittest.TestCase):
    def test_before_anything_is_read(self):
        loop = {"type": "object", "properties": {"a": {"$ref": "#"}}}
        for given in ({"type": "json_object"}, {"type": "json_schema"}, {"type": "json_schema", "json_schema": []},
                      wrapped(TEXT), wrapped({"properties": []}), wrapped(loop), wrapped({"properties": {"a": {"enum": 1}}}),
                      wrapped({"properties": {"a": {"$ref": "#/$defs/none"}}}), wrapped({"properties": {"a": 1}}),
                      wrapped({"properties": {"a": {"anyOf": [TEXT, {"type": "number"}]}}}),
                      wrapped({"additionalProperties": {"type": "object"}}), wrapped({"properties": {"a": {"type": "array"}}}), wrapped({"properties": {"a": {"type": "boolean"}}}),
                      wrapped({"properties": {str(n): TEXT for n in range(MAX_PROPERTIES + 1)}})):
            with self.assertRaises(HTTPException) as raised:
                Annotation(given)
            self.assertEqual(raised.exception.status_code, 400, str(given)[:80])
            self.assertIn("document_annotation_format", raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
