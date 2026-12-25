#!/usr/bin/env python3
"""Release regression benchmark and baseline checker for the OCR service.

Generates deterministic synthetic A4 pages and multi-page PDFs in-memory (no external fixtures needed),
measures throughput/latency against an OpenAI-compatible OCR endpoint, or runs an offline preprocessing
benchmark, and optionally compares results against a committed baseline JSON file.

Usage:
    OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 \\
        uv run --project services/ocr --group client python services/ocr/regression.py \\
        --mode quick --baseline services/ocr/baselines/m5-max-48gb.json --check
    uv run --project services/ocr python services/ocr/regression.py --mode preprocess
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
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

DEFAULT_BASELINE = Path(__file__).resolve().parent / "baselines" / "m5-max-48gb.json"

THROUGHPUT_KEYS = ("pp_ocr_pages_per_min", "hybrid_ocr_pages_per_min", "kv_c2_forms_per_min")
LATENCY_KEYS = ("hybrid_ocr_c1_p50_s", "kv_c1_s", "pdf_5p_s", "mixed_burst_34_jobs_s", "preprocess_a4_total_ms")
CER_KEYS = ("mdpbench_152p_pp_ocr_cer", "mdpbench_152p_hybrid_ocr_cer")


FONT_CANDIDATES = (
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a readable TrueType font for synthetic A4 pages so lines stay >= 24 px tall."""
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def make_synthetic_a4(width: int = 1240, height: int = 1754) -> Image.Image:
    """Create a deterministic synthetic A4 RGB page with crisp >= 24 px printed-style lines."""
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    scale = width / 1240.0
    title_font = _load_font(max(18, round(30 * scale)))
    body_font = _load_font(max(16, round(26 * scale)))
    margin_x = round(70 * scale)
    draw.rectangle((margin_x, round(70 * scale), width - margin_x, round(155 * scale)), fill=(30, 41, 59))
    draw.text(
        (round(100 * scale), round(96 * scale)),
        "MACOS AI GATEWAY REGRESSION TEST SHEET - A4",
        fill=(255, 255, 255),
        font=title_font,
    )
    for i in range(16):
        y = round((200 + i * 88) * scale)
        line = f"Line {i + 1:02d}: Invoice No. INV-2026-{1000 + i}  Amount: TWD {(i + 1) * 1250:,}  Status: VERIFIED"
        draw.text((round(90 * scale), y), line, fill=(20, 20, 20), font=body_font)
        if i % 4 == 3:
            draw.line(
                (round(90 * scale), y + round(48 * scale), width - round(90 * scale), y + round(48 * scale)),
                fill=(210, 214, 220),
                width=1,
            )
    return image


def make_synthetic_pdf(pages: int = 5, width: int = 1240, height: int = 1754) -> bytes:
    """Create a deterministic multi-page A4 PDF in memory using Pillow."""
    sheets: list[Image.Image] = []
    footer_font = _load_font(22)
    for index in range(pages):
        sheet = make_synthetic_a4(width=width, height=height)
        draw = ImageDraw.Draw(sheet)
        draw.text((width - 210, height - 60), f"Page {index + 1} / {pages}", fill=(60, 60, 60), font=footer_font)
        sheets.append(sheet)
    buf = io.BytesIO()
    sheets[0].save(buf, format="PDF", save_all=True, append_images=sheets[1:])
    return buf.getvalue()


