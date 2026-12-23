"""The results file: Markdown tables to read, and every number behind them as JSON at the end.

A step is one start of the service: {"phase": prepare | memory | timing | flash | soak, "setup": name, ...}. The file holds
numbers only, no text that was read from a page.
"""
from __future__ import annotations

import json
from typing import Any

from accuracy import difference

Step = dict[str, Any]


def gb(value: float | None) -> str:
    return "-" if not value else f"{value / 1e9:.1f}"


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + " :-- |" + " --: |" * (len(head) - 1)]
    return lines + ["| " + " | ".join(row) + " |" for row in rows] + [""]


def biggest(step: Step, role: str) -> str:
    sizes = step.get("processes", {}).get(role)
    if not sizes:
        return "-"
    return gb(max(sizes)) + (f" x{len(sizes)}" if len(sizes) > 1 else "")


def label(step: Step) -> str:
    return f"{step['phase']} {step['setup']}" + (f" round {step['round']}" if step.get("round") else "")


def warnings(steps: list[Step]) -> list[str]:
    found = []
    for step in steps:
        for key, what in (("skipped", "skipped"), ("aborted", "stopped by the guard"), ("failed", "failed")):
            if step.get(key):
                found.append(f"{label(step)}: {what}: {step[key]}")
        if step["phase"] == "timing" and step.get("busy"):
            found.append(f"{label(step)}: the Mac was busy, do not use this timing: {'; '.join(step['busy'])}")
        found += [f"{label(step)}: {problem}" for problem in step.get("problems", [])]
    return found


def memory_table(steps: list[Step], phase: str, setups: list[str]) -> list[str]:
    by = {(step["phase"], step["setup"]): step for step in steps}
    rows = []
    for name in setups:
        step = by.get((phase, name))
        if not step or step.get("skipped"):
            continue
        first = by.get(("prepare", name), {}) if phase == "memory" else {}
        rows.append([
            name, gb(step.get("peak")), gb(step.get("peak_summed")), gb(first.get("peak")),
            f"{first.get('ready_after', '-')} / {step.get('ready_after', '-')}",
            biggest(step, "inference"), biggest(step, "fast"), biggest(step, "dual"),
            str(step.get("worst_pressure", "-")), f"{step.get('min_free', '-')}%",
        ])
    if not rows:
        return []
    return table(["setup", "peak GB", "summed GB", "first start GB", "ready s (first / later)", "inference GB",
                  "fast GB", "dual GB", "worst pressure", "least free"], rows)


def load_cells(step: Step, concurrency: int) -> list[str]:
    for row in step.get("bench", []):
        if row["concurrency"] == concurrency and row.get("per_minute") is not None:
            return [f"{row['per_minute']:.1f}", f"{row['p50']:.2f}", f"{row['p95']:.2f}"]
    return ["-", "-", "-"]


def speed_tables(steps: list[Step], setups: list[str]) -> list[str]:
    timed = [step for step in steps if step["phase"] == "timing" and not step.get("skipped")]
    if not timed:
        return []
    head = ["setup", "pages/min, 1 at a time", "p50 s", "p95 s", "pages/min, 8 at a time", "p50 s", "p95 s"]
    means = []
    for name in setups:
        valid = [s for s in timed if s["setup"] == name
                 and not (s.get("busy") or s.get("failed") or s.get("aborted") or s.get("problems"))]
        cells = [load_cells(s, c) for c in (1, 8) for s in valid]
        if not valid or any(cell[0] == "-" for cell in cells):
            means.append([f"{name} (0 valid rounds)"] + ["-"] * 6)
            continue
        row = [f"{name} ({len(valid)} valid rounds)"]
        for half in (cells[: len(valid)], cells[len(valid):]):
            row += [f"{sum(float(cell[i]) for cell in half) / len(half):.2f}" for i in range(3)]
        means.append(row)
    rounds = [[f"{s['setup']} #{s['round']}", *load_cells(s, 1), *load_cells(s, 8), f"{s.get('load_before', 0):.1f}",
               f"{s.get('others_cpu', 0):.0f}%", str(s.get("production_requests", 0)),
               "no" if s.get("busy") else "yes"]
              for s in sorted(timed, key=lambda s: (setups.index(s["setup"]), s["round"]))]
    return ["Mean of the rounds taken on an idle Mac:", "", *table(head, means), "Every round:", "",
            *table(head + ["load before", "others CPU", "installed service requests", "idle"], rounds)]


