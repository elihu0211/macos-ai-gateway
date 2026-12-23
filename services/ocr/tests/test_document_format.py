"""document.v1 against its published schema, page selection, and the documents API's document.v1.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import json
import pathlib
import sys
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from aigw import document, errors  # noqa: E402
from aigw.queueing import Rejected  # noqa: E402
from documents.render import select_pages  # noqa: E402

SCHEMA = json.loads((ROOT / "docs" / "document.v1.schema.json").read_text())
TYPES: dict[str, Any] = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
                         "boolean": bool, "null": type(None)}


def check(value: Any, schema: dict, where: str = "$") -> None:
    """The keywords the schema file uses; the services have no schema validator among their dependencies."""
    if "anyOf" in schema:
        for choice in schema["anyOf"]:
            try:
                return check(value, choice, where)
            except AssertionError:
                pass
        raise AssertionError(f"{where}: {value!r} fits none of the choices")
    assert "const" not in schema or value == schema["const"], f"{where}: {value!r}"
    assert "enum" not in schema or value in schema["enum"], f"{where}: {value!r}"
    if "type" in schema:
        assert isinstance(value, TYPES[schema["type"]]), f"{where}: {value!r} is not {schema['type']}"
    for name in schema.get("required", []):
        assert name in value, f"{where}.{name} is missing"
    for name, inner in schema.get("properties", {}).items():
        if name in value:
            check(value[name], inner, f"{where}.{name}")
    if "properties" in schema:
        assert set(value) <= set(schema["properties"]), f"{where}: not in the schema: {set(value) - set(schema['properties'])}"
    for index, item in enumerate(value if "items" in schema else []):
        check(item, schema["items"], f"{where}[{index}]")


READ = {"width": 100, "height": 50, "text": "⟦甲|乙⟧", "engine": "pp-ocr", "model_versions": {"m": None},
        "regions": [{"type": "text", "bbox": [0, 0, 100, 50]}],
        "lines": [{"text": "甲", "confidence": 0.5, "status": "review", "bbox": [0, 0, 10, 10], "readings": {}}]}
JOB = {"id": "doc_1", "status": "failed", "model": "pp-ocr", "task": "text", "media_type": "application/pdf",
       "sha256": "00", "pages": 2}


class Format(unittest.TestCase):
    def test_places_to_be_stamped(self):
        def page(*places, stamps=1):
            return {**READ, "stamps": [{"bbox": [0, 0, 9, 9], "color": color} for color in ("red", "blue")[:stamps]], "stamp_places": [
                {"field": field, "way": way, "label": "章", "status": status, "stamps": at, "bbox": [0, 0, 20, 9]}
                for field, way, status, at in places]}

        out = document.ocr([page(("甲", 0, "stamped", [0]), ("乙", 0, "stamped", [0]), ("丙", 1, "missing", [])),
                            page(("乙", 0, "missing", []), ("丙", 0, "stamped", [1]), stamps=2)],
                           "image/tiff", b"x", "markdown", [2, 5], 9, ["甲", "乙", "丙", "丁", "甲"])
        check(out, SCHEMA)
        self.assertEqual([(stamp["id"], stamp["color"]) for stamp in out["stamps"]],
                         [("p2-s1", "red"), ("p5-s1", "red"), ("p5-s2", "blue")])
        self.assertEqual([(found["field"], found["status"], found["page"], found["stamp_ids"], found["review"])
                          for found in out["stamp_checks"]],
                         [("甲", "stamped", 2, ["p2-s1"], False),
                          ("乙", "missing", 5, [], True),  # one of its two places has none
                          ("丙", "stamped", 5, ["p5-s2"], False),  # the label that fits better
                          ("丁", "unknown", None, [], True)])
        self.assertNotIn("stamps", document.ocr([READ], "image/png", b"x", "text"))

    def test_an_ocr_reading_fits_the_schema(self):
        out = document.ocr([READ], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual(out["pages"][0]["blocks"][0]["line_ids"], ["p1-l1"])
        self.assertEqual([entry["reason"] for entry in out["review"]], ["readers_disagree"])

    def test_a_line_under_a_stamp_says_so(self):
        out = document.ocr([{**READ, "lines": [{**READ["lines"][0], "stamp": "over"}]}], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual(out["review"], [{"page": 1, "line_id": "p1-l1", "reason": "under_stamp", "alternatives": []}])

    def test_what_covers_a_line_or_contradicts_it_is_the_reason(self):
        for more, reason in (({"cut_off": True}, "cut_off"), ({"cut_off": True, "stamp": "over"}, "under_stamp"),
                             ({"contradicted": "sheet_amounts_differ"}, "readers_disagree"),
                             ({"contradicted": "sheet_amounts_differ", "status": "agreed"}, "sheet_amounts_differ")):
            out = document.ocr([{**READ, "lines": [{**READ["lines"][0], **more}],
                                 "warnings": [{"code": "sheet_amounts_differ", "labels": ["總計"]}]}], "image/png", b"x", "text")
            check(out, SCHEMA)
            self.assertEqual([entry["reason"] for entry in out["review"]], [reason])
            self.assertTrue(out["pages"][0]["lines"][0]["review"])
            self.assertEqual(out["warnings"], [{"page": 1, "code": "sheet_amounts_differ", "labels": ["總計"]}])

    def test_lines_blocks_and_fields_name_their_sheet(self):
        line, whole = {**READ["lines"][0], "status": "agreed"}, [0, 0, 100, 50]
        field = {"key": "總計", "value": "甲", "confidence": 0.9, "bbox": whole, "review": False, "sheet": 2}
        out = document.ocr([{**READ, "fields": [field], "lines": [{**line, "sheet": 1}, {**line, "sheet": 2},
                                                                   {**line, "sheet": 1, "note": 1}],
                             "regions": [{"type": "text", "bbox": whole, "sheet": 1}, {"type": "text", "bbox": whole, "sheet": 2},
                                         {"type": "note", "bbox": whole, "sheet": 1}]}], "image/png", b"x", "markdown")
        check(out, SCHEMA)
        page = out["pages"][0]
        self.assertEqual([part["sheet"] for part in (*page["lines"], *page["blocks"], *page["fields"])], [1, 2, 1, 1, 2, 1, 2])
        self.assertEqual([block["line_ids"] for block in page["blocks"]], [["p1-l1"], ["p1-l2"], ["p1-l3"]])
        self.assertNotIn("sheet", document.ocr([READ], "image/png", b"x", "text")["pages"][0]["lines"][0])

    def test_a_line_read_with_low_confidence_is_for_a_person(self):
        def flags(engine: str, confidence: float | None) -> tuple[bool, bool, list[str]]:
            line = {"text": "甲", "confidence": confidence, "bbox": [0, 0, 10, 10]}
            field = {"key": "姓名", "value": "甲", "confidence": confidence, "bbox": [0, 0, 10, 10], "review": False}
            out = document.ocr([{**READ, "engine": engine, "text": "甲", "lines": [line], "fields": [field]}],
                               "image/png", b"x", "markdown")
            check(out, SCHEMA)
            page = out["pages"][0]
            return page["lines"][0]["review"], page["fields"][0]["review"], [entry["reason"] for entry in out["review"]]

        for engine in ("pp-ocr", "hybrid-ocr"):
            self.assertEqual(flags(engine, 0.49), (True, True, ["low_confidence"]))
            self.assertEqual(flags(engine, 0.5), (False, False, []))
        self.assertEqual(flags("apple-vision", 0.3), (False, False, []))  # another scale
        self.assertEqual(flags("pp-ocr", None), (False, False, []))

    def test_a_disputed_line_is_listed_once(self):
        line = {**READ["lines"][0], "confidence": 0.1}
        out = document.ocr([{**READ, "engine": "hybrid-ocr", "lines": [line]}], "image/png", b"x", "text")
        self.assertEqual([entry["reason"] for entry in out["review"]], ["readers_disagree"])

    def test_a_line_says_how_the_two_readers_compare(self):
        def read(engine: str, **line: Any) -> tuple[str | None, bool]:
            out = document.ocr([{**READ, "engine": engine, "lines": [{"text": "甲", "bbox": [0, 0, 10, 10], **line}]}],
                               "image/png", b"x", "text")
            check(out, SCHEMA)
            found = out["pages"][0]["lines"][0]
            return found["status"], found["review"]

        for status, confidence, review in (("agreed", 0.9, False), ("resolved", 0.9, False), ("review", 0.9, True),
                                           ("agreed", 0.49, True), ("resolved", 0.49, True)):  # `review` has the last word
            with self.subTest(status=status, confidence=confidence):
                self.assertEqual(read("hybrid-ocr", status=status, confidence=confidence, readings={}), (status, review))
        for engine in ("pp-ocr", "apple-vision"):  # one reader: nothing to compare
            self.assertEqual(read(engine, confidence=0.9), (None, False))
        # pp-ocr marks a line under a stamp for a person, and still has one reader
        self.assertEqual(read("pp-ocr", confidence=0.9, status="review", stamp="over"), (None, True))

    def test_the_fields_of_a_layout_and_of_the_full_model(self):
        field = {"key": "甲", "value": "乙", "confidence": None, "bbox": [0, 0, 10, 10], "review": False}
        out = document.ocr([{**READ, "fields": [field]}], "image/png", b"x", "markdown")
        check(out, SCHEMA)
        self.assertEqual(out["pages"][0]["fields"], [field])
        full = {name: value for name, value in READ.items() if name not in ("lines", "regions")}
        for text, fields, codes in (('{"fields": [{"key": "甲", "value": "⟦乙|?⟧", "bbox": [0, 0, 999, 999]}]}',
                                     [{**field, "bbox": [0, 0, 100, 50], "review": True}], []),
                                    ('{"fields": [{"key": "甲"}]}', [], ["fields_unreadable"])):
            out = document.ocr([{**full, "text": text}], "image/png", b"x", "kv")
            check(out, SCHEMA)
            self.assertEqual((out["pages"][0]["fields"], [entry["code"] for entry in out["warnings"]]), (fields, codes))

    def test_a_redaction_fits_the_schema(self):
        result = {"pages": [], "width": 10, "height": 10, "review": 0, "truncated": False, "image": None, "pdf": None,
                  "findings": [{"type": "name", "source": "rules", "box": [0, 0, 1, 1]}]}
        check(document.redacted(result, "data:image/png;base64,AA=="), SCHEMA)

    def test_a_job_with_a_failed_page_fits_the_schema(self):
        rows = [{"number": 3, "status": "completed", "error": None, "result": json.dumps(READ)},
                {"number": 5, "status": "failed", "error": "cannot render", "result": None}]
        out = document.of_job(JOB, rows)
        check(out, SCHEMA)
        self.assertEqual((out["id"], out["status"], out["source"]["page_count"]), ("doc_1", "failed", 2))
        self.assertEqual([page["page"] for page in out["pages"]], [3, 5])
        self.assertEqual(out["pages"][1]["error"]["code"], "page_failed")
        self.assertEqual(out["review"][0]["line_id"], "p3-l1")


class Pages(unittest.TestCase):
    def test_numbers_and_ranges(self):
        self.assertEqual(select_pages("5,1-3,2", 9), [1, 2, 3, 5])
        self.assertEqual(select_pages(None, 2), [1, 2])

    def test_what_is_refused(self):
        for spec in ("", "0", "3-1", "1-", "a", "4", "1-99999999999"):
            with self.assertRaises(Rejected, msg=spec):
                select_pages(spec, 3)


class Errors(unittest.TestCase):
    def test_code_and_whether_to_try_again(self):
        self.assertEqual(errors.body(429, "busy", {"Retry-After": "7"})["error"],
                         {"message": "busy", "type": "invalid_request_error", "code": "queue_full",
                          "retryable": True, "retry_after": 7})
        self.assertEqual(errors.body(500, "x")["error"]["code"], "internal")
        self.assertFalse(errors.body(415, "x")["error"]["retryable"])


if __name__ == "__main__":
    unittest.main()
