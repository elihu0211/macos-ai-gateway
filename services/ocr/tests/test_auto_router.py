"""Unit tests for the two-stage `auto-ocr` smart router in services/ocr/worker.py."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast
from unittest import mock

import cv2
import numpy as np
from fastapi import Request
from PIL import Image

OCR_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = OCR_DIR.parents[1]
for p in (str(ROOT / "lib"), str(OCR_DIR), str(OCR_DIR / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

import jobs  # noqa: E402
import worker  # noqa: E402
from documents import render  # noqa: E402
from recognizers.base import ReadOptions  # noqa: E402


def _fake_request(headers: dict[str, str] | None = None) -> Request:
    return cast(Request, types.SimpleNamespace(headers=headers or {}))


def _clean_page() -> Image.Image:
    arr = np.full((300, 400, 3), 255, dtype=np.uint8)
    for y in range(40, 260, 40):
        cv2.rectangle(arr, (40, y), (360, y + 10), (20, 20, 20), -1)
    return Image.fromarray(arr)


class AutoRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_pre_pass_watermark_escalates_without_fast_pass(self) -> None:
        arr = np.asarray(_clean_page()).copy()
        arr[140:210, 60:340] = 190
        wm_img = Image.fromarray(arr)
        fast_mock = mock.AsyncMock()
        with (
            mock.patch.object(jobs, "load", return_value=wm_img),
            mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM_WM"),
            mock.patch.object(worker, "run_fast", fast_mock),
        ):
            size, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(size, wm_img.size)
        self.assertEqual(result["text"], "VLM_WM")
        self.assertEqual(result["routed_to"], "paddleocr-vl")
        self.assertEqual(result["route_reason"], "watermark")
        fast_mock.assert_not_awaited()

    async def test_post_pass_vertical_layout_escalates(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_VERTICAL",
            "lines": [
                {"bbox": [100, 20, 120, 200], "confidence": 0.96},
                {"bbox": [150, 20, 170, 200], "confidence": 0.96},
            ],
        }
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM_VERTICAL"),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "VLM_VERTICAL")
        self.assertEqual(result["routed_to"], "paddleocr-vl")
        self.assertEqual(result["route_reason"], "vertical_layout")

    async def test_post_pass_fallback_when_vlm_unavailable(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_FALLBACK",
            "lines": [{"bbox": [100, 20, 120, 200], "confidence": 0.95}],
        }
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", return_value=None),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "FAST_FALLBACK")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fallback:vertical_layout")

    def test_auto_ocr_is_unavailable_only_when_ppocr_weights_are_missing(self) -> None:
        with mock.patch.object(jobs, "present", side_effect=lambda name: name == "ppocr"):
            self.assertIsNone(worker.unavailable("auto-ocr", "text"))
        with mock.patch.object(jobs, "present", return_value=False):
            self.assertEqual(worker.unavailable("auto-ocr", "text"),
                             "model files missing for auto-ocr; see scripts/setup.sh")

    async def test_clean_horizontal_stays_on_fast_path(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_OK",
            "lines": [{"bbox": [40, 40, 360, 60], "confidence": 0.97}],
        }
        vlm_mock = mock.Mock()
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "FAST_OK")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fast_ok")
        vlm_mock.assert_not_called()

    async def test_pre_pass_vlm_failure_does_not_retry_vlm_in_post_pass(self) -> None:
        arr = np.asarray(_clean_page()).copy()
        arr[140:210, 60:340] = 190
        wm_img = Image.fromarray(arr)
        fast_result: dict[str, Any] = {
            "text": "FAST_FALLBACK_WM",
            "lines": [{"bbox": [40, 40, 360, 60], "confidence": 0.90}],
        }
        vlm_mock = mock.Mock(return_value=None)
        with (
            mock.patch.object(jobs, "load", return_value=wm_img),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(wm_img.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(vlm_mock.call_count, 1)
        self.assertEqual(result["text"], "FAST_FALLBACK_WM")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fallback:watermark")

    def test_a_page_with_very_little_on_it_is_still_read(self) -> None:
        arr = np.full((2000, 1400, 3), 255, dtype=np.uint8)
        cv2.putText(arr, "A123456789", (200, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
        engine = mock.Mock()
        engine.read_single.return_value = {"text": "A123456789", "lines": []}
        with (
            mock.patch.object(jobs, "load", return_value=Image.fromarray(arr)),
            mock.patch.object(jobs, "engine", return_value=engine),
            mock.patch.object(jobs, "graded", side_effect=lambda _, result, *__: result),
        ):
            _, result = jobs.pp_ocr("src")
        self.assertEqual(result["text"], "A123456789")

    def test_the_answering_process_can_render_pdf_pages_from_several_threads(self) -> None:
        sheets = [Image.new("RGB", (600, 800), (255, 255, 255)) for _ in range(4)]
        with tempfile.TemporaryDirectory() as folder:
            path = str(pathlib.Path(folder) / "four.pdf")
            sheets[0].save(path, save_all=True, append_images=sheets[1:])
            pages = [render.PageRef(path, "application/pdf", number, 72) for number in (1, 2, 3, 4) * 4]
            try:
                with ThreadPoolExecutor(8) as threads:
                    read = list(threads.map(jobs.load, pages))
            finally:
                render.close_pdf_cache()
        self.assertEqual(len(read), 16)

    def test_is_heic_data_uri_detection(self) -> None:
        self.assertTrue(worker._is_heic_data_uri("data:image/heic;base64,AAAA"))
        self.assertTrue(worker._is_heic_data_uri("data:image/HEIF;base64,AAAA"))
        self.assertFalse(worker._is_heic_data_uri("data:image/png;base64,AAAA"))
        self.assertFalse(worker._is_heic_data_uri(b"rawbytes"))


if __name__ == "__main__":
    unittest.main()
