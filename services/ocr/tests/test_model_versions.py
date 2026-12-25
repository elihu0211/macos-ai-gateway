"""model_versions of a result: the weights that read the page, taken from the files that were loaded.

The model folders are made up here, as a fine-tuned one would be, and the ONNX sessions are stand-ins.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import base64
import dataclasses
import hashlib
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import jobs  # noqa: E402
import worker  # noqa: E402
from pipeline import detector, orientation, structure  # noqa: E402
from pipeline.versions import version_of  # noqa: E402
from recognizers import ppocr_v6_reader, sikadeer_flash_reader  # noqa: E402
from recognizers.base import LineRead  # noqa: E402

# what each made up model file holds, and so what its version has to be
FILES = {"ppocr/det/inference.onnx": b"det", "ppocr/rec/inference.onnx": b"rec",
         "orientation/inference.onnx": b"orientation", "flash/onnx/flash.int8.onnx": b"flash",
         "structure/layout/inference.onnx": b"layout", "structure/table/inference.onnx": b"table"}
SETTINGS = {"ppocr/det/inference.yml": "PostProcess: {thresh: 0.3, box_thresh: 0.6, unclip_ratio: 1.5}",
            "ppocr/rec/inference.yml": "PostProcess: {character_dict: [a]}",
            "flash/charset.json": '["a"]',
            "structure/layout/inference.yml": "{label_list: [text], draw_threshold: 0.5}",
            "structure/table/inference.yml": "PostProcess: {character_dict: [<tr>]}"}


def version(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()[:12]


PPOCR = {"pp_ocrv6_det": version(b"det"), "pp_ocrv6_rec": version(b"rec"), "orientation": version(b"orientation")}
BOTH = {**PPOCR, "sikadeer_flash": version(b"flash")}


class Session:
    """A model that finds nothing on any page."""

    def __init__(self, model, threads):
        self.model = pathlib.Path(model).parent.name

    def get_inputs(self):
        return [types.SimpleNamespace(name="x")]

    def run(self, outputs, feed):
        if self.model == "orientation":
            return [np.zeros((1, 4), np.float32)]
        if self.model == "layout":
            return [np.zeros((0, 7), np.float32)]
        return [np.zeros((1, 1, *feed["x"].shape[2:]), np.float32)]


def png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(out, "PNG")
    return out.getvalue()


IMAGE = "data:image/png;base64," + base64.b64encode(png()).decode()


class Models(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = pathlib.Path(temporary.name)
        for name, content in FILES.items():
            self.write(name, content)
        for name, text in SETTINGS.items():
            self.write(name, text.encode())
        models = dataclasses.replace(jobs.config.models, ppocr=self.folder / "ppocr", sikadeer=self.folder / "flash",
                                     orientation=self.folder / "orientation", structure=self.folder / "structure")
        config = dataclasses.replace(
            jobs.config, models=models, coreml=dataclasses.replace(jobs.config.coreml, enabled=False),
            preprocess=dataclasses.replace(jobs.config.preprocess, orientation=True),
            recognizer=dataclasses.replace(jobs.config.recognizer, b_backend="onnx"))
        for target, name, value in (
                (jobs, "config", config), (jobs, "loaded", {}), (worker, "config", config),
                *((module, "cpu_session", Session) for module in
                  (detector, orientation, structure, ppocr_v6_reader, sikadeer_flash_reader))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name: str, content: bytes) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def full_model(self, content: bytes = b"full"):
        """A stand-in for the loaded full model, its version taken from a file as the real reader takes it."""
        self.write("full/model.safetensors", content)
        reader = types.SimpleNamespace(version=version_of(self.folder / "full" / "model.safetensors"),
                                       read=lambda pixels, task: {"text": "字", "stop": "eos"},
                                       read_lines=lambda crops: ["字"] * len(crops))
        patcher = mock.patch.object(jobs, "full", lambda: reader)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_readers_name_the_files_they_loaded(self):
        _, single = jobs.pp_ocr(IMAGE)
        self.assertEqual(single["model_versions"], PPOCR)
        _, dual, _ = jobs.first_pass(IMAGE)
        self.assertEqual(dual["model_versions"], BOTH)

    def test_other_weights_give_another_version(self):
        self.write("ppocr/rec/inference.onnx", b"fine-tuned")
        _, result = jobs.pp_ocr(IMAGE)
        self.assertEqual(result["model_versions"]["pp_ocrv6_rec"], version(b"fine-tuned"))

    def test_a_model_that_is_not_used_is_not_named(self):
        (self.folder / "orientation" / "inference.onnx").unlink()
        _, result = jobs.pp_ocr(IMAGE)
        self.assertNotIn("orientation", result["model_versions"])

    def test_a_file_that_cannot_be_read_has_no_version(self):
        self.assertIsNone(version_of(self.folder / "nothing"))
        self.assertIsNone(version_of(self.folder))  # a folder

    def test_layout_and_table_models_are_added(self):
        _, result = jobs.pp_ocr(IMAGE)
        document = jobs.describe((IMAGE, result, "markdown"))
        self.assertEqual(document["model_versions"],
                         {**PPOCR, "layout": version(b"layout"), "table": version(b"table")})
        self.assertEqual(result["model_versions"], PPOCR)

    def test_the_full_model_on_a_whole_page(self):
        self.full_model(b"fine-tuned full")
        with mock.patch.object(jobs, "orientation", lambda: None):
            _, result = jobs.read_page((IMAGE, "kv"))
        self.assertEqual(result["model_versions"], {"sikadeer_full": version(b"fine-tuned full")})

    def test_the_decoder_is_named_only_when_it_read(self):
        self.full_model()
        _, result, _ = jobs.first_pass(IMAGE)
        readings = jobs.read_disputed(["a crop", "another"])
        self.assertEqual(worker.settled(dict(result), None, "busy")["model_versions"], BOTH)
        self.assertEqual(worker.settled(dict(result), readings, "used")["model_versions"],
                         {**BOTH, "sikadeer_full": version(b"full")})

    def test_apple_vision_is_named_by_the_system(self):
        with mock.patch.object(jobs.vision, "vision_lines", lambda image: []):
            _, result = jobs.apple_vision(IMAGE)
        self.assertRegex(result["model_versions"]["apple_vision"], r"^macOS \d+(\.\d+)*, revision \d+$")

    async def test_a_json_answer_carries_them(self):
        async def run_fast(function, payload, request):
            return function(payload)

        async def answer(**fields: Any) -> str:
            body = worker.ChatRequest.model_validate({"model": "pp-ocr", "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": IMAGE}}]}], **fields})
            request: Any = None
            reply = await worker.answer(body, request)
            return reply["choices"][0]["message"]["content"]

        with mock.patch.object(worker, "run_fast", run_fast):
            content = await answer(response_format={"type": "json_object"})
        self.assertEqual(json.loads(content)["model_versions"], PPOCR)

    def disputed_line(self) -> None:
        """One Chinese line on which the two readers disagree, so that it goes to the decoder."""
        box = np.array([[4, 4], [60, 4], [60, 20], [4, 20]], np.float32)
        page = Image.new("RGB", (128, 128), "white")
        page.paste("black", (10, 8, 50, 16))  # a box with nothing in it is dropped unread
        page.save(self.folder / "page.png")
        for target, name, stub in (
                (detector.TextDetector, "__call__", lambda detect, image: [box]),
                (ppocr_v6_reader.PPOCRv6Reader, "read",
                 lambda reader, lines, banned="": [LineRead("中文甲", (0.5,) * 3)] * len(lines)),
                (sikadeer_flash_reader.SikaDeerFlashReader, "read",
                 lambda reader, lines, vertical, banned="": [LineRead("中文乙", (0.5,) * 3)] * len(lines))):
            patcher = mock.patch.object(target, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_a_page_of_a_document_carries_them(self):
        self.full_model()
        self.disputed_line()
        store: Any = types.SimpleNamespace(source=lambda job_id: self.folder / "page.png")

        async def run(pool, function, payload, batch=False, tenant="default", priority=1):
            return function(payload)

        job = {"id": "doc_1", "media_type": "image/png", "dpi": 200, "lane": "dual", "model": "hybrid-ocr",
               "task": "text"}
        with mock.patch.object(worker.PoolReader, "run", staticmethod(run)), \
                mock.patch.object(worker, "unavailable", lambda model, task: None), \
                mock.patch.object(worker, "config", dataclasses.replace(
                    jobs.config, full=dataclasses.replace(jobs.config.full, escalate=True))), \
                mock.patch.object(jobs, "present", lambda name: True):
            result = await worker.PoolReader(store).read_page(job, 1)
        self.assertEqual((result["decoder"], result["escalated"]), ("used", 1))
        self.assertEqual(result["model_versions"], {**BOTH, "sikadeer_full": version(b"full")})


class FullReader(unittest.TestCase):
    def test_the_version_is_that_of_the_weights_file(self):
        from recognizers import sikadeer_full_reader

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(sikadeer_full_reader, "load", lambda *_, **__: ("model", [])), \
                mock.patch.object(sikadeer_full_reader.torch, "set_num_threads"):
            (pathlib.Path(folder) / "model.safetensors").write_bytes(b"full")
            reader = sikadeer_full_reader.SikaDeerFullReader(pathlib.Path(folder), "cpu")
        self.assertEqual(reader.version, version(b"full"))


if __name__ == "__main__":
    unittest.main()
