#!/usr/bin/env python3
"""Release regression benchmark and baseline checker for the OCR service.

Generates deterministic synthetic A4 pages in-memory (no external fixtures needed),
measures throughput/latency against an OpenAI-compatible OCR endpoint, and optionally
compares the results against a committed baseline JSON file.

Usage:
    OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 \\
        uv run --project services/ocr --group client python services/ocr/regression.py \\
        --mode quick --baseline services/ocr/baselines/m5-max-48gb.json --check
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import io
import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

DEFAULT_BASELINE = Path(__file__).resolve().parent / "baselines" / "m5-max-48gb.json"

THROUGHPUT_KEYS = ("pp_ocr_pages_per_min", "hybrid_ocr_pages_per_min", "kv_c2_forms_per_min")
LATENCY_KEYS = ("hybrid_ocr_c1_p50_s", "kv_c1_s", "pdf_5p_s", "mixed_burst_34_jobs_s")
CER_KEYS = ("mdpbench_152p_pp_ocr_cer", "mdpbench_152p_hybrid_ocr_cer")


def make_synthetic_a4(width: int = 1240, height: int = 1754) -> Image.Image:
    """Create a deterministic synthetic A4 RGB page with crisp printed-style lines."""
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((70, 70, width - 70, 145), fill=(30, 41, 59))
    draw.text((100, 95), "MACOS AI GATEWAY REGRESSION TEST SHEET - A4", fill=(255, 255, 255))
    for i in range(28):
        y = 190 + i * 50
        line = f"Line {i + 1:02d}: Invoice No. INV-2026-{1000 + i}  Amount: TWD {(i + 1) * 1250:,}  Status: VERIFIED"
        draw.text((90, y), line, fill=(20, 20, 20))
        if i % 4 == 0:
            draw.line((90, y + 28, width - 90, y + 28), fill=(210, 214, 220), width=1)
    return image


def image_to_data_uri(image: Image.Image) -> str:
    """Encode a PIL image as a PNG data URI."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def load_baseline(path: Path) -> dict[str, Any]:
    """Load a JSON baseline definition."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "metrics" not in data or "tolerances" not in data:
        raise ValueError(f"invalid baseline format: {path}")
    return data


def check_regression(measured: dict[str, float], baseline: dict[str, Any]) -> list[str]:
    """Compare measured metrics against baseline & tolerances. Empty list means PASS."""
    ref = baseline.get("metrics", {})
    tol = baseline.get("tolerances", {})
    min_ratio = float(tol.get("throughput_min_ratio", 0.85))
    max_lat_ratio = float(tol.get("latency_max_ratio", 1.25))
    max_fp = float(tol.get("footprint_max_gb", 36.0))
    max_cer_delta = float(tol.get("cer_max_delta", 0.015))
    failures: list[str] = []

    for key in THROUGHPUT_KEYS:
        if key in measured and key in ref:
            floor = float(ref[key]) * min_ratio
            if measured[key] < floor:
                failures.append(f"{key}: {measured[key]:.2f} < {floor:.2f} (baseline {ref[key]})")

    for key in LATENCY_KEYS:
        if key in measured and key in ref:
            ceiling = float(ref[key]) * max_lat_ratio
            if measured[key] > ceiling:
                failures.append(f"{key}: {measured[key]:.3f}s > {ceiling:.3f}s (baseline {ref[key]}s)")

    fp_key = "mixed_burst_peak_footprint_gb"
    if fp_key in measured and measured[fp_key] > max_fp:
        failures.append(f"{fp_key}: {measured[fp_key]:.2f} GB > {max_fp:.2f} GB")

    for key in CER_KEYS:
        if key in measured and key in ref:
            ceiling = float(ref[key]) + max_cer_delta
            if measured[key] > ceiling:
                failures.append(f"{key}: {measured[key]:.4f} > {ceiling:.4f} (baseline {ref[key]})")

    return failures


async def _run_batch(
    client: Any,
    model: str,
    data_uri: str,
    concurrency: int,
    requests: int,
) -> tuple[float, float, int]:
    """Run one concurrent batch and return (pages_per_min, p50_s, errors)."""
    gate = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    outcomes: collections.Counter[str] = collections.Counter()

    async def one() -> None:
        async with gate:
            t0 = time.perf_counter()
            try:
                await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_uri}}]}],
                )
                latencies.append(time.perf_counter() - t0)
                outcomes["ok"] += 1
            except Exception as error:
                outcomes[type(error).__name__] += 1

    started = time.perf_counter()
    await asyncio.gather(*(one() for _ in range(requests)))
    wall = max(time.perf_counter() - started, 1e-6)
    errors = sum(v for k, v in outcomes.items() if k != "ok")
    ppm = (len(latencies) / wall) * 60.0
    p50 = statistics.median(latencies) if latencies else 0.0
    return round(ppm, 1), round(p50, 3), errors


async def run_suite(mode: str, base_url: str, api_key: str) -> tuple[dict[str, float], int]:
    """Execute benchmark suite and return (metrics, total_errors)."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0, timeout=600)
    data_uri = image_to_data_uri(make_synthetic_a4())
    metrics: dict[str, float] = {}
    errors = 0

    if mode == "quick":
        plan = [
            ("pp-ocr", 8, 16, "pp_ocr_pages_per_min", None),
            ("hybrid-ocr", 6, 12, "hybrid_ocr_pages_per_min", None),
        ]
    else:
        plan = [
            ("pp-ocr", 16, 32, "pp_ocr_pages_per_min", None),
            ("hybrid-ocr", 12, 24, "hybrid_ocr_pages_per_min", None),
            ("hybrid-ocr", 1, 3, None, "hybrid_ocr_c1_p50_s"),
        ]

    for model, conc, reqs, ppm_key, lat_key in plan:
        ppm, p50, err = await _run_batch(client, model, data_uri, conc, reqs)
        errors += err
        if ppm_key:
            metrics[ppm_key] = ppm
        if lat_key:
            metrics[lat_key] = p50

    return metrics, errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OCR regression benchmark and baseline checker")
    parser.add_argument("--mode", choices=("quick", "full"), default="quick")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--check", action="store_true", help="Exit 1 if any metric regresses")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = os.environ.get("OCR_BASE_URL", "http://127.0.0.1:4000/v1")
    api_key = os.environ.get("OCR_API_KEY", "unused")
    metrics, errors = asyncio.run(run_suite(args.mode, base_url, api_key))
    failures: list[str] = []
    if errors > 0:
        failures.append(f"request errors: {errors}")
    if args.check:
        baseline = load_baseline(args.baseline)
        failures.extend(check_regression(metrics, baseline))

    report = {"mode": args.mode, "metrics": metrics, "errors": errors, "failures": failures}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for k, v in metrics.items():
            print(f"{k}: {v}")
        if failures:
            print("REGRESSION FAIL:")
            for msg in failures:
                print(f"  - {msg}")
        else:
            print("OK: all checked metrics within baseline tolerance")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
