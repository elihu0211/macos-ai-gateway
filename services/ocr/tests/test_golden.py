"""Unit tests for services/ocr/comparison/golden.py."""
import importlib.util
import pathlib
import sys
import unittest

_SPEC = importlib.util.spec_from_file_location(
    "golden",
    pathlib.Path(__file__).resolve().parents[1] / "comparison" / "golden.py",
)
assert _SPEC is not None and _SPEC.loader is not None
golden = importlib.util.module_from_spec(_SPEC)
sys.modules["golden"] = golden
_SPEC.loader.exec_module(golden)


class GoldenSuiteTests(unittest.TestCase):
    def test_suite_builds_eleven_cases(self) -> None:
        cases = golden.build_golden_suite()
        self.assertEqual(len(cases), 11)
        self.assertEqual(len({c.name for c in cases}), 11)
        for case in cases:
            self.assertEqual(case.image.mode, "RGB")
            self.assertTrue(case.reference_text.strip())
            self.assertTrue(case.expected_fields)

    def test_field_emr_and_single_digit_drop(self) -> None:
        fields = {"tax_id": "12345678", "total": "36,500"}
        rate_ok, hits_ok = golden.field_emr(fields, "統一編號：12345678 總計 NT$36,500")
        self.assertEqual(rate_ok, 1.0)
        self.assertTrue(all(hits_ok.values()))
        rate_bad, hits_bad = golden.field_emr(fields, "統一編號：12345678 總計 NT$36,501")
        self.assertEqual(rate_bad, 0.5)
        self.assertFalse(hits_bad["total"])

    def test_simplified_leakage(self) -> None:
        rate_tw, leaked_tw = golden.simplified_leakage("臺北市政府統一編號發票總計備註")
        self.assertEqual(rate_tw, 0.0)
        self.assertEqual(leaked_tw, [])
        rate_sc, leaked_sc = golden.simplified_leakage("台湾发票总计一万元")
        self.assertGreater(rate_sc, 0.0)
        self.assertIn("万", leaked_sc)
        self.assertIn("发", leaked_sc)

    def test_offline_cli(self) -> None:
        self.assertEqual(golden.main(["--offline"]), 0)

    def test_check_flags_parse(self) -> None:
        args = golden.parse_args(["--models", "auto-ocr", "--check", "--min-emr", "0.95", "--max-leak", "0.0"])
        self.assertTrue(args.check)
        self.assertEqual(args.min_emr, 0.95)
        self.assertEqual(args.max_leak, 0.0)


if __name__ == "__main__":
    unittest.main()
