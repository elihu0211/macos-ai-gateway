"""The comparison of the OCR setups (services/ocr/comparison): the parts that need no model and no service."""
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "ocr" / "comparison"))

import accuracy  # noqa: E402
import compare  # noqa: E402
import measure  # noqa: E402
import report  # noqa: E402

BENCH = """concurrency 8, requests 80: {'ok': 79, '429': 1}, total 120.5s
throughput 39.3 images/min, latency p50 11.20s, p95 14.75s
"""


def line(text, left=0, top=0):
    return {"text": text, "polygon": [[left, top], [left + 100, top], [left + 100, top + 20], [left, top + 20]]}


class Accuracy(unittest.TestCase):
    def test_variant_of_both_sets(self):
        self.assertEqual(accuracy.variant("pages/form0_scan.jpg"), "pages scan")
        self.assertEqual(accuracy.variant("pages80/form-0-photocopy.jpg"), "pages80 photocopy")

    def test_strings_count_the_best_place_in_the_text(self):
        truth = [{"file": "a_clean.png", "items": [{"text": "金額 1,200"}, {"text": "王小明"}]}]
        results = {"pages/a_clean.png": {"text": "金額1,200\n王大明", "lines": []}}
        self.assertEqual(accuracy.score_strings(truth, results),
                         {"pages clean": {"strings": 2, "found": 1, "errors": 1}})

    def test_rows_take_the_reading_that_overlaps(self):
        row = {"text": "合計 100", "fields": ["100"], "quad": [[0, 0], [100, 0], [100, 20], [0, 20]]}
        truth = [{"file": "a-0-scan.jpg", "rows": [row]}]
        results = {"pages80/a-0-scan.jpg": {"text": "", "lines": [line("合計100"), line("別行", top=200)]}}
        self.assertEqual(accuracy.score_rows(truth, results)["pages80 scan"],
                         {"chars": 5, "errors": 0, "exact": 1, "lines": 1, "fields": 1, "fields_ok": 1})

    def test_difference_counts_lines_of_one_side_only(self):
        base = {"pages/a_clean.png": {"text": "x\ny", "lines": [line("x"), line("y")]}}
        other = {"pages/a_clean.png": {"text": "x\nz", "lines": [line("x"), line("z")]}}
        self.assertEqual(accuracy.difference(base, other)["pages clean"],
                         {"pages": 1, "equal": 0, "lines": 2, "only_base": 1, "only_other": 1})

    def test_limit_takes_the_first_pages_of_each_set(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("pages/b.png", "pages/a.jpg", "pages/gt.json", "pages80/c.jpg", "pages80/d.jpg"):
                path = pathlib.Path(folder, name)
                path.parent.mkdir(exist_ok=True)
                path.touch()
            self.assertEqual(list(accuracy.page_files(pathlib.Path(folder), 1)), ["pages/a.jpg", "pages80/c.jpg"])


class Parsing(unittest.TestCase):
    def test_bench_output(self):
        row = compare.parse_bench(BENCH)
        self.assertEqual((row["per_minute"], row["p95"], row["outcomes"]), (39.3, 14.75, {"ok": 79, "429": 1}))

    def test_bench_output_with_no_success(self):
        row = compare.parse_bench("concurrency 1, requests 2: {'503': 2}, total 1.0s\n")
        self.assertIsNone(row["per_minute"])
        with self.assertRaises(compare.Failed):
            compare.parse_bench("Traceback")

    def test_log_keeps_the_worst_process(self):
        gpu, lines = compare.read_log("CoreML: rec on the GPU for 6 of 6 shapes (3 s)\n"
                                      "CoreML: rec on the GPU for 5 of 6 shapes (3 s)\n"
                                      f"Traceback in {pathlib.Path.home()}/x\nuninteresting\n")
        self.assertEqual(gpu, {"rec": [5, 6]})
        self.assertEqual(lines[-1], "Traceback in ~/x")

    def test_a_setup_that_ran_on_the_cpu_is_a_problem(self):
        setup = compare.SETUPS["port-gpu-det"]
        self.assertTrue(compare.gpu_problems(setup, {"rec": [6, 6]}, []))
        self.assertFalse(compare.gpu_problems(setup, {"rec": [6, 6], "det": [3, 3]}, []))
        self.assertTrue(compare.gpu_problems(setup, {"rec": [6, 6], "det": [3, 3]},
                                             ["inference: rec (2,) goes to the CPU: x"]))
        self.assertFalse(compare.gpu_problems(compare.SETUPS["cpu"], {}, []))
        self.assertTrue(compare.gpu_problems(compare.SETUPS["cpu"], {"rec": [6, 6]}, []))

    def test_settings_value(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "settings.env")
            path.write_text('# OCR_PORT=1\nOCR_PORT="8011"\n')
            self.assertEqual(compare.settings_value(path, "OCR_PORT"), "8011")
            self.assertIsNone(compare.settings_value(path, "PGPORT"))
            self.assertIsNone(compare.settings_value(path / "none", "OCR_PORT"))


class Steps(unittest.TestCase):
    def test_timing_rounds_alternate(self):
        steps = compare.plan(["cpu", "main-gpu"], list(compare.PHASES), 2, False)
        self.assertEqual([s for s in steps if s[0] == "timing"],
                         [("timing", "cpu", 1), ("timing", "main-gpu", 1), ("timing", "main-gpu", 2),
                          ("timing", "cpu", 2)])
        self.assertEqual([s for s in steps if s[0] == "prepare"], [("prepare", "main-gpu", 0)])
        self.assertFalse([s for s in steps if s[0] == "flash"])
        self.assertEqual([s for s in steps if s[0] == "soak"], [("soak", "main-gpu", 0)])

    def test_only_good_steps_are_kept(self):
        record = {"phase": "timing", "signature": {"a": 1}, "busy": [], "problems": []}
        self.assertTrue(compare.is_done(record, {"a": 1}))
        self.assertFalse(compare.is_done(record, {"a": 2}))
        self.assertFalse(compare.is_done({**record, "busy": ["load"]}, {"a": 1}))
        self.assertTrue(compare.is_done({**record, "phase": "memory", "busy": ["load"]}, {"a": 1}))
        for key in ("failed", "aborted", "skipped", "problems"):
            self.assertFalse(compare.is_done({**record, key: "x"}, {"a": 1}))


class Guard(unittest.TestCase):
    limits = measure.Limits(min_free=10, max_bytes=20_000_000_000)

    def test_it_stops_on_pressure_free_memory_or_own_size(self):
        self.assertIsNone(self.limits.reason(2, 40, 10_000_000_000))
        self.assertIn("critical", self.limits.reason(4, 40, 0) or "")
        self.assertIn("free", self.limits.reason(1, 9, 0) or "")
        self.assertIn("GB", self.limits.reason(1, 40, 21_000_000_000) or "")

    def test_it_kills_the_group_it_watches_and_nothing_else(self):
        bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)
        with tempfile.TemporaryDirectory() as folder:
            log = pathlib.Path(folder, "log")
            tight = measure.Limits(min_free=0, max_bytes=1)  # anything that runs is too much
            with compare.Service(["sh", "-c", "sleep 30 & sleep 30"], pathlib.Path(folder), {}, log) as service:
                sampler = measure.Sampler(service.process.pid, tight, pathlib.Path(folder, "fp"), service.kill, False)
                started = time.monotonic()
                sampler.start()
                service.process.wait(20)
                sampler.join(20)
            self.assertLess(time.monotonic() - started, 20)
            self.assertIn("GB", sampler.aborted or "")
            self.assertIsNone(bystander.poll())

    def test_a_guard_that_cannot_look_stops_the_service(self):
        killed = threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            sampler = measure.Sampler(0, self.limits, pathlib.Path(folder, "fp"), killed.set, False)
            with mock.patch.object(measure, "processes", side_effect=OSError("no ps")):
                sampler.start()
                sampler.join(20)
        self.assertTrue(killed.is_set())
        self.assertIn("no ps", sampler.aborted or "")

    def test_a_busy_mac_is_named(self):
        self.assertEqual(measure.busy_reasons(1.0, 20, 0, 4, 100), [])
        self.assertEqual(len(measure.busy_reasons(9.0, 150, 3, 4, 100)), 3)


