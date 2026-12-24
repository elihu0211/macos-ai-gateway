"""The GPU sessions of the detector and of reader A: which shape holds an input, how it is padded and cut, and that
anything that goes wrong ends on the CPU. No model and no CoreML provider is needed: the sessions are fakes."""
import dataclasses
import functools
import pathlib
import sys
import tempfile
import types
import unittest
from typing import Any, cast
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import load_config  # noqa: E402
from pipeline import detector, fixed_shapes  # noqa: E402
from recognizers import ppocr_v6_reader  # noqa: E402

SHIPPED = load_config()


class Session:
    """What ONNX Runtime's session gives: an input name and shape, and run()."""

    def __init__(self, shape, output=None, fail=False):
        self.shape, self.output, self.fail, self.fed = shape, output, fail, []

    def get_inputs(self):
        return [types.SimpleNamespace(name="x", shape=self.shape)]

    def run(self, _, feed):
        if self.fail:
            raise RuntimeError("Core ML says no")
        self.fed.append(feed["x"])
        return [self.output(feed["x"]) if self.output else np.zeros(1, np.float32)]


FREE = ["batch", 3, 48, "width"]  # reader A's input as the model declares it


def shapes(cpu, wanted, build=None):
    """FixedShapes over fake sessions: `build` makes the GPU session of a shape (default: one that echoes its input)."""
    with tempfile.TemporaryDirectory() as folder:
        model = pathlib.Path(folder, "inference.onnx")
        model.write_bytes(b"model")
        make = build or (lambda self, model, shape, folder: Session(FREE, lambda x: x))
        with mock.patch.object(fixed_shapes.FixedShapes, "_build", make):
            return fixed_shapes.FixedShapes(model, cast("Any", cpu), wanted, pathlib.Path(folder, "cache"))


class Fit(unittest.TestCase):
    def setUp(self):
        self.gpu = shapes(Session(FREE), [(8, 3, 48, 320), (8, 3, 48, 640), (8, 3, 48, 1280)])

    def test_the_smallest_shape_that_holds_it(self):
        self.assertEqual(self.gpu.fit((3, 3, 48, 320)), (8, 3, 48, 320))
        self.assertEqual(self.gpu.fit((8, 3, 48, 321)), (8, 3, 48, 640))
        self.assertEqual(self.gpu.fit((8, 3, 48, 1280)), (8, 3, 48, 1280))

    def test_nothing_holds_a_larger_one(self):
        self.assertIsNone(self.gpu.fit((8, 3, 48, 1281)))
        self.assertIsNone(self.gpu.fit((9, 3, 48, 320)))

    def test_a_fixed_dimension_has_to_be_equal(self):
        self.assertIsNone(self.gpu.fit((8, 3, 32, 320)))  # padding the height would change what the model sees

    def test_a_shape_that_wastes_too_much_is_left_to_the_cpu(self):
        self.assertEqual(self.gpu.fit((8, 3, 48, 200), waste=4.0), (8, 3, 48, 320))
        self.assertIsNone(self.gpu.fit((8, 3, 48, 64), waste=4.0))

    def test_of_two_as_large_the_one_shaped_like_the_input_is_taken_whatever_their_order(self):
        both = [(1, 3, 1536, 2048), (1, 3, 2048, 1536)]
        for order in (both, both[::-1]):
            fit = functools.partial(fixed_shapes.smallest, order, ["n", 3, "h", "w"])
            self.assertEqual(fit((1, 3, 1184, 832)), (1, 3, 2048, 1536))
            self.assertEqual(fit((1, 3, 832, 1184)), (1, 3, 1536, 2048))

    def test_a_shape_of_the_wrong_rank_is_left_out(self):
        gpu = shapes(Session(FREE), [(8, 3, 48), (8, 3, 48, 320)])
        self.assertEqual(list(gpu.sessions), [(8, 3, 48, 320)])


class Run(unittest.TestCase):
    def test_a_shape_with_a_session_runs_on_it_and_any_other_on_the_cpu(self):
        cpu = Session(FREE, lambda x: x + 1)
        gpu = shapes(cpu, [(8, 3, 48, 320)])
        on_gpu = np.zeros((8, 3, 48, 320), np.float32)
        self.assertEqual(float(gpu.run(on_gpu).max()), 0.0)
        self.assertEqual(float(gpu.run(np.zeros((2, 3, 48, 100), np.float32)).max()), 1.0)
        self.assertEqual(len(cpu.fed), 1)

    def test_a_session_that_fails_gives_the_shape_to_the_cpu(self):
        cpu = Session(FREE, lambda x: x + 1)
        gpu = shapes(cpu, [(8, 3, 48, 320)], lambda self, model, shape, folder: Session(FREE, fail=True))
        tensor = np.zeros((8, 3, 48, 320), np.float32)
        self.assertEqual(float(gpu.run(tensor).max()), 1.0)
        self.assertNotIn((8, 3, 48, 320), gpu.sessions)

    def test_a_build_that_fails_leaves_the_shape_out(self):
        def broken(self, model, shape, folder):
            raise RuntimeError("cannot compile")

        gpu = shapes(Session(FREE), [(8, 3, 48, 320)], broken)
        self.assertEqual(gpu.sessions, {})
        self.assertIsNone(gpu.fit((8, 3, 48, 320)))


