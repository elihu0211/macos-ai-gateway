"""Unit tests for the pluggable `pipeline.preprocess` stage pipeline."""
import pathlib
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import Preprocess  # noqa: E402
from pipeline.preprocess import (  # noqa: E402
    DEFAULT_STAGES,
    PageContext,
    PreprocessPipeline,
    list_stages,
)

OPTIONS = Preprocess(
    max_side=4000,
    min_side=64,
    full_range=True,
    enlarge_below=12,
    enlarge_to=24,
    orientation=False,
    deskew=False,
    deskew_max_angle=10.0,
    denoise="none",
    binarize="none",
    illumination="auto",
    perspective="none",
    border_trim="auto",
    contrast_boost="auto",
)


class _CropTopTen:
    """Example third-party pluggable stage (e.g. a future C++ nanobind operator)."""

    name = "crop_top_ten"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        cropped = np.ascontiguousarray(ctx.image[10:, :])
        shift = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, -10.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        return ctx.updated(cropped, stage=self.name, homography=shift)


class PluggablePipelineTests(unittest.TestCase):
    def test_default_stages_are_registered(self) -> None:
        registered = set(list_stages())
        for stage in DEFAULT_STAGES:
            self.assertIn(stage, registered)

    def test_custom_stage_plugins_compose_matrix_and_timing(self) -> None:
        pipe = PreprocessPipeline([_CropTopTen()])
        page = np.full((200, 300, 3), 248, dtype=np.uint8)
        prepared = pipe.run(page, OPTIONS)
        self.assertEqual(prepared.image.shape[:2], (190, 300))
        self.assertEqual(prepared.applied, ("crop_top_ten",))
        self.assertEqual(len(prepared.timings_ms), 1)
        self.assertEqual(prepared.timings_ms[0][0], "crop_top_ten")
        np.testing.assert_allclose(prepared.original_points(np.array([[0.0, 0.0]])), [[0.0, 10.0]], atol=1e-6)

    def test_presets_build_and_unknown_raises(self) -> None:
        page = np.full((300, 400, 3), 248, dtype=np.uint8)
        for preset in ("default", "scan_clean", "mobile_photo", "accounting_voucher"):
            pipe = PreprocessPipeline.from_preset(preset)
            out = pipe.run(page, OPTIONS)
            self.assertEqual(out.image.shape, page.shape)
        with self.assertRaises(KeyError):
            PreprocessPipeline.from_preset("nonexistent")

    def test_chained_border_trim_preserves_inverse_mapping(self) -> None:
        bordered = np.full((300, 400, 3), 248, dtype=np.uint8)
        bordered[:20, :] = 10
        bordered[-20:, :] = 10
        bordered[:, :15] = 10
        bordered[:, -15:] = 10
        out = PreprocessPipeline.from_preset("accounting_voucher").run(bordered, OPTIONS)
        self.assertIn("border_trim", out.applied)
        np.testing.assert_allclose(out.original_points(np.array([[0.0, 0.0]])), [[15.0, 20.0]], atol=1e-6)


if __name__ == "__main__":
    unittest.main()
