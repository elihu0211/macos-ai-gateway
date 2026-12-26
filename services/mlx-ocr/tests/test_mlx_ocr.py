"""Unit tests for services/mlx-ocr/worker.py (no real weights required)."""
import base64
import io
import pathlib
import sys
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

SERVICE_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = SERVICE_DIR.parents[1]
for p in (str(ROOT / "lib"), str(SERVICE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import worker  # noqa: E402


def _png_data_uri() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class MlxOcrServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(worker.app)

    def test_health(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["model"], "paddleocr-vl")
        self.assertIn("paddleocr-vl", body["models"])
        self.assertIn("uzhi-ocr", body["models"])

    def test_uzhi_ocr_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value="統一編號：12345678"
        ):
            resp = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "uzhi-ocr",
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}],
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["model"], "uzhi-ocr")
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "統一編號：12345678")

    def test_chat_completions_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value="臺北市政府"
        ):
            resp = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "paddleocr-vl",
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}],
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "臺北市政府")

    def test_ocr_endpoint_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value="| 品項 | 金額 |"
        ):
            resp = self.client.post(
                "/v1/ocr",
                json={"model": "paddleocr-vl", "document": {"image_url": _png_data_uri()}, "task": "table"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["pages"][0]["markdown"], "| 品項 | 金額 |")

    def test_heic_is_refused_without_naming_heic(self) -> None:
        raw = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 32
        uri = "data:image/heic;base64," + base64.b64encode(raw).decode("ascii")
        with mock.patch.object(worker, "weights_present", return_value=True):
            resp = self.client.post(
                "/v1/chat/completions",
                json={"model": "paddleocr-vl",
                      "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri}}]}]},
            )
        self.assertEqual(resp.status_code, 400)
        message = resp.json()["detail"]
        self.assertIn("PNG, JPEG, TIFF, WebP or BMP", message)
        self.assertNotIn("HEIC", message)

    def test_error_cases(self) -> None:
        self.assertEqual(
            self.client.post("/v1/chat/completions", json={"model": "other", "messages": []}).status_code,
            404,
        )
        with mock.patch.object(worker, "weights_present", return_value=False):
            self.assertEqual(
                self.client.post(
                    "/v1/chat/completions",
                    json={"model": "paddleocr-vl", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]},
                ).status_code,
                503,
            )
        with mock.patch.object(worker, "weights_present", return_value=True):
            self.assertEqual(
                self.client.post(
                    "/v1/chat/completions",
                    json={"model": "paddleocr-vl", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]},
                ).status_code,
                400,
            )


if __name__ == "__main__":
    unittest.main()
