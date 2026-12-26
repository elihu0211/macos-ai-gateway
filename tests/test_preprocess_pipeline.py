"""Unit tests for the pluggable `pipeline.preprocess` stage pipeline."""
from dataclasses import replace
import pathlib
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import Preprocess, load_config  # noqa: E402
from pipeline.preprocess import (  # noqa: E402
    DEFAULT_STAGES,
    PageContext,
    PreprocessPipeline,
    list_stages,
    pipeline_for,
    prepare,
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

    def test_prepare_honors_preset_and_stages_override(self) -> None:
        page = np.full((300, 400, 3), 248, dtype=np.uint8)
        scan_opts = replace(OPTIONS, preset="scan_clean")
        scan_out = prepare(page, scan_opts)
        self.assertEqual([name for name, _ in scan_out.timings_ms], ["border_trim", "deskew"])

        override_opts = replace(OPTIONS, preset="scan_clean", stages=["border_trim", "illumination"])
        override_out = prepare(page, override_opts)
        self.assertEqual([name for name, _ in override_out.timings_ms], ["border_trim", "illumination"])

    def test_prepare_raises_on_unknown_preset_or_stage(self) -> None:
        page = np.full((200, 200, 3), 248, dtype=np.uint8)
        with self.assertRaises(KeyError):
            prepare(page, replace(OPTIONS, preset="no_such_preset"))
        with self.assertRaises(KeyError):
            prepare(page, replace(OPTIONS, stages=["no_such_stage"]))

    def test_pipeline_for_caches_identical_stage_tuples(self) -> None:
        first = pipeline_for(replace(OPTIONS, preset="scan_clean"))
        second = pipeline_for(replace(OPTIONS, stages=["border_trim", "deskew"]))
        self.assertIs(first, second)

    def test_load_config_includes_preset_and_stages_defaults(self) -> None:
        cfg = load_config()
        self.assertEqual(cfg.preprocess.preset, "default")
        self.assertIsNone(cfg.preprocess.stages)

    def test_native_illumination_matches_reference(self) -> None:
        import cv2
        from pipeline.preprocess.native import apply_illumination_native, native_available

        if not native_available():
            self.skipTest("libpreprocess_native.dylib not built")
        h, w = 800, 600
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        bg = 245.0 - 150.0 * (0.5 * (x / w) + 0.5 * (y / h))
        shadowed = np.clip(np.repeat(bg[:, :, None], 3, axis=2), 0, 255).astype(np.uint8)
        shadowed[200:220, 80:520] = 30
        bg_small = cv2.resize(shadowed[:, :, 0], (240, 320), interpolation=cv2.INTER_AREA)
        target = 235.0
        native_out = apply_illumination_native(shadowed, bg_small, target)
        self.assertIsNotNone(native_out)
        assert native_out is not None
        bg_full = np.maximum(
            cv2.resize(bg_small.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR),
            16.0,
        )
        ref_out = np.clip(shadowed.astype(np.float32) * (target / bg_full[:, :, None]), 0.0, 255.0).round().astype(np.uint8)
        self.assertEqual(native_out.shape, ref_out.shape)
        self.assertEqual(native_out.dtype, ref_out.dtype)
        max_diff = int(np.max(np.abs(native_out.astype(np.int16) - ref_out.astype(np.int16))))
        self.assertLessEqual(max_diff, 1)

    def test_native_estimate_skew_matches_reference(self) -> None:
        import cv2
        from pipeline.preprocess.native import estimate_skew_native, native_available

        if not native_available():
            self.skipTest("libpreprocess_native.dylib not built")
        base = np.zeros((400, 600), dtype=np.uint8)
        for y in range(60, 340, 36):
            base[y : y + 8, 80:520] = 255
        for tilt in (5.0, -5.0):
            rot = cv2.getRotationMatrix2D((300, 200), tilt, 1.0)
            tilted = cv2.warpAffine(base, rot, (600, 400), flags=cv2.INTER_NEAREST)
            got = estimate_skew_native(tilted, 10.0)
            self.assertIsNotNone(got)
            assert got is not None
            # Rotation by -tilt brings a +tilt image back upright.
            self.assertAlmostEqual(got, -tilt, delta=0.5)

    def test_native_slab_pool_zero_copy_and_reuse(self) -> None:
        from pipeline.preprocess.native import NativeSlabPool, native_available

        if not native_available():
            self.skipTest("libpreprocess_native.dylib not built")
        pool = NativeSlabPool(1024, max_slabs=2)
        try:
            with pool.acquire() as s1:
                s1[:4] = [10, 20, 30, 40]
                self.assertEqual(s1.shape, (1024,))
                self.assertEqual(s1.dtype, np.uint8)
                with pool.acquire() as s2:
                    s2[:4] = [50, 60, 70, 80]
                    self.assertEqual(pool.stats(), {"total": 2, "in_use": 2, "reuses": 0})
                    with self.assertRaises(MemoryError):
                        with pool.acquire():
                            pass
            with pool.acquire() as s3:
                self.assertEqual(s3.shape, (1024,))
                self.assertGreaterEqual(pool.stats()["reuses"], 1)
        finally:
            pool.close()
        self.assertEqual(pool.stats(), {"total": 0, "in_use": 0, "reuses": 0})

    def test_apply_illumination_into_with_slab_pool(self) -> None:
        import cv2
        from pipeline.preprocess.native import (
            NativeSlabPool,
            apply_illumination_into,
            apply_illumination_native,
            native_available,
        )

        if not native_available():
            self.skipTest("libpreprocess_native.dylib not built")
        h, w = 800, 600
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        bg = 245.0 - 150.0 * (0.5 * (x / w) + 0.5 * (y / h))
        shadowed = np.clip(np.repeat(bg[:, :, None], 3, axis=2), 0, 255).astype(np.uint8)
        bg_small = cv2.resize(shadowed[:, :, 0], (240, 320), interpolation=cv2.INTER_AREA)
        expected = apply_illumination_native(shadowed, bg_small, 235.0)
        self.assertIsNotNone(expected)
        assert expected is not None
        pool = NativeSlabPool(h * w * 3, max_slabs=1)
        try:
            with pool.acquire() as slab:
                out_view = slab.reshape((h, w, 3))
                self.assertTrue(apply_illumination_into(shadowed, bg_small, 235.0, out_view))
                np.testing.assert_array_equal(out_view, expected)
        finally:
            pool.close()

    def test_watermark_suppress_and_fax_sharpen_stages(self) -> None:
        import cv2
        from pipeline.preprocess.stages.enhance import sharpen_blur, suppress_watermark

        # White page with dark text + light gray watermark band (>= 1.5% coverage)
        img = np.full((300, 400, 3), 255, dtype=np.uint8)
        img[80:96, 40:360] = 20  # dark text
        img[140:200, 60:340] = 190  # light gray watermark
        cleaned = suppress_watermark(img)
        self.assertGreater(float(cleaned[150:190, 80:320].mean()), 245.0)
        self.assertLess(float(cleaned[84:92, 60:340].mean()), 30.0)

        # Blurred high-contrast text should gain Laplacian sharpness
        crisp = np.full((300, 400, 3), 255, dtype=np.uint8)
        cv2.rectangle(crisp, (50, 80), (350, 120), (20, 20, 20), -1)
        blurred = cv2.GaussianBlur(crisp, (9, 9), 3.0)
        before_var = float(cv2.Laplacian(cv2.cvtColor(blurred, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        sharpened = sharpen_blur(blurred)
        after_var = float(cv2.Laplacian(cv2.cvtColor(sharpened, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        self.assertGreater(after_var, before_var)

        out = PreprocessPipeline.from_preset("hard_scan").run(img, OPTIONS)
        self.assertEqual(out.image.shape, img.shape)

    def test_smart_router_escalation_rules(self) -> None:
        import cv2
        from pipeline.router import should_escalate_to_vlm

        # Clean crisp page with horizontal text boxes -> fast_ok
        clean = np.full((300, 400, 3), 255, dtype=np.uint8)
        for y in range(40, 260, 40):
            cv2.rectangle(clean, (40, y), (360, y + 10), (20, 20, 20), -1)
        esc, reason = should_escalate_to_vlm(clean, lines=[{"bbox": [40, 40, 360, 60], "confidence": 0.96}])
        self.assertEqual((esc, reason), (False, "fast_ok"))

        # Watermarked page -> watermark
        wm = clean.copy()
        wm[140:210, 60:340] = 190
        esc_wm, reason_wm = should_escalate_to_vlm(wm)
        self.assertEqual((esc_wm, reason_wm), (True, "watermark"))

        # Blurry fax -> blurry_fax
        blur = cv2.GaussianBlur(clean, (11, 11), 3.5)
        esc_bl, reason_bl = should_escalate_to_vlm(blur)
        self.assertEqual((esc_bl, reason_bl), (True, "blurry_fax"))

        # Majority vertical boxes -> vertical_layout
        vert_lines = [{"bbox": [100, 20, 120, 200], "confidence": 0.95}, {"bbox": [150, 20, 170, 200], "confidence": 0.95}]
        esc_v, reason_v = should_escalate_to_vlm(clean, lines=vert_lines)
        self.assertEqual((esc_v, reason_v), (True, "vertical_layout"))

        # High median but one very weak line (< 0.50) -> low_line_confidence
        weak_line = [
            {"bbox": [40, 40, 360, 60], "confidence": 0.367},
            {"bbox": [40, 90, 360, 110], "confidence": 0.976},
            {"bbox": [40, 140, 360, 160], "confidence": 0.999},
        ]
        esc_wl, reason_wl = should_escalate_to_vlm(clean, lines=weak_line)
        self.assertEqual((esc_wl, reason_wl), (True, "low_line_confidence"))

        # Clean accounting table with min line 0.542 >= 0.50 stays on fast_ok
        table_lines = [
            {"bbox": [40, 40, 360, 60], "confidence": 0.542},
            {"bbox": [40, 90, 360, 110], "confidence": 0.996},
            {"bbox": [40, 140, 360, 160], "confidence": 0.999},
        ]
        esc_tbl, reason_tbl = should_escalate_to_vlm(clean, lines=table_lines)
        self.assertEqual((esc_tbl, reason_tbl), (False, "fast_ok"))

    def test_prepare_with_base_skips_non_deskew_stages(self) -> None:
        page = np.full((300, 400, 3), 248, dtype=np.uint8)
        deskew_opts = replace(OPTIONS, deskew=True)
        first = prepare(page, deskew_opts)
        self.assertIsNotNone(first.base)
        second = prepare(page, deskew_opts, enlarge=2.0, angle=5.0, _base=first.base)
        self.assertEqual([name for name, _ in second.timings_ms], ["deskew"])
        self.assertAlmostEqual(second.angle, 5.0, places=4)
        self.assertGreater(second.image.shape[0], 600)


if __name__ == "__main__":
    unittest.main()
