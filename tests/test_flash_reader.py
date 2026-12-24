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


class GpuFallback(unittest.TestCase):
    def _make_reader(self, gpu):
        session = Session()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(sikadeer_flash_reader, "cpu_session", return_value=session), \
                mock.patch.object(sikadeer_flash_reader, "version_of", return_value=None):
            pathlib.Path(folder, "charset.json").write_text(json.dumps(["甲", "乙", "丙"]), encoding="utf-8")
            reader = sikadeer_flash_reader.SikaDeerFlashReader(pathlib.Path(folder), 4)
        self.addCleanup(reader.lanes.shutdown)
        reader.gpu = gpu
        return reader, session

    def test_gpu_batches_small_lines_and_isolates_large_pieces(self):
        batches = []

        class FakeGpu:
            def read(self, tensor, sizes, vertical, banned):
                batches.append((tensor.shape[0], sizes.copy()))
                batch = tensor.shape[0]
                frames = 2 * (tensor.shape[3] // 16)
                best = np.zeros((batch, frames), np.int32)
                for row in range(batch):
                    best[row, 0] = 1 + int(sizes[row, 1]) % 3
                score = np.full((batch, frames), 0.95, np.float32)
                lengths = np.full((batch,), frames, np.int32)
                return best, score, lengths

        reader, session = self._make_reader(FakeGpu())
        sizes = [(700, 700), (50, 301), (600, 602), (50, 302), (50, 303), (50, 304)]
        lines = [np.zeros((*size, 3), np.uint8) for size in sizes]
        texts = [line.text for line in reader.read(lines, [False] * len(lines))]
        self.assertEqual(texts, ["甲乙丙"[width % 3] for _, width in sizes])
        self.assertEqual(session.areas, [])  # CPU ONNX was not touched
        self.assertEqual(sorted(b for b, _ in batches), [1, 1, 4])
        for batch_size, batch_sizes in batches:
            if any(int(h * w) > LARGE_AREA for h, w in batch_sizes):
                self.assertEqual(batch_size, 1)

    def test_gpu_returning_none_falls_back_to_cpu_onnx(self):
        class FailingGpu:
            def read(self, tensor, sizes, vertical, banned):
                return None

        reader, session = self._make_reader(FailingGpu())
        lines = [np.zeros((50, 301, 3), np.uint8), np.zeros((50, 302, 3), np.uint8)]
        texts = [line.text for line in reader.read(lines, [False, False])]
        self.assertEqual(texts, ["甲乙丙"[301 % 3], "甲乙丙"[302 % 3]])
        self.assertEqual(len(session.areas), 2)

    def test_load_torch_uses_fallback_safetensors_when_flash_folder_lacks_one(self):
        import sys as _sys

        with tempfile.TemporaryDirectory() as root:
            flash_dir = pathlib.Path(root, "flash")
            full_dir = pathlib.Path(root, "full")
            flash_dir.mkdir()
            full_dir.mkdir()
            (flash_dir / "config.json").write_text(json.dumps({"encoder": {}}), encoding="utf-8")
            (full_dir / "model.safetensors").write_bytes(b"")
            opened = []

            class FakeSafeOpen:
                def __init__(self, path, framework, device):
                    opened.append(path)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def keys(self):
                    return []

            fake_model = mock.Mock()
            fake_model.eval.return_value = fake_model
            fake_encoder = mock.Mock()
            fake_model_mod = mock.Mock(FlashOCR=mock.Mock(return_value=fake_model))
            fake_safetensors = mock.Mock(safe_open=FakeSafeOpen)
            with mock.patch.dict(_sys.modules, {
                "safetensors": fake_safetensors,
                "sikadeer_flash": mock.Mock(),
                "sikadeer_flash.encoder": fake_encoder,
                "sikadeer_flash.model": fake_model_mod,
            }):
                sikadeer_flash_reader.load_torch(flash_dir, 4, fallback=full_dir)
            self.assertEqual(opened, [str(full_dir / "model.safetensors")])


if __name__ == "__main__":
    unittest.main()
