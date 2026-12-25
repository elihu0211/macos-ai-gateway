#!/usr/bin/env python3
"""Taiwan Traditional Chinese enterprise hard golden benchmark suite.

Synthesizes 6 challenging accounting / official-document scenarios in memory (zero external files):
  1. clean_tw_invoice        - Uniform invoice + itemized table
  2. shadow_tw_voucher       - Strong diagonal shadow gradient
  3. faint_carbon_receipt    - Low-contrast carbon-copy receipt
  4. red_stamp_over_amount   - Red official stamp overlapping total amount
  5. black_border_skewed_doc - Thick scanner border + 5-degree skew
  6. checkbox_form           - Multi-option checkbox application form

Measures CER, critical accounting Field EMR (exact match rate), and Simplified Chinese leakage rate.

Usage:
    uv run --project services/ocr python services/ocr/comparison/golden.py --offline
    uv run --project services/ocr python services/ocr/comparison/golden.py --models hybrid-ocr,paddleocr-vl,uzhi-ocr
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import re
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)

# Unambiguous Simplified-only characters that must never appear in Taiwan Traditional Chinese output.
SIMPLIFIED_ONLY = frozenset("万发证务单号总计税备账记体国为里这着么观华营业额签核明细项")
MLX_MODELS = frozenset({"paddleocr-vl", "uzhi-ocr"})
_NORMALIZE_RE = re.compile(r"[\s|｜\t\r\n]+")


@dataclass(frozen=True)
class GoldenCase:
    name: str
    description: str
    image: Image.Image
    reference_text: str
    expected_fields: dict[str, str]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _draw_base_tw_doc(paper: int = 255, ink: int = 20) -> tuple[Image.Image, str, dict[str, str]]:
    img = Image.new("RGB", (1240, 900), (paper, paper, paper))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(42)
    f_body = _load_font(30)
    fg = (ink, ink, ink)

    lines = [
        ("臺北市政府採購驗收證明書", f_title, (80, 50)),
        ("統一編號：12345678    發票號碼：AB-88291045", f_body, (80, 125)),
        ("日期：中華民國115年12月25日", f_body, (80, 180)),
        ("總計：新臺幣參萬陸仟伍佰元整（NT$36,500）", f_body, (80, 235)),
    ]
    for text, font, pos in lines:
        draw.text(pos, text, fill=fg, font=font)

    x0, y0, x1, y1 = 80, 320, 1140, 620
    draw.rectangle((x0, y0, x1, y1), outline=fg, width=3)
    for y in (420, 520):
        draw.line((x0, y, x1, y), fill=fg, width=2)
    for x in (480, 800):
        draw.line((x, y0, x, y1), fill=fg, width=2)

    rows = [
        ("品項名稱", "數量", "金額（新臺幣）"),
        ("伺服器維護合約", "1 式", "24,000"),
        ("備註：內附保固書與發票正本", "1 份", "12,500"),
    ]
    for ri, row in enumerate(rows):
        for ci, cell in enumerate(row):
            draw.text(([100, 505, 825][ci], y0 + ri * 100 + 30), cell, fill=fg, font=f_body)

    draw.text((80, 680), "承辦人：林建宏    主管簽核：陳雅婷", fill=fg, font=f_body)

    ref = "\n".join(
        [
            "臺北市政府採購驗收證明書",
            "統一編號：12345678 發票號碼：AB-88291045",
            "日期：中華民國115年12月25日",
            "總計：新臺幣參萬陸仟伍佰元整（NT$36,500）",
            "品項名稱 數量 金額（新臺幣）",
            "伺服器維護合約 1 式 24,000",
            "備註：內附保固書與發票正本 1 份 12,500",
            "承辦人：林建宏 主管簽核：陳雅婷",
        ]
    )
    fields = {
        "tax_id": "12345678",
        "invoice_no": "AB-88291045",
        "roc_date": "115年12月25日",
        "total": "36,500",
    }
    return img, ref, fields


def build_golden_suite() -> list[GoldenCase]:
    """Build all 6 deterministic Taiwan enterprise OCR test scenarios."""
    cases: list[GoldenCase] = []

    # 1. Clean Taiwan uniform invoice + table
    base_img, ref, fields = _draw_base_tw_doc()
    cases.append(GoldenCase("clean_tw_invoice", "標準台灣繁中發票與明細表", base_img, ref, fields))

    # 2. Strong diagonal shadow gradient
    arr = np.asarray(base_img, dtype=np.float32)
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    shade = 1.0 - 0.55 * (0.5 * (xx / w) + 0.5 * (yy / h))
    shadow_img = Image.fromarray(np.clip(arr * shade[:, :, None], 0, 255).astype(np.uint8))
    cases.append(GoldenCase("shadow_tw_voucher", "強斜射陰影台灣會計傳票", shadow_img, ref, fields))

    # 3. Faint low-contrast carbon receipt
    faint_img, faint_ref, faint_fields = _draw_base_tw_doc(paper=222, ink=142)
    cases.append(GoldenCase("faint_carbon_receipt", "淡墨複寫聯收據", faint_img, faint_ref, faint_fields))

    # 4. Red official stamp overlapping total amount
    stamped = base_img.copy()
    sdraw = ImageDraw.Draw(stamped, "RGBA")
    sdraw.ellipse((610, 195, 790, 315), outline=(210, 30, 30, 190), width=6)
    sdraw.ellipse((624, 209, 776, 301), outline=(210, 30, 30, 160), width=2)
    cases.append(GoldenCase("red_stamp_over_amount", "紅章壓在總計金額上", stamped, ref, fields))

    # 5. Thick black scanner border + 5-degree skew
    bordered = Image.new("RGB", (base_img.width + 60, base_img.height + 60), (15, 15, 15))
    bordered.paste(base_img, (30, 30))
    skewed = bordered.rotate(5, resample=Image.Resampling.BICUBIC, fillcolor=(15, 15, 15))
    cases.append(GoldenCase("black_border_skewed_doc", "掃描機厚黑邊＋5度歪斜", skewed, ref, fields))

    # 6. Checkbox form
    cb_img = Image.new("RGB", (1000, 420), (255, 255, 255))
    cdraw = ImageDraw.Draw(cb_img)
    f_body = _load_font(30)
    cdraw.text((60, 40), "付款方式申請表（統一編號：87654321）", fill=(20, 20, 20), font=f_body)
    cdraw.rectangle((60, 130, 95, 165), outline=(0, 0, 0), width=3)
    cdraw.line((66, 136, 89, 159), fill=(0, 0, 0), width=3)
    cdraw.line((89, 136, 66, 159), fill=(0, 0, 0), width=3)
    cdraw.text((120, 128), "銀行轉帳（核准金額：NT$18,000）", fill=(20, 20, 20), font=f_body)
    cdraw.rectangle((60, 220, 95, 255), outline=(0, 0, 0), width=3)
    cdraw.text((120, 218), "支票郵寄", fill=(20, 20, 20), font=f_body)
    cases.append(
        GoldenCase(
            "checkbox_form",
            "勾選框與付款申請表",
            cb_img,
            "付款方式申請表（統一編號：87654321）\n銀行轉帳（核准金額：NT$18,000）\n支票郵寄",
            {"tax_id": "87654321", "amount": "18,000"},
        )
    )
    return cases


def cer(reference: str, hypothesis: str) -> float:
    """Normalized Character Error Rate (ignoring whitespace and table pipes)."""
    ref = _NORMALIZE_RE.sub("", reference)
    hyp = _NORMALIZE_RE.sub("", hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        curr = [i] + [0] * len(hyp)
        for j, hc in enumerate(hyp, 1):
            cost = 0 if rc == hc else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return round(prev[-1] / len(ref), 4)


def field_emr(expected_fields: dict[str, str], text: str) -> tuple[float, dict[str, bool]]:
    """Exact Match Rate for critical accounting tokens (whitespace-insensitive)."""
    compact = _NORMALIZE_RE.sub("", text)
    hits = {k: (_NORMALIZE_RE.sub("", v) in compact) for k, v in expected_fields.items()}
    rate = sum(hits.values()) / max(1, len(hits))
    return round(rate, 4), hits


def simplified_leakage(text: str) -> tuple[float, list[str]]:
    """Detect unambiguous Simplified-only characters leaked into Traditional Chinese output."""
    leaked = sorted({ch for ch in text if ch in SIMPLIFIED_ONLY})
    chars = _NORMALIZE_RE.sub("", text)
    rate = (sum(ch in SIMPLIFIED_ONLY for ch in chars) / len(chars)) if chars else 0.0
    return round(rate, 4), leaked


def _call_chat(base_url: str, model: str, image: Image.Image, api_key: str) -> tuple[str, float]:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_uri}}]}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.perf_counter()
    with opener.open(req, timeout=300) as resp:
        data = json.load(resp)
    return str(data["choices"][0]["message"]["content"]), round(time.perf_counter() - t0, 3)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Taiwan Traditional Chinese enterprise golden OCR benchmark")
    parser.add_argument("--models", default="hybrid-ocr,pp-ocr,paddleocr-vl,uzhi-ocr")
    parser.add_argument("--ocr-url", default="http://127.0.0.1:8001/v1")
    parser.add_argument("--mlx-url", default="http://127.0.0.1:8004/v1")
    parser.add_argument("--gateway-url", default="")
    parser.add_argument("--api-key", default="unused")
    parser.add_argument("--offline", action="store_true", help="Only build and validate golden cases offline")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cases = build_golden_suite()
    if args.offline:
        summary = [{"name": c.name, "size": list(c.image.size), "fields": len(c.expected_fields)} for c in cases]
        print(json.dumps({"offline": True, "cases": summary}, ensure_ascii=False, indent=2))
        return 0

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    results: dict[str, Any] = {}
    for model in models:
        base_url = args.gateway_url or (args.mlx_url if model in MLX_MODELS else args.ocr_url)
        rows = []
        for case in cases:
            try:
                text, seconds = _call_chat(base_url, model, case.image, args.api_key)
                c_rate = cer(case.reference_text, text)
                emr, hits = field_emr(case.expected_fields, text)
                leak_rate, leaked = simplified_leakage(text)
                rows.append(
                    {
                        "case": case.name,
                        "cer": c_rate,
                        "emr": emr,
                        "field_hits": hits,
                        "simplified_leakage": leak_rate,
                        "leaked_chars": leaked,
                        "seconds": seconds,
                    }
                )
            except Exception as error:
                rows.append({"case": case.name, "error": str(error)})
        ok_rows = [r for r in rows if "error" not in r]
        results[model] = {
            "avg_cer": round(sum(r["cer"] for r in ok_rows) / len(ok_rows), 4) if ok_rows else None,
            "avg_emr": round(sum(r["emr"] for r in ok_rows) / len(ok_rows), 4) if ok_rows else None,
            "avg_simplified_leakage": (
                round(sum(r["simplified_leakage"] for r in ok_rows) / len(ok_rows), 4) if ok_rows else None
            ),
            "avg_seconds": round(sum(r["seconds"] for r in ok_rows) / len(ok_rows), 3) if ok_rows else None,
            "cases": rows,
        }

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for model, data in results.items():
            print(
                f"{model}: avg_cer={data['avg_cer']} avg_emr={data['avg_emr']} "
                f"leak={data['avg_simplified_leakage']} avg_s={data['avg_seconds']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