class Switch(unittest.TestCase):
    model = pathlib.Path("inference.onnx")

    def test_off_means_the_cpu(self):
        off = dataclasses.replace(SHIPPED.coreml, enabled=False)
        self.assertIsNone(fixed_shapes.on_gpu(self.model, cast("Any", Session(FREE)), [(8, 3, 48, 320)], off))

    def test_no_provider_means_the_cpu(self):
        on = dataclasses.replace(SHIPPED.coreml, enabled=True)
        with mock.patch.object(fixed_shapes.onnxruntime, "get_available_providers", return_value=["CPUExecutionProvider"]):
            self.assertIsNone(fixed_shapes.on_gpu(self.model, cast("Any", Session(FREE)), [(8, 3, 48, 320)], on))

    def test_the_defaults_and_the_environment(self):
        options = load_config().coreml
        self.assertTrue(options.enabled)  # GPU-first default for Mac Studio M5 Max 48 GB
        self.assertEqual((options.rec_widths, options.rec_batch), ([320, 480, 640, 960, 1280, 1920], 4))
        self.assertEqual(options.det_shapes, [[1024, 1024], [2048, 1536], [1536, 2048]])  # each one costs memory
        for value, enabled in (("", True), ("false", False), ("true", True)):
            with mock.patch.dict("os.environ", {"OCR_COREML": value}):
                self.assertEqual(load_config().coreml.enabled, enabled, value)


class Gpu:
    """A FixedShapes that records what it is given and answers with frames for the whole canvas it got."""

    def __init__(self, buckets, output=None):
        self.buckets, self.output, self.given = buckets, output or (lambda tensor: np.zeros(1, np.float32)), []

    def fit(self, shape, waste=None):
        return next((b for b in self.buckets if all(x >= y for x, y in zip(b, shape))), None)

    def run(self, tensor):
        self.given.append(tensor)
        return self.output(tensor)


