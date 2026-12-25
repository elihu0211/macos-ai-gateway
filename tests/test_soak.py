"""Unit tests for scripts/soak.py (no live services required)."""
import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("soak", ROOT / "scripts" / "soak.py")
assert _SPEC is not None and _SPEC.loader is not None
soak = importlib.util.module_from_spec(_SPEC)
sys.modules["soak"] = soak
_SPEC.loader.exec_module(soak)


class ParseSwapTests(unittest.TestCase):
    def test_megabytes(self):
        self.assertEqual(soak.parse_swap_used_mb("total = 1024.00M  used = 4.75M  free = 1019.25M"), 4.75)

    def test_gigabytes_and_zero(self):
        self.assertEqual(soak.parse_swap_used_mb("total = 2048.00M  used = 1.50G  free = 512.00M"), 1536.0)
        self.assertEqual(soak.parse_swap_used_mb("total = 0.00M  used = 0.00M  free = 0.00M"), 0.0)

    def test_unparseable_returns_none(self):
        self.assertIsNone(soak.parse_swap_used_mb(""))


class AlertTests(unittest.TestCase):
    def _sample(self, **overrides):
        base = {
            "timestamp": "2026-12-24T14:00:00+00:00",
            "ocr_ok": True,
            "redact_ok": True,
            "gateway_ok": True,
            "lanes": {"fast": soak.LaneSnapshot(pending=0, done=10, rejected=0)},
            "footprint_gb": 22.0,
            "swap_used_mb": 4.75,
            "vm_pressure": 1,
            "free_percent": 60,
            "process_count": 10,
        }
        base.update(overrides)
        return soak.Sample(**base)

    def test_healthy_sample_has_no_alerts(self):
        self.assertEqual(soak.evaluate_alerts(self._sample(mlx_ocr_ok=True), soak.Thresholds()), [])

    def test_mlx_ocr_unhealthy_alerts(self):
        alerts = soak.evaluate_alerts(self._sample(mlx_ocr_ok=False), soak.Thresholds())
        self.assertIn("mlx-ocr service unhealthy", alerts)

    def test_thresholds_trigger_alerts(self):
        prev = self._sample(lanes={"fast": soak.LaneSnapshot(pending=0, done=10, rejected=1)})
        curr = self._sample(
            ocr_ok=False,
            footprint_gb=40.5,
            swap_used_mb=600.0,
            vm_pressure=4,
            lanes={"fast": soak.LaneSnapshot(pending=2, done=15, rejected=3)},
        )
        alerts = soak.evaluate_alerts(curr, soak.Thresholds(fail_on_rejected=True), previous=prev)
        self.assertEqual(len(alerts), 5)
        self.assertTrue(any("ocr service unhealthy" in a for a in alerts))
        self.assertTrue(any("footprint" in a for a in alerts))
        self.assertTrue(any("swap" in a for a in alerts))
        self.assertTrue(any("vm pressure" in a for a in alerts))
        self.assertTrue(any("rejected increased" in a for a in alerts))


class SummaryTests(unittest.TestCase):
    def test_summarize_deltas(self):
        s1 = soak.Sample(
            timestamp="t1", ocr_ok=True, redact_ok=True, gateway_ok=True,
            lanes={"fast": soak.LaneSnapshot(done=100, rejected=0)},
            footprint_gb=21.0, swap_used_mb=4.0,
        )
        s2 = soak.Sample(
            timestamp="t2", ocr_ok=True, redact_ok=True, gateway_ok=True,
            lanes={"fast": soak.LaneSnapshot(done=142, rejected=1)},
            footprint_gb=22.5, swap_used_mb=12.0, alerts=["x"],
        )
        out = soak.summarize([s1, s2])
        self.assertEqual(out["samples"], 2)
        self.assertEqual(out["footprint_min_gb"], 21.0)
        self.assertEqual(out["footprint_max_gb"], 22.5)
        self.assertEqual(out["footprint_delta_gb"], 1.5)
        self.assertEqual(out["swap_max_mb"], 12.0)
        self.assertEqual(out["done_delta"], 42)
        self.assertEqual(out["rejected_delta"], 1)
        self.assertEqual(out["alerts_total"], 1)


if __name__ == "__main__":
    unittest.main()
