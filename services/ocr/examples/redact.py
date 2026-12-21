#!/usr/bin/env python3
"""Black out personal data in an image: read it through the gateway, find the data in the text, paint over it.

    export OCR_API_KEY=sk-...
    uv run --project services/ocr python services/ocr/examples/redact.py scan.png scan.redacted.png

A prototype. Nothing leaves your machine except the image sent to your own gateway, and the report names only
the kinds and counts of what was found, never the values.

What it finds: Taiwan national ID numbers (checked by their check digit), phone numbers, e-mail addresses,
card numbers (Luhn), and the values written after a label such as 統編, 帳號 or 姓名. What it does not find:
a name or an address with no label, a seal or a signature, or anything the reading missed. A page that
matters still needs a person's eyes on the result.

The prototype paints over character boxes (`pp-ocr`, `hybrid-ocr`). `apple-vision` has no character boxes, so
it paints the whole line. Only images: a PDF would be split into page images first.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients" / "python" / "src"))

from aigw_client import GatewayError, InvalidResponse, OcrClient, Reading  # noqa: E402
from aigw_client.ocr import parse  # noqa: E402

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Hit:
    kind: str
    start: int  # character index into the line's text, end exclusive
    end: int


# --- what counts as personal data -------------------------------------------------------------------------

# The value the official check gives each letter: A 10 ... H 17, J 18 ... N 22, P 23 ... V 29, X 30, Y 31, W 32, Z 33, I 34, O 35.
ID_LETTERS = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))


def valid_tw_id(value: str) -> bool:
    """A123456789: a letter, 1 or 2, eight digits. The letter's tens count once and its units nine times, the
    digits 8 7 6 5 4 3 2 1 and the check digit once; the sum is a multiple of ten."""
    value = value.upper()
    if len(value) != 10 or value[0] not in ID_LETTERS or value[1] not in "12" or not value[1:].isdigit():
        return False
    tens, units = divmod(ID_LETTERS[value[0]], 10)
    total = tens + units * 9 + sum(int(d) * w for d, w in zip(value[1:], (8, 7, 6, 5, 4, 3, 2, 1, 1)))
    return total % 10 == 0


def luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


# kind -> pattern; a pattern with a group redacts the group only, so the label stays readable.
PATTERNS: tuple[tuple[str, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    ("tw_id", re.compile(r"(?<![A-Za-z0-9])([A-Za-z][12]\d{8})(?!\d)"), valid_tw_id),
    ("phone", re.compile(r"(?<![\d+])((?:\+886[-\s]?9\d{2}|09\d{2})[-\s]?\d{3}[-\s]?\d{3})(?!\d)"), None),
    ("phone", re.compile(r"(?<![\d+])(0[2-8][-\s]?\d{3,4}[-\s]?\d{4})(?!\d)"), None),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), None),
    ("card", re.compile(r"(?<!\d)(\d(?:[ -]?\d){12,18})(?!\d)"), lambda v: luhn(re.sub(r"\D", "", v))),
    ("account", re.compile(r"(?:統一編號|統編|銀行帳號|匯款帳號|帳號)[\s:：#]*(\d[\d\s-]{5,22}\d)"), None),
    ("name", re.compile(r"(?:姓名|收件人|收貨人|聯絡人|申請人)[\s:：]*([\u4e00-\u9fff]{2,4})"), None),
)


def normalise(text: str) -> tuple[str, list[int]]:
    """NFKC one character at a time, so a full-width ＡＢＣ matches and every normalised character still knows
    which character of the original it came from."""
    out, origin = [], []
    for i, char in enumerate(text):
        for n in unicodedata.normalize("NFKC", char):
            out.append(n)
            origin.append(i)
    return "".join(out), origin


def find(text: str) -> list[Hit]:
    """Every stretch of `text` that looks like personal data, as character ranges of `text`."""
    norm, origin = normalise(text)
    hits: dict[tuple[int, int], Hit] = {}  # two patterns on the same stretch are one hit
    for kind, pattern, check in PATTERNS:
        for match in pattern.finditer(norm):
            start, end = match.span(1) if pattern.groups else match.span()
            if check is None or check(norm[start:end]):
                span = (origin[start], origin[end - 1] + 1)
                hits.setdefault(span, Hit(kind, *span))
    return sorted(hits.values(), key=lambda h: h.start)


# --- where it is on the page ------------------------------------------------------------------------------

def grow(box: Box, pad: int, width: int, height: int) -> Box:
    x0, y0, x1, y1 = box
    return max(0, x0 - pad), max(0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad)


def boxes_of(reading: Reading, pad: int = 4, mask_review: bool = False) -> tuple[list[Box], Counter]:
    """The boxes to paint, and how many of each kind were found. A line with no character boxes is painted whole,
    because a hit somewhere in it cannot be placed closer; a line still marked for review is painted whole when
    `mask_review` is set, because its text may be wrong exactly where the data is."""
    found: Counter = Counter()
    out: list[Box] = []
    for line in reading.lines:
        hits = find(line.text)
        for hit in hits:
            found[hit.kind] += 1
        if (mask_review and line.status == "review") or (hits and line.chars is None):
            out.append(grow(line.bbox, pad, reading.width, reading.height))
            continue
        for hit in hits:
            points = [p for c in line.chars[hit.start:hit.end] for p in c.polygon]  # type: ignore[index]
            xs, ys = [p[0] for p in points], [p[1] for p in points]
            out.append(grow((min(xs), min(ys), max(xs), max(ys)), pad, reading.width, reading.height))
    return out, found


# --- the image --------------------------------------------------------------------------------------------

def upright(image: Image.Image) -> Image.Image:
    """The gateway applies EXIF orientation before it reads, so its boxes are in this orientation."""
    return ImageOps.exif_transpose(image)


def paint(image: Image.Image, boxes: list[Box]) -> Image.Image:
    """A new image with the boxes in solid black. Built from pixels alone: no EXIF, no text chunks, no alpha
    channel that could hide what is underneath."""
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image.convert("RGB"))
    draw = ImageDraw.Draw(clean)
    for box in boxes:
        draw.rectangle(box, fill="black")
    return clean


def redact(image: Image.Image, reading: Reading, pad: int = 4, mask_review: bool = False) -> tuple[Image.Image, Counter]:
    """(image, reading of the same image) -> (the image with the data painted over, what was found).

    Refuses when the reading is of a picture of another size: boxes that do not belong to this picture would
    paint the wrong place and leave the data showing."""
    image = upright(image)
    if image.size != (reading.width, reading.height):
        raise InvalidResponse(f"the reading is of a {reading.width}x{reading.height} image, this one is "
                              f"{image.width}x{image.height}")
    boxes, found = boxes_of(reading, pad, mask_review)
    return paint(image, boxes), found


# --- command line -----------------------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("image", type=Path)
    ap.add_argument("output", type=Path, help="written as given; use .png")
    ap.add_argument("--url", default=os.environ.get("OCR_URL", "http://127.0.0.1:4000"), help="the gateway")
    ap.add_argument("--model", default="pp-ocr", help="pp-ocr and hybrid-ocr paint the characters, apple-vision the line")
    ap.add_argument("--reading", type=Path, help="a saved reading (the JSON in message.content) instead of a call")
    ap.add_argument("--pad", type=int, default=4, help="pixels added around every box")
    ap.add_argument("--mask-review", action="store_true", help="paint every line hybrid-ocr left marked for review")
    args = ap.parse_args()

    raw = args.image.read_bytes()
    try:
        with Image.open(args.image) as source:
            source.load()
            media_type = Image.MIME.get(source.format or "", "image/png")
            if args.reading:
                content = args.reading.read_text(encoding="utf-8")
                reading = parse({"choices": [{"message": {"content": content}}]}, char_boxes=args.model != "apple-vision")
            else:
                key = os.environ.get("OCR_API_KEY")
                if not key:
                    print("set OCR_API_KEY", file=sys.stderr)
                    return 2
                reading = OcrClient(args.url, key, model=args.model).read(
                    raw, media_type, char_boxes=args.model != "apple-vision")
            result, found = redact(source, reading, args.pad, args.mask_review)
    except GatewayError as error:
        print(f"not redacted: {error}", file=sys.stderr)
        return 1

    if reading.truncated:
        print("note: the reading ran too long, so lines may be missing; check the result", file=sys.stderr)
    if reading.review and not args.mask_review:
        print(f"note: {reading.review} line(s) still marked for review; --mask-review paints them", file=sys.stderr)
    result.save(args.output)
    print(json.dumps({"output": str(args.output), "found": dict(found), "engine": reading.engine}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
