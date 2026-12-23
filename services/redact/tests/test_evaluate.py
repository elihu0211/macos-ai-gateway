"""The recall measurement: the data it invents passes the checks of the rules, and a value counts only when whole."""
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "clients" / "python" / "src"), str(ROOT / "services" / "redact" / "src"),
                str(ROOT / "services" / "redact")]

import evaluate  # noqa: E402
import redaction  # noqa: E402


class Invented(unittest.TestCase):
    def test_a_labelled_value_is_one_the_rules_find(self):
        rng = random.Random(0)
        for index in range(50):
            for kind, case, label, value in evaluate.fields(rng, index):
                if case != "label" or kind == "address":  # an address is found on the page, not by a pattern alone
                    continue
                line = f"{label}：{value}"
                found = {line[hit.start:hit.end] for hit in redaction.find(line, redaction.ENTITIES)}
                self.assertIn(value, found, line)


class Judged(unittest.TestCase):
    def test_a_value_half_covered_is_not_found(self):
        page = {"values": [{"kind": "phone", "box": [0, 0, 10, 10]}, {"kind": "name", "box": [20, 0, 30, 10]},
                           {"kind": "email", "box": [40, 0, 50, 10]}]}
        findings = [{"type": "phone", "box": [0, 0, 10, 10]}, {"type": "name", "box": [20, 0, 25, 10]},
                    {"type": "name", "box": [60, 0, 70, 10]}]
        judged = evaluate.judge(page, findings, None, (80, 10))
        self.assertEqual([value["covered"] for value in judged["values"]], [1.0, 0.5, 0.0])
        self.assertEqual([box["on_value"] for box in judged["boxes"]], [True, True, False])
        table = evaluate.report([{**judged, "layout": "", "look": ""}])
        self.assertIn("| name | 1 | 0 | 1 | 0 | 0.0 % | 50.0 % | 0.00 |", table)
        self.assertIn("| phone | 1 | 1 | 0 | 0 | 100.0 % | 100.0 % | 1.00 |", table)


if __name__ == "__main__":
    unittest.main()
