"""What SikaDeer-Flash-OCR is given to read: its memory grows with the square of a piece's area."""
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from recognizers import sikadeer_flash_reader  # noqa: E402
from recognizers.sikadeer_flash_reader import LARGE_AREA, MAX_AREA  # noqa: E402


class Session:
    """A model that writes one character, which tells how wide the piece was, and remembers what ran beside what."""

    def __init__(self):
        self.lock, self.running, self.together = threading.Lock(), [], []
        self.areas, self.shapes = [], []  # of the pieces, and of the padded tensors they came in

    def run(self, _, feed):
        area = int(np.prod(feed["size"]))
        with self.lock:
            self.running.append(area)
            self.together.append(list(self.running))
            self.areas.append(area)
            self.shapes.append(tuple(feed["image"].shape[2:]))
        time.sleep(0.02)
        with self.lock:
            self.running.remove(area)
        frames = np.full((1, 2 * feed["image"].shape[3] // 16, 4), -10.0, np.float32)
        frames[0, :, 0] = -1.0
        frames[0, 0, 1 + int(feed["size"][1]) % 3] = 0.0
        return [frames, frames]


class Pieces(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(sikadeer_flash_reader, "cpu_session", return_value=self.session), \
                mock.patch.object(sikadeer_flash_reader, "version_of", return_value=None):
            pathlib.Path(folder, "charset.json").write_text(json.dumps(["甲", "乙", "丙"]), encoding="utf-8")
            self.reader = sikadeer_flash_reader.SikaDeerFlashReader(pathlib.Path(folder), 4)
        self.addCleanup(self.reader.lanes.shutdown)

    def read(self, *sizes):
        lines = [np.zeros((*size, 3), np.uint8) for size in sizes]
        return [line.text for line in self.reader.read(lines, [False] * len(lines))]

    def test_a_box_around_half_a_photo_is_scaled_down(self):
        self.read((1068, 1082), (1280, 1280), (3000, 3000))
        for area in self.session.areas:
            self.assertAlmostEqual(area / MAX_AREA, 1, places=2)

    def test_a_line_keeps_its_size(self):
        """The largest pieces of the public test pages that hold text."""
        self.read((394, 1280), (222, 1280), (100, 1261), (48, 300))
        self.assertEqual(sorted(self.session.shapes), [(64, 320), (128, 1280), (224, 1280), (416, 1280)])

    def test_large_pieces_are_read_one_at_a_time_and_every_line_gets_its_own_reading(self):
        sizes = [(700, 700), (50, 301), (600, 602), (50, 302), (50, 303), (700, 701), (50, 304), (50, 305)]
        self.assertEqual(self.read(*sizes), ["甲乙丙"[width % 3] for _, width in sizes])
        for together in self.session.together:
            if max(together) > LARGE_AREA:
                self.assertEqual(len(together), 1)
        self.assertGreater(max(map(len, self.session.together)), 1)  # the others still run side by side


if __name__ == "__main__":
    unittest.main()