def image_to_data_uri(image: Image.Image) -> str:
    """Encode a PIL image as a PNG data URI."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def pdf_to_data_uri(pdf_bytes: bytes) -> str:
    """Encode PDF bytes as a data URI."""
    return "data:application/pdf;base64," + base64.b64encode(pdf_bytes).decode("ascii")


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


def cer(reference: str, hypothesis: str) -> float:
    """Standard character error rate (Levenshtein edit distance / len(reference))."""
    if not reference:
        return 0.0 if not hypothesis else 1.0
    prev = list(range(len(hypothesis) + 1))
    for i, rc in enumerate(reference, 1):
        curr = [i] + [0] * len(hypothesis)
        for j, hc in enumerate(hypothesis, 1):
            cost = 0 if rc == hc else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return round(prev[-1] / len(reference), 4)


def run_preprocess_bench() -> dict[str, float]:
    """Run an offline benchmark of non-LLM OpenCV preprocessing stages."""
    import numpy as np

    ocr_src = str(Path(__file__).resolve().parent / "src")
    repo_lib = str(Path(__file__).resolve().parents[2] / "lib")
    for p in (ocr_src, repo_lib):
        if p not in sys.path:
            sys.path.insert(0, p)

    from config import Preprocess
    from pipeline.checkboxes import detect_checkboxes
    from pipeline.preprocess import prepare
    from pipeline.preprocess.stages.lighting import boost_contrast, normalize_illumination
    from pipeline.preprocess.stages.quality_gate import is_blank_page

    opts = Preprocess(
        max_side=4000,
        min_side=64,
        full_range=True,
        enlarge_below=12,
        enlarge_to=20,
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

    h, w = 800, 600
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    shadow_bg = 245.0 - 150.0 * (0.5 * (x / w) + 0.5 * (y / h))
    shadowed = np.repeat(shadow_bg[:, :, None], 3, axis=2)
    shadowed[200:220, 80:520] = 30.0
    shadow_img = np.clip(shadowed, 0, 255).astype(np.uint8)

    bordered = np.full((h, w, 3), 248, dtype=np.uint8)
    bordered[200:220, 80:520] = 20
    bordered[:24, :] = 10
    bordered[-24:, :] = 10
    bordered[:, :24] = 10
    bordered[:, -24:] = 10

    faint = np.full((h, w, 3), 220, dtype=np.uint8)
    faint[200:220, 80:520] = 140

    t0 = time.perf_counter()
    shadow_out = normalize_illumination(shadow_img)
    shadow_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    trimmed = prepare(bordered, opts)
    border_ms = (time.perf_counter() - t1) * 1000.0

    t2 = time.perf_counter()
    faint_out = boost_contrast(faint)
    clahe_ms = (time.perf_counter() - t2) * 1000.0

    import cv2

    blank = np.full((h, w, 3), 252, dtype=np.uint8)
    t3 = time.perf_counter()
    blank_hit = is_blank_page(blank)
    blank_ms = (time.perf_counter() - t3) * 1000.0

    form = np.full((400, 400, 3), 255, dtype=np.uint8)
    cv2.rectangle(form, (40, 40), (70, 70), (0, 0, 0), 2)
    cv2.rectangle(form, (40, 120), (70, 150), (0, 0, 0), 2)
    cv2.rectangle(form, (46, 126), (64, 144), (0, 0, 0), -1)
    t4 = time.perf_counter()
    checkbox_count = len(detect_checkboxes(form))
    checkbox_ms = (time.perf_counter() - t4) * 1000.0

    bg_std_before = float(shadow_img[:150, :, 0].std())
    bg_std_after = float(shadow_out[:150, :, 0].std())
    faint_before = float(np.percentile(faint[:, :, 0], 99) - np.percentile(faint[:, :, 0], 1))
    faint_after = float(np.percentile(faint_out[:, :, 0], 99) - np.percentile(faint_out[:, :, 0], 1))

    # Realistic 300-DPI A4 page for per-stage hotspot profiling
    a4_h, a4_w = 2480, 1754
    ay, ax = np.mgrid[0:a4_h, 0:a4_w].astype(np.float32)
    a4_bg = 246.0 - 120.0 * (0.5 * (ax / a4_w) + 0.5 * (ay / a4_h))
    a4_img = np.clip(np.repeat(a4_bg[:, :, None], 3, axis=2), 0, 255).astype(np.uint8)
    for row in range(240, a4_h - 240, 120):
        a4_img[row : row + 24, 180 : a4_w - 180] = 35
    a4_img[:24, :] = 10
    a4_img[-24:, :] = 10
    a4_img[:, :24] = 10
    a4_img[:, -24:] = 10
    a4_opts = Preprocess(
        max_side=4000,
        min_side=64,
        full_range=True,
        enlarge_below=12,
        enlarge_to=20,
        orientation=False,
        deskew=True,
        deskew_max_angle=10.0,
        denoise="none",
        binarize="none",
        illumination="force",
        perspective="none",
        border_trim="auto",
        contrast_boost="force",
    )
    a4_out = prepare(a4_img, a4_opts)

    result: dict[str, float] = {
        "preprocess_shadow_ms": round(shadow_ms, 2),
        "preprocess_border_trim_ms": round(border_ms, 2),
        "preprocess_clahe_ms": round(clahe_ms, 2),
        "preprocess_blank_ms": round(blank_ms, 2),
        "preprocess_blank_hit": 1.0 if blank_hit else 0.0,
        "preprocess_checkbox_ms": round(checkbox_ms, 2),
        "preprocess_checkbox_count": float(checkbox_count),
        "preprocess_shadow_std_ratio": round(bg_std_after / max(bg_std_before, 1e-6), 3),
        "preprocess_border_pixels_removed": float((h - trimmed.image.shape[0]) + (w - trimmed.image.shape[1])),
        "preprocess_clahe_contrast_gain": round(faint_after / max(faint_before, 1e-6), 3),
        "preprocess_a4_total_ms": round(sum(ms for _, ms in a4_out.timings_ms), 2),
    }
    for stage_name, ms in a4_out.timings_ms:
        result[f"preprocess_a4_stage_{stage_name}_ms"] = round(ms, 2)
    return result


def _post_pdf_ocr(base_url: str, api_key: str, model: str, pdf_uri: str) -> None:
    """POST a PDF data URI to /v1/ocr (Mistral-compatible route)."""
    url = base_url.rstrip("/") + "/ocr"
    payload = json.dumps({"model": model, "document": {"type": "document_url", "document_url": pdf_uri}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=600) as resp:
        resp.read()


def _post_chat_ocr(
    base_url: str,
    api_key: str,
    model: str,
    data_uri: str,
    extra_body: dict[str, Any] | None = None,
) -> None:
    """POST an image OCR request to /v1/chat/completions using stdlib urllib."""
    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_uri}}]}],
    }
    if extra_body:
        body.update(extra_body)
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=600) as resp:
        resp.read()


async def _run_batch(
    base_url: str,
    api_key: str,
    model: str,
    data_uri: str,
    concurrency: int,
    requests: int,
    extra_body: dict[str, Any] | None = None,
) -> tuple[float, float, int]:
    """Run one concurrent batch and return (pages_per_min, p50_s, errors)."""
    gate = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    outcomes: collections.Counter[str] = collections.Counter()

    async def one() -> None:
        async with gate:
            t0 = time.perf_counter()
            try:
                await asyncio.to_thread(_post_chat_ocr, base_url, api_key, model, data_uri, extra_body)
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


def _sample_footprint_gb() -> float | None:
    soak_path = Path(__file__).resolve().parents[2] / "scripts" / "soak.py"
    if not soak_path.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location("aigw_soak", soak_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["aigw_soak"] = mod
    spec.loader.exec_module(mod)
    fp, _ = mod.measure_footprint_gb()
    return fp


async def run_burst(base_url: str, api_key: str) -> tuple[dict[str, float], int]:
    """Run a 34-job mixed burst (16 pp-ocr + 12 hybrid-ocr + 4 kv + 2 5p PDF)."""
    data_uri = image_to_data_uri(make_synthetic_a4())
    pdf_uri = pdf_to_data_uri(make_synthetic_pdf(5))
    errors = 0

    async def chat_job(model: str, extra: dict[str, Any] | None = None) -> None:
        nonlocal errors
        try:
            await asyncio.to_thread(_post_chat_ocr, base_url, api_key, model, data_uri, extra)
        except Exception:
            errors += 1

    async def pdf_job() -> None:
        nonlocal errors
        try:
            await asyncio.to_thread(_post_pdf_ocr, base_url, api_key, "pp-ocr", pdf_uri)
        except Exception:
            errors += 1

    jobs = (
        [chat_job("pp-ocr") for _ in range(16)]
        + [chat_job("hybrid-ocr") for _ in range(12)]
        + [chat_job("hybrid-ocr", {"task": "kv"}) for _ in range(4)]
        + [pdf_job() for _ in range(2)]
    )
    t0 = time.perf_counter()
    await asyncio.gather(*jobs)
    wall = round(time.perf_counter() - t0, 2)
    metrics: dict[str, float] = {"mixed_burst_34_jobs_s": wall}
    fp = _sample_footprint_gb()
    if fp is not None:
        metrics["mixed_burst_peak_footprint_gb"] = fp
    return metrics, errors


async def run_suite(mode: str, base_url: str, api_key: str) -> tuple[dict[str, float], int]:
    """Execute benchmark suite and return (metrics, total_errors)."""
    if mode == "preprocess":
        return run_preprocess_bench(), 0
    if mode == "burst":
        return await run_burst(base_url, api_key)

    data_uri = image_to_data_uri(make_synthetic_a4())
    metrics: dict[str, float] = {}
    errors = 0

    if mode == "quick":
        plan: list[tuple[str, int, int, str | None, str | None, dict[str, Any] | None]] = [
            ("pp-ocr", 8, 16, "pp_ocr_pages_per_min", None, None),
            ("hybrid-ocr", 6, 12, "hybrid_ocr_pages_per_min", None, None),
        ]
    else:
        plan = [
            ("pp-ocr", 16, 32, "pp_ocr_pages_per_min", None, None),
            ("hybrid-ocr", 12, 24, "hybrid_ocr_pages_per_min", None, None),
            ("hybrid-ocr", 1, 3, None, "hybrid_ocr_c1_p50_s", None),
            ("hybrid-ocr", 1, 2, None, "kv_c1_s", {"task": "kv"}),
        ]

    for model, conc, reqs, ppm_key, lat_key, extra in plan:
        ppm, p50, err = await _run_batch(base_url, api_key, model, data_uri, conc, reqs, extra_body=extra)
        errors += err
        if ppm_key:
            metrics[ppm_key] = ppm
        if lat_key:
            metrics[lat_key] = p50

    if mode == "full":
        pdf_uri = pdf_to_data_uri(make_synthetic_pdf(5))
        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(_post_pdf_ocr, base_url, api_key, "pp-ocr", pdf_uri)
            metrics["pdf_5p_s"] = round(time.perf_counter() - t0, 3)
        except Exception:
            errors += 1

    return metrics, errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OCR regression benchmark and baseline checker")
    parser.add_argument("--mode", choices=("quick", "full", "burst", "preprocess"), default="quick")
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
