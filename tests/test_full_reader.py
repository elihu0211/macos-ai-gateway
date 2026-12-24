"""The full reader gives the GPU memory PyTorch keeps back after every job. The model is a stand-in."""
import contextlib
import json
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


class Fields(unittest.TestCase):
    """The model also lists lines without a value; the package refuses the whole answer for them."""

    def read(self, text, status="invalid", page=()):
        with mock.patch.object(full, "load", return_value=("model", ["字"])), mock.patch.object(full.torch, "set_num_threads"), \
                mock.patch.object(full, "read", return_value={"text": text, "stop": "eos", "status": status}), \
                mock.patch.object(full, "read_page_lines", return_value={"text": "\n".join(page)}) as lines:
            return full.SikaDeerFullReader(Path("unused"), "cpu").read(PAGE, "kv"), lines

    @staticmethod
    def answer(*fields):
        return json.dumps({"schema_version": "twocr_v1", "fields": [
            {"key": key, **({"value": value} if value is not None else {}), "source": "printed", "bbox": [1, 1, 2, 2]}
            for key, value in fields]}, ensure_ascii=False)

    def test_the_whole_ones_are_kept_and_checked_against_the_page(self):
        out, _ = self.read(self.answer(("標題", None), ("姓名", "王小華"), ("重量", "230公斤"), ("備註", "")),
                           page=["姓名 王小明", "重量 ２３０ 公斤"])
        self.assertEqual(out["status"], "repaired")
        self.assertEqual([(field["key"], field["value"]) for field in json.loads(out["text"])["fields"]],
                         [("姓名", "⟦王小華|?⟧"), ("重量", "230公斤"), ("備註", "")])

    def test_what_is_valid_or_beyond_repair_is_left_as_it_is(self):
        for text, status in ((self.answer(("姓名", "王小明")), "valid"), ("{", "invalid"), ("[]", "invalid"),
                             ('{"fields": [1]}', "invalid"), (self.answer(("標題", None)), "invalid")):
            out, lines = self.read(text, status)
            self.assertEqual((out["text"], out["status"]), (text, status))
            lines.assert_not_called()

    def test_read_kv_fast_and_verify_kv(self):
        raw = self.answer(("姓名", "王小明"), ("重量", "230公斤"), ("日期", "2026/12/99"))
        with mock.patch.object(full, "load", return_value=("model", ["字"])), \
                mock.patch.object(full.torch, "set_num_threads"), \
                mock.patch.object(full, "llm_read", return_value=[(raw, {"stop": "eos"})]) as llm:
            fast = full.SikaDeerFullReader(Path("unused"), "cpu").read_kv_fast(PAGE)
        llm.assert_called_once()
        self.assertEqual(fast["status"], "valid")
        verified = full.verify_kv(fast, ["姓名 王小明", "重量 ２３０ 公斤"])
        self.assertEqual([(f["key"], f["value"], f["source"]) for f in json.loads(verified["text"])["fields"]],
                         [("姓名", "王小明", "unknown"), ("重量", "230公斤", "unknown"), ("日期", "⟦2026/12/99|?⟧", "unknown")])

        broken = self.answer(("標題", None), ("姓名", "王小華"))
        repaired = full.verify_kv({"text": broken, "stop": "eos", "status": "invalid"}, ["姓名 王小明"])
        self.assertEqual(repaired["status"], "repaired")
        self.assertEqual([(f["key"], f["value"]) for f in json.loads(repaired["text"])["fields"]],
                         [("姓名", "⟦王小華|?⟧")])

        unparseable = {"text": "{", "stop": "eos", "status": "invalid"}
        self.assertEqual(full.verify_kv(unparseable, ["姓名 王小明"]), unparseable)


if __name__ == "__main__":
    unittest.main()