class Processes(unittest.TestCase):
    ROWS = measure.parse_processes(" 1 0 0.0 /sbin/launchd\n 10 1 5.0 /usr/bin/caffeinate\n"
                                   " 11 10 1.0 python3.13\n 12 11 300.0 python3.13\n"
                                   " 20 1 250.0 /Applications/Some App.app/Contents/MacOS/Some App\n")

    def test_others_are_what_is_outside_the_test(self):
        total, top = measure.others_cpu(self.ROWS, 11)
        self.assertEqual(total, 255.0)
        self.assertEqual(top, ["Some App 250%"])

    def test_roles_follow_the_order_of_the_start(self):
        commands = {5: "uvicorn", 6: "resource_tracker", 7: "spawn_main", 8: "spawn_main", 9: "spawn_main"}
        self.assertEqual(measure.assign(5, commands, 1, True), {5: "front", 7: "inference", 8: "fast", 9: "dual"})
        self.assertEqual(measure.assign(5, commands, 2, False), {5: "front", 7: "fast", 8: "fast", 9: "dual"})

    def test_the_installed_service_is_counted(self):
        state = {"lanes": {"fast": {"done": 5, "rejected": 1, "pending": 2}, "dual": {"done": 1}}}
        self.assertEqual(measure.served(state), (7, 2))

    def test_its_new_requests_are_seen(self):
        states = [{"lanes": {"fast": {"done": 5}}}, {"lanes": {"fast": {"done": 8, "pending": 1}}}, None]
        with mock.patch.object(measure, "health", side_effect=states):
            neighbour = measure.Neighbour(1)
            self.assertEqual(neighbour.look(), (4, True))
            self.assertEqual(neighbour.look(), (0, False))


