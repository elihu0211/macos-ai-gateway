"""The full reader gives the GPU memory PyTorch keeps back after every job. The model is a stand-in."""
import contextlib
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/ocr/src"))

from recognizers import sikadeer_full_reader as full  # noqa: E402

PAGE = np.zeros((48, 96, 3), np.uint8)


class GivesMemoryBack(unittest.TestCase):
    def setUp(self):
        self.done: list[str] = []
        self.answer = mock.Mock(side_effect=lambda model, images, task: self.did("read", [("字", {"stop": "eos"})] * len(images)))
        for target, name, stub in (
                (full, "load", lambda *_, **__: ("model", ["字"])), (full, "llm_read", self.answer),
                (full, "read", lambda *_, **__: self.did("read", {"text": "{}", "stop": "eos"})),
                (full.torch, "autocast", lambda *_, **__: contextlib.nullcontext()),
                (full.torch.mps, "empty_cache", lambda: self.did("give back"))):
            patcher = mock.patch.object(target, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    def did(self, what, result=None):
        self.done.append(what)
        return result

    def test_after_every_job_on_the_gpu(self):
        reader = full.SikaDeerFullReader(Path("unused"), "mps")
        self.assertEqual(reader.read_lines([PAGE, PAGE]), ["字", "字"])
        self.assertEqual(reader.read(PAGE)["text"], "字")
        self.assertEqual(reader.read(PAGE, "kv")["text"], "{}")
        self.assertEqual(self.done, ["read", "give back"] * 3)

    def test_after_a_job_that_failed(self):
        self.answer.side_effect = RuntimeError("no")
        with self.assertRaises(RuntimeError):
            full.SikaDeerFullReader(Path("unused"), "mps").read(PAGE)
        self.assertEqual(self.done, ["give back"])

    def test_not_on_the_cpu(self):
        with mock.patch.object(full.torch, "set_num_threads"):
            reader = full.SikaDeerFullReader(Path("unused"), "cpu")
        reader.read(PAGE)
        self.assertEqual(self.done, ["read"])


if __name__ == "__main__":
    unittest.main()