def accuracy_tables(steps: list[Step], phase: str, setups: list[str], readings: dict[str, dict[str, Any]]) -> list[str]:
    scored = {s["setup"]: s for s in steps if s["phase"] == phase and s.get("accuracy")}
    names = [name for name in setups if name in scored]
    if not names:
        return []
    lines: list[str] = []
    kinds = sorted({kind for name in names for kind in scored[name]["accuracy"]["strings"]})
    rows = []
    for name in names:
        cells = scored[name]["accuracy"]["strings"]
        rows.append([name, str(scored[name].get("pages_read", "-"))] + [
            f"{c['found']}/{c['strings']}, {c['errors']}" if (c := cells.get(kind)) else "-" for kind in kinds])
    lines += ["Set of 60: strings found exactly, wrong characters.", "",
              *table(["setup", "pages read", *kinds], rows)]
    kinds = sorted({kind for name in names for kind in scored[name]["accuracy"]["rows"]})
    rows = []
    for name in names:
        cells = scored[name]["accuracy"]["rows"]
        rows.append([name] + [
            f"{c['errors']}, {c['exact']}/{c['lines']}, {c['fields_ok']}/{c['fields']}" if (c := cells.get(kind))
            else "-" for kind in kinds])
    if kinds:
        lines += ["Set of 80: wrong characters, lines read exactly, number fields exact.", "",
                  *table(["setup", *kinds], rows)]
    prefix = "hybrid-" if phase == "flash" else ""
    base = readings.get(prefix + "cpu") if "cpu" in names else None
    rows = []
    for name in names:
        other = readings.get(prefix + name)
        if name == "cpu" or not base or not other:
            continue
        cells = difference(base, other).values()
        total = {key: sum(cell[key] for cell in cells) for key in ("pages", "equal", "lines", "only_base",
                                                                   "only_other")}
        rows.append([name, f"{total['equal']}/{total['pages']}", str(total["lines"]), str(total["only_base"]),
                     str(total["only_other"])])
    if rows:
        lines += ["Against cpu, on the pages both read:", "",
                  *table(["setup", "pages with the same text", "cpu lines", "lines only cpu has",
                          "lines only this has"], rows)]
    return lines


def soak_table(steps: list[Step], setups: list[str]) -> list[str]:
    """The memory at five moments, and how fast it grew in the second half, when every shape has long been used."""
    rows = []
    for step in sorted((s for s in steps if s["phase"] == "soak" and s.get("curve")),
                       key=lambda s: setups.index(s["setup"])):
        curve = step["curve"]
        at = [curve[round((len(curve) - 1) * part / 4)] for part in range(5)]
        later = curve[len(curve) // 2:]
        for role in ("total", "inference", "fast", "dual"):
            if any(point[role] for point in curve):
                rows.append([f"{step['setup']} {role}", *(gb(point[role]) for point in at), f"{slope(later, role):+.0f}",
                             f"{curve[-1]['minute']:.0f} min, {step.get('pages_read', 0)} pages"])
    return table(["GB", "start", "1/4", "1/2", "3/4", "end", "MB an hour, second half", "length"], rows) if rows else []


def slope(points: list[Step], role: str) -> float:
    """MB an hour, by least squares."""
    if len(points) < 2:
        return 0.0
    xs, ys = [p["minute"] / 60 for p in points], [p[role] / 1e6 for p in points]
    x, y = sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((a - x) ** 2 for a in xs)
    return sum((a - x) * (b - y) for a, b in zip(xs, ys)) / spread if spread else 0.0


def render(meta: dict[str, Any], steps: list[Step], setups: list[str],
           readings: dict[str, dict[str, Any]]) -> str:
    machine = meta["host"]
    lines = [f"# OCR comparison, {meta['written']}", "",
             f"- Mac: {machine['chip']}, {machine['model']}, {machine['cores']} cores "
             f"({machine['performance_cores']} performance), {machine['ram_gb']} GB, macOS {machine['macos']}",
             f"- Code: main {meta['main'][:12]}, ported branch {meta['port'][:12]}",
             "- fast processes: " + ", ".join(f"{name} {meta['fast'][name]}" for name in setups
                                              if any(step["setup"] == name for step in steps))
             + f"; dual {meta['dual']}",
             f"- Installed OCR service, {meta['installed_service']}",
             f"- Options: {meta['options']}", ""]
    if meta.get("limit"):
        lines += [f"**Only {meta['limit']} pages of each set: this checks the package, it is not a measurement.**", ""]
    if problems := warnings(steps):
        lines += ["## Read this first", "", *[f"- {problem}" for problem in problems], ""]
    if part := memory_table(steps, "memory", setups):
        lines += ["## Memory of the whole service", "",
                  "`footprint` over all its processes; the full model is not loaded. \"first start\" compiles the "
                  "CoreML shapes.", "", *part]
    if part := speed_tables(steps, setups):
        lines += ["## Speed (bench.py, pp-ocr)", "", *part]
    if part := accuracy_tables(steps, "memory", setups, readings):
        lines += ["## Accuracy (pp-ocr)", "", *part]
    flash = memory_table(steps, "flash", setups) + accuracy_tables(steps, "flash", setups, readings)
    if flash:
        speeds = [[s["setup"], f"{s['per_minute']:.1f}", "no" if s.get("busy") else "yes"] for s in steps
                  if s["phase"] == "flash" and s.get("per_minute")]
        lines += ["## With SikaDeer-Flash in the dual processes (hybrid-ocr)", "", *flash]
        if speeds:
            lines += table(["setup", "pages/min, 4 at a time", "idle"], speeds)
    if part := soak_table(steps, setups):
        lines += ["## Memory over time", "", "The test pages again and again, 8 at a time; summed footprints.", "", *part]
    lines += ["## Every number", "", "```json",
              json.dumps({"meta": meta, "steps": steps}, ensure_ascii=False, separators=(",", ":")), "```", ""]
    return "\n".join(lines)