class Report(unittest.TestCase):
    def test_a_results_file_names_what_not_to_use(self):
        meta = {"written": "now", "host": {"chip": "c", "model": "m", "cores": 1, "performance_cores": 1,
                                           "ram_gb": 48, "macos": "27"},
                "main": "a" * 40, "port": "b" * 40, "fast": {"cpu": 4, "main-gpu": 2}, "dual": 2, "limit": None,
                "installed_service": "port 8001: watched", "options": "-"}
        bench = [{"concurrency": c, "per_minute": 10.0 * c, "p50": 1.0, "p95": 2.0} for c in (1, 8)]
        steps = [{"phase": "timing", "setup": "cpu", "round": 1, "bench": bench, "busy": [], "problems": []},
                 {"phase": "timing", "setup": "cpu", "round": 2, "bench": bench, "busy": ["load 9"], "problems": []},
                 {"phase": "memory", "setup": "cpu", "round": 0, "peak": 7_000_000_000,
                  "processes": {"fast": [2_000_000_000, 1_900_000_000]}, "problems": []}]
        text = report.render(meta, steps, ["cpu", "main-gpu"], {})
        self.assertIn("timing cpu round 2: the Mac was busy", text)
        self.assertIn("| cpu (1 valid rounds) | 10.00 |", text)
        self.assertIn("2.0 x2", text)
        self.assertIn("fast processes: cpu 4; dual 2", text)
        self.assertIn("7.0", text)

    def test_a_soak_shows_whether_the_memory_still_grows(self):
        curve = [{"minute": n, "pages": n, "total": 5e9 + n * 1e6, "inference": 4e9, "fast": 0, "dual": 0}
                 for n in range(21)]
        steps = [{"phase": "soak", "setup": "port-gpu-det", "round": 0, "curve": curve, "pages_read": 900}]
        text = "\n".join(report.soak_table(steps, ["cpu", "port-gpu-det"]))
        self.assertIn("| port-gpu-det total | 5.0 | 5.0 | 5.0 | 5.0 | 5.0 | +60 | 20 min, 900 pages |", text)
        self.assertIn("| port-gpu-det inference | 4.0 | 4.0 | 4.0 | 4.0 | 4.0 | +0 |", text)
        self.assertNotIn("fast", text)

    def test_the_flash_phase_has_a_section_of_its_own(self):
        # no Mac of the developers has the Flash weights, so this is the only run its report gets before the host
        meta = {"written": "now", "host": {"chip": "c", "model": "m", "cores": 1, "performance_cores": 1,
                                           "ram_gb": 48, "macos": "27"},
                "main": "a" * 40, "port": "b" * 40, "fast": {"cpu": 4, "main-gpu": 2}, "dual": 2, "limit": None,
                "installed_service": "port 8001: watched", "options": "-"}
        cells = {"strings": {"pages clean": {"strings": 2, "found": 2, "errors": 0}}, "rows": {}}
        steps = [{"phase": "flash", "setup": name, "round": 0, "peak": 9_000_000_000, "per_minute": 30.0,
                  "pages_read": 1, "accuracy": cells, "busy": [], "problems": []} for name in ("cpu", "main-gpu")]
        readings = {f"hybrid-{name}": {"pages/a_clean.png": {"text": "x", "lines": [line("x")]}}
                    for name in ("cpu", "main-gpu")}
        text = report.render(meta, steps, ["cpu", "main-gpu"], readings)
        self.assertIn("## With SikaDeer-Flash", text)
        self.assertIn("| main-gpu | 30.0 | yes |", text)
        self.assertIn("| main-gpu | 1/1 | 1 | 0 | 0 |", text)


if __name__ == "__main__":
    unittest.main()
