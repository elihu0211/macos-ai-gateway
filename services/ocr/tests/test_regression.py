"""Unit tests for services/ocr/regression.py and baselines/m5-max-48gb.json."""
import pathlib
import sys
import unittest

OCR_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OCR_DIR))

import regression  # noqa: E402


class BaselineTests(unittest.TestCase):
    def test_m5_max_baseline_loads(self):
        data = regression.load_baseline(regression.DEFAULT_BASELINE)
        self.assertRegex(data["version"], r"^v\d+\.\d+\.\d+$")
        self.assertIn("pp_ocr_pages_per_min", data["metrics"])
        self.assertIn("hybrid_ocr_pages_per_min", data["metrics"])
        self.assertIn("preprocess_a4_total_ms", data["metrics"])
        self.assertIn("throughput_min_ratio", data["tolerances"])

    def test_within_tolerance_passes(self):
        baseline = regression.load_baseline(regression.DEFAULT_BASELINE)
        measured = {
            "pp_ocr_pages_per_min": 240.0,
            "hybrid_ocr_pages_per_min": 190.0,
            "hybrid_ocr_c1_p50_s": 0.65,
            "mixed_burst_34_jobs_s": 31.0,
            "mixed_burst_peak_footprint_gb": 26.0,
            "mdpbench_152p_pp_ocr_cer": 0.375,
        }
        self.assertEqual(regression.check_regression(measured, baseline), [])

    def test_regressions_are_flagged(self):
        baseline = regression.load_baseline(regression.DEFAULT_BASELINE)
        measured = {
            "pp_ocr_pages_per_min": 150.0,
            "hybrid_ocr_c1_p50_s": 1.1,
            "mixed_burst_peak_footprint_gb": 40.0,
            "mdpbench_152p_hybrid_ocr_cer": 0.42,
        }
        failures = regression.check_regression(measured, baseline)
        self.assertEqual(len(failures), 4)
        self.assertTrue(any("pp_ocr_pages_per_min" in f for f in failures))
        self.assertTrue(any("hybrid_ocr_c1_p50_s" in f for f in failures))
        self.assertTrue(any("footprint" in f for f in failures))
        self.assertTrue(any("cer" in f for f in failures))

    def test_synthetic_a4_shape(self):
        img = regression.make_synthetic_a4()
        self.assertEqual(img.mode, "RGB")
        self.assertEqual(img.size, (1240, 1754))

    def test_synthetic_pdf_header(self):
        pdf = regression.make_synthetic_pdf(5)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertGreater(len(pdf), 5000)

    def test_offline_preprocess_bench(self):
        metrics = regression.run_preprocess_bench()
        self.assertLess(metrics["preprocess_shadow_std_ratio"], 0.5)
        self.assertEqual(metrics["preprocess_border_pixels_removed"], 96.0)
        self.assertGreater(metrics["preprocess_clahe_contrast_gain"], 1.0)
        self.assertEqual(metrics["preprocess_blank_hit"], 1.0)
        self.assertEqual(metrics["preprocess_checkbox_count"], 2.0)

    def test_cer_metric(self):
        self.assertEqual(regression.cer("台灣繁體中文", "台灣繁體中文"), 0.0)
        self.assertAlmostEqual(regression.cer("台灣繁體中文", "台灣簡體中文"), 1 / 6, places=4)


if __name__ == "__main__":
    unittest.main()