class Read(unittest.TestCase):
    """Reader A's lines on the GPU: padded to the shape, cut back to the canvas, the winner of every frame."""

    def setUp(self):
        self.given = []

        def output(tensor):  # class 1 where a line has ink, class 2 elsewhere; 8 pixels a frame
            self.given.append(tensor.copy())
            out = np.zeros((tensor.shape[0], tensor.shape[3] // 8, 3), np.float32)
            out[:, :, 1] = tensor[:, 0, 0, ::8]
            out[:, :, 2] = 0.25
            return out

        self.gpu = shapes(Session(FREE), [(2, 3, 48, 640), (2, 3, 48, 1280)],
                          lambda self, model, shape, folder: Session(FREE, output))

    def test_lines_are_padded_to_the_shape_and_the_frames_are_cut_to_the_canvas(self):
        read = self.gpu.read(np.full((1, 3, 48, 400), 0.5, np.float32), [])
        assert read is not None
        best, score = read
        self.assertEqual(self.given[0].shape, (2, 3, 48, 640))
        self.assertTrue((self.given[0][0, :, :, :400] == 0.5).all())
        self.assertEqual(float(self.given[0][1].max()) + float(self.given[0][:, :, :, 400:].max()), 0.0)  # zero
        self.assertEqual(best.shape, (1, 50))  # 400 pixels, 8 to a frame
        self.assertTrue((best == 1).all())
        self.assertTrue((score == 0.5).all())

    def test_more_lines_than_the_shape_holds_take_several_runs(self):
        read = self.gpu.read(np.full((5, 3, 48, 640), 0.5, np.float32), [])
        assert read is not None
        self.assertEqual(len(self.given), 3)
        self.assertEqual(read[0].shape, (5, 80))

    def test_a_banned_class_never_wins(self):
        read = self.gpu.read(np.full((1, 3, 48, 320), 0.5, np.float32), [1])
        assert read is not None
        self.assertTrue((read[0] == 2).all())
        self.assertTrue((read[1] == 0.25).all())

    def test_requests_of_one_width_share_runs_and_keep_their_own_lines(self):
        first = np.full((1, 3, 48, 640), 0.5, np.float32)
        second = np.full((2, 3, 48, 560), 0.75, np.float32)
        (a, b) = self.gpu.read_together([(first, []), (second, [1])])
        self.assertEqual(len(self.given), 2)  # three lines in runs of two, not one run each and one more
        self.assertEqual((a[0].shape, b[0].shape), ((1, 80), (2, 70)))
        self.assertTrue((a[0] == 1).all() and (a[1] == 0.5).all())
        self.assertTrue((b[0] == 2).all())  # banned in this request only

    def test_no_shape_wide_enough_is_left_to_the_caller(self):
        self.assertIsNone(self.gpu.read(np.zeros((1, 3, 48, 2000), np.float32), []))


class ReaderA(unittest.TestCase):
    def reader(self, gpu, cpu=None):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "inference.yml").write_text("PostProcess: {character_dict: ['a']}", encoding="utf-8")
            with mock.patch.object(ppocr_v6_reader, "cpu_session", return_value=cpu or Session(FREE)), \
                    mock.patch.object(ppocr_v6_reader, "on_gpu", return_value=gpu):
                return ppocr_v6_reader.PPOCRv6Reader(pathlib.Path(folder), 1,
                                                     coreml=dataclasses.replace(SHIPPED.coreml, rec_batch=2))

    def test_the_gpu_reads_two_lines_a_call_at_the_width_of_the_shape_that_holds_them(self):
        asked, widest = [], []

        def answer(tensor):  # the class of every frame is 1, "a", as long as the canvas
            widest.append(tensor.shape[3])
            frames = np.zeros((2, tensor.shape[3] // 8, 3), np.float32)
            frames[:, 0, 1] = 1.0
            return frames

        gpu = shapes(Session(FREE), [(2, 3, 48, 320), (2, 3, 48, 640), (2, 3, 48, 960)],
                     lambda self, model, shape, folder: Session(FREE, answer))
        reader = self.reader(gpu)
        with mock.patch.object(gpu, "read", side_effect=lambda t, b: asked.append(t.shape) or
                               fixed_shapes.FixedShapes.read(gpu, t, b)):
            lines = [np.full((48, width, 3), 255, np.uint8) for width in (900, 100, 600, 200, 500)]
            read = reader.read(lines)
        self.assertEqual([(shape[0], shape[3]) for shape in asked], [(2, 320), (2, 640), (1, 960)])
        self.assertEqual(widest, [320, 640, 960])  # 100 and 200, 500 and 600, 900 alone
        self.assertEqual([r.text for r in read], ["a"] * 5)

    def test_a_line_gets_the_same_input_whatever_is_read_with_it(self):
        given = []

        def answer(tensor, banned):
            given.extend(tensor)
            frames = (len(tensor), tensor.shape[3] // 8)
            return np.zeros(frames, np.int32), np.zeros(frames, np.float32)

        line, others = np.full((48, 254, 3), 90, np.uint8), [np.full((48, w, 3), 200, np.uint8) for w in (60, 500, 1400)]
        reader = self.reader(None)
        with mock.patch.object(reader, "frames", answer):
            reader.read([line])
            alone = given.pop()
            reader.read([others[0], line, *others[1:]])
        self.assertEqual(sorted(tensor.shape[2] for tensor in given), [320, 320, 500, 1400])
        self.assertTrue(any(np.array_equal(tensor, alone) for tensor in given))

    def test_what_the_gpu_does_not_read_goes_to_the_cpu(self):
        cpu = Session(FREE, lambda x: np.ones((len(x), 5, 3), np.float32))
        gpu = shapes(Session(FREE), [(2, 3, 48, 320)])
        best, score = self.reader(gpu, cpu).frames(np.zeros((1, 3, 48, 2000), np.float32), [0])
        self.assertEqual((best.shape, score.shape), ((1, 5), (1, 5)))
        self.assertTrue((best == 1).all())  # class 0 is banned here
        self.assertEqual(len(cpu.fed), 1)


class Detector_(unittest.TestCase):
    def detector(self, gpu):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "inference.yml").write_text(
                "PostProcess: {thresh: 0.3, box_thresh: 0.6, unclip_ratio: 1.5}", encoding="utf-8")
            cpu = Session(["n", 3, "h", "w"], lambda x: np.full((1, 1, x.shape[2], x.shape[3]), 0.25, np.float32))
            with mock.patch.object(detector, "cpu_session", return_value=cpu), \
                    mock.patch.object(detector, "on_gpu", return_value=gpu):
                return detector.TextDetector(pathlib.Path(folder), SHIPPED.detector, 1, SHIPPED.coreml)

    def test_a_page_is_padded_with_zero_and_the_map_is_cut_to_the_page(self):
        gpu = Gpu([(1, 3, 128, 128)], lambda tensor: np.full((1, 1, 128, 128), 0.5, np.float32))
        page = np.arange(64 * 96 * 3, dtype=np.float32).reshape(64, 96, 3)
        probability = self.detector(gpu).probability_map(page)
        given = gpu.given[0]
        self.assertEqual(given.shape, (1, 3, 128, 128))
        self.assertTrue((given[0, :, :64, :96] == page.transpose(2, 0, 1)).all())  # the page, untouched
        self.assertFalse(given[0, :, 64:].any())  # nothing of the page is drawn out below it
        self.assertFalse(given[0, :, :, 96:].any())  # or beside it
        self.assertEqual(probability.shape, (64, 96))

    def test_a_page_no_shape_holds_goes_to_the_cpu(self):
        probability = self.detector(Gpu([(1, 3, 64, 64)])).probability_map(np.ones((64, 96, 3), np.float32))
        self.assertEqual(probability.shape, (64, 96))
        self.assertEqual(float(probability.max()), 0.25)  # the CPU session's answer


if __name__ == "__main__":
    unittest.main()
