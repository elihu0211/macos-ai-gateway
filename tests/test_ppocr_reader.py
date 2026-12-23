import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import load_config, wants_traditional_only  # noqa: E402
from recognizers import ppocr_v6_reader, sikadeer_flash_reader  # noqa: E402


class OneFrame:
    """A model that is 90 % sure of the Simplified form and gives the Traditional one the rest."""

    def get_inputs(self):
        return [mock.Mock()]

    def run(self, _, feed):
        batch = len(next(iter(feed.values())))
        return [np.tile(np.array([[0.0, 0.9, 0.1, 0.0]], np.float32), (batch, 1, 1))]


class SimplifiedForms(unittest.TestCase):
    def read(self, traditional_only):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "inference.yml").write_text(
                "PostProcess: {character_dict: ['\u8425', '\u71df']}", encoding="utf-8")
            with mock.patch.object(ppocr_v6_reader, "cpu_session", return_value=OneFrame()):
                reader = ppocr_v6_reader.PPOCRv6Reader(pathlib.Path(folder), 1, traditional_only=traditional_only)
            return reader.read([np.zeros((48, 48, 3), np.uint8)])[0]

    def test_a_simplified_form_never_wins(self):
        read = self.read(True)
        self.assertEqual(read.text, "\u71df")
        self.assertAlmostEqual(read.confidence, 0.1)  # the doubt stays visible

    def test_the_model_is_left_alone_otherwise(self):
        self.assertEqual(self.read(False).text, "\u8425")

    def test_the_second_reader_follows_the_same_setting(self):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "charset.json").write_text(json.dumps(["\u8425", "\u71df"]), encoding="utf-8")
            frame = np.log(np.array([[1e-9, 0.9, 0.1]], np.float32))
            for traditional_only, text in ((True, "\u71df"), (False, "\u8425")):
                with mock.patch.object(sikadeer_flash_reader, "cpu_session"):
                    reader = sikadeer_flash_reader.SikaDeerFlashReader(pathlib.Path(folder), 1,
                                                                       traditional_only=traditional_only)
                self.assertEqual(reader._decode(frame, reader.classes("")).text, text)
                self.assertEqual(reader._decode(frame, reader.classes("\u71df")).text, "" if traditional_only else text)

    def test_the_languages_decide(self):
        self.assertTrue(wants_traditional_only("zh-Hant,en-US"))
        for languages in ("zh-Hant,zh-Hans", "zh-Hant,ja-JP", "en-US"):
            self.assertFalse(wants_traditional_only(languages), languages)
        with mock.patch.dict("os.environ", {"OCR_LANGUAGES": "zh-Hans,en-US"}):
            self.assertFalse(load_config().recognizer.traditional_only)


if __name__ == "__main__":
    unittest.main()
