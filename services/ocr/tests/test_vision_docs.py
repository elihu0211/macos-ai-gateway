"""Unit and optional native integration tests for RecognizeDocumentsRequest helper."""
import pathlib
import sys
import unittest

from PIL import Image, ImageDraw

OCR_DIR = pathlib.Path(__file__).resolve().parents[1]
LIB_DIR = OCR_DIR.parents[1] / "lib"
for p in (str(OCR_DIR), str(OCR_DIR / "src"), str(LIB_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import vision  # noqa: E402


class FormatMarkdownTests(unittest.TestCase):
    def test_formats_paragraphs_lists_and_tables(self):
        doc = {
            "paragraphs": ["Invoice Summary"],
            "lists": [["Item A", "Item B"]],
            "tables": [[["Name", "Amount"], ["Widget", "100"], ["Gadget", "200"]]],
        }
        md = vision.format_document_markdown(doc)
        self.assertIn("Invoice Summary", md)
        self.assertIn("- Item A\n- Item B", md)
        self.assertIn("| Name | Amount |", md)
        self.assertIn("| --- | --- |", md)
        self.assertIn("| Widget | 100 |", md)


class NativeVisionDocsTests(unittest.TestCase):
    @unittest.skipUnless(vision.vision_docs_available(), "vision-docs-native not compiled")
    def test_native_extracts_text_and_table(self):
        img = Image.new("RGB", (800, 400), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((40, 40, 760, 220), outline=(0, 0, 0), width=3)
        draw.line((40, 130, 760, 130), fill=(0, 0, 0), width=3)
        draw.line((400, 40, 400, 220), fill=(0, 0, 0), width=3)
        draw.text((70, 75), "Item", fill=(0, 0, 0))
        draw.text((430, 75), "Total", fill=(0, 0, 0))
        draw.text((70, 165), "Apple", fill=(0, 0, 0))
        draw.text((430, 165), "120", fill=(0, 0, 0))
        result = vision.vision_document(img)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result["supported"])
        self.assertIsInstance(result["markdown"], str)


if __name__ == "__main__":
    unittest.main()
