"""Unit tests for pure OpenCV checkbox detection."""
import pathlib
import sys
import unittest

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from pipeline.checkboxes import detect_checkboxes  # noqa: E402


class CheckboxTests(unittest.TestCase):
    def _form(self) -> np.ndarray:
        canvas = np.full((300, 500, 3), 255, dtype=np.uint8)
        # Empty checkbox at (40, 60)
        cv2.rectangle(canvas, (40, 60), (70, 90), (0, 0, 0), 2)
        # X-marked checkbox at (140, 60)
        cv2.rectangle(canvas, (140, 60), (170, 90), (0, 0, 0), 2)
        cv2.line(canvas, (146, 66), (164, 84), (0, 0, 0), 2)
        cv2.line(canvas, (164, 66), (146, 84), (0, 0, 0), 2)
        # Solid filled checkbox at (40, 150)
        cv2.rectangle(canvas, (40, 150), (70, 180), (0, 0, 0), 2)
        cv2.rectangle(canvas, (46, 156), (64, 174), (0, 0, 0), -1)
        # Wide rectangle (should be ignored)
        cv2.rectangle(canvas, (240, 60), (420, 90), (0, 0, 0), 2)
        return canvas

    def test_detects_empty_x_and_filled_in_reading_order(self):
        boxes = detect_checkboxes(self._form())
        self.assertEqual(len(boxes), 3)
        self.assertFalse(boxes[0]["checked"])
        self.assertTrue(boxes[1]["checked"])
        self.assertTrue(boxes[2]["checked"])
        self.assertLess(boxes[0]["bbox"][0], boxes[1]["bbox"][0])
        self.assertLess(boxes[0]["bbox"][1], boxes[2]["bbox"][1])

    def test_blank_page_has_no_checkboxes(self):
        blank = np.full((200, 200, 3), 255, dtype=np.uint8)
        self.assertEqual(detect_checkboxes(blank), [])


if __name__ == "__main__":
    unittest.main()
