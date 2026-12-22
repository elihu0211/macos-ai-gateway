"""Measure what the de-identification service finds, on pages with invented personal data.

    uv run --project services/redact python services/redact/evaluate.py generate --out var/redact-eval
    uv run --project services/redact python services/redact/evaluate.py score var/redact-eval/labels.jsonl --port 8002

`generate` draws Traditional Chinese pages, filled with made-up data, as `label: value` lines, as tables and as
sentences, and notes where every value is. `score` sends each page to the running service with `dry_run` and checks,
value by value, whether the boxes it would paint cover the whole value.

The numbers from generated pages show gaps in the rules and the reading; they are not the accuracy on real paperwork.
For that, write labels.jsonl for your own pages, one page a line, with the box of every value in pixels:

    {"image": "page.png", "values": [{"kind": "phone", "box": [120, 340, 410, 372]}]}
"""
from __future__ import annotations

import argparse
import base64
import glob
import io
import json
import random
import string
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SIZE = (1240, 1754)  # A4 at 150 dpi
FOUND = 0.99  # a value is found when boxes cover this share of its ink
TOUCHED = 0.01  # a box is on a value, or a kept field was erased, from this share

# fonts of macOS that have Traditional Chinese: (file name, face). The ones that are not installed are left out.
FONTS = [("PingFang.ttc", 2), ("Songti.ttc", 7), ("BiauKai.ttc", 1), ("STHeiti Light.ttc", 0)]
FONT_PLACES = ["/System/Library/Fonts/{}", "/System/Library/Fonts/Supplemental/{}", "/Library/Fonts/{}",
               "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/{}"]

LAYOUTS = ("line", "table", "sentence")
LOOKS = ("clean", "scan", "lowres")


# ---------------------------------------------------------------------------------------------- invented data

ID_LETTERS = "ABCDEFGHJKLMNPQRSTUVXYWZIO"  # in the order of their values, from 10
SURNAMES = "陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周"
GIVEN = "怡君雅婷志明俊傑淑芬美玲家豪建宏佳蓉欣妤宗翰冠宇詩涵柏翰承恩淑惠文彥"
PLACES = [("臺北市", "信義區", "松仁路"), ("新北市", "板橋區", "文化路"), ("桃園市", "中壢區", "中正路"),
          ("臺中市", "西屯區", "臺灣大道"), ("臺南市", "東區", "裕農路"), ("高雄市", "前鎮區", "中山二路"),
          ("新竹市", "北區", "北大路"), ("彰化縣", "員林市", "大同路"), ("屏東縣", "潮州鎮", "延平路")]
VILLAGES = [("花蓮縣", "秀林鄉", "富世村", "富世"), ("南投縣", "信義鄉", "明德村", "明德"),
            ("屏東縣", "滿州鄉", "港口村", "港口")]


def national_id(rng: random.Random, second: str) -> str:
    """A letter and nine digits with a valid check; `second` is the choices of the first digit."""
    letter = rng.choice(ID_LETTERS)
    value = 10 + ID_LETTERS.index(letter)
    body = rng.choice(second) + "".join(rng.choice(string.digits) for _ in range(7))
    total = value // 10 + value % 10 * 9 + sum(int(d) * w for d, w in zip(body, range(8, 0, -1)))
    return letter + body + str(-total % 10)


def luhn_number(rng: random.Random) -> str:
    body = rng.choice("45") + "".join(rng.choice(string.digits) for _ in range(14))
    total = 0
    for index, digit in enumerate(reversed(body)):
        doubled = int(digit) * (2 if index % 2 == 0 else 1)
        total += doubled - 9 if doubled > 9 else doubled
    return body + str(-total % 10)


def digits(rng: random.Random, count: int) -> str:
    return "".join(rng.choice(string.digits) for _ in range(count))


def phone(rng: random.Random) -> str:
    return rng.choice([
        f"09{digits(rng, 2)}-{digits(rng, 3)}-{digits(rng, 3)}",
        f"09{digits(rng, 8)}",
        f"+886 9{digits(rng, 2)} {digits(rng, 3)} {digits(rng, 3)}",
        f"(02) 2{digits(rng, 3)}-{digits(rng, 4)}",
        f"02-2{digits(rng, 3)}-{digits(rng, 4)}",
        f"04-2{digits(rng, 3)}-{digits(rng, 4)}",
        f"0800-{digits(rng, 3)}-{digits(rng, 3)}",
    ])


def person(rng: random.Random) -> str:
    return rng.choice(SURNAMES) + "".join(rng.sample(GIVEN, rng.choice([1, 2, 2, 2])))


def address(rng: random.Random, road: bool) -> str:
    if not road:
        county, town, village, name = rng.choice(VILLAGES)
        return f"{county}{town}{village}{name}{rng.randint(1, 300)}號"
    city, district, street = rng.choice(PLACES)
    section = rng.choice(["", "一段", "二段"]) if not street.endswith("大道") else rng.choice(["二段", "三段"])
    lane = rng.choice(["", f"{rng.randint(1, 200)}巷"])
    floor = rng.choice(["", f"{rng.randint(2, 15)}樓"])
    return f"{city}{district}{street}{section}{lane}{rng.randint(1, 300)}號{floor}"


def fields(rng: random.Random, index: int) -> list[tuple[str, str, str, str]]:
    """The personal data of one page: (kind, case, label, value). `case` says what stands beside the value: a label
    the rules know, another label, or for an address whether it has a road."""
    old_arc = index % 2 == 0
    arc = rng.choice(string.ascii_uppercase) + rng.choice("ABCD") + digits(rng, 8) if old_arc \
        else national_id(rng, "89")
    account = digits(rng, rng.choice([12, 13, 14]))
    card = luhn_number(rng)
    return [
        ("name", "label", rng.choice(["姓名", "聯絡人", "收件人", "申請人"]), person(rng)),
        ("name", "other-label", rng.choice(["負責人", "承辦人", "代表人", "駕駛人", "簽收人"]), person(rng)),
        ("tw_id", "label", "身分證字號", national_id(rng, "12")),
        ("phone", "label", rng.choice(["電話", "手機", "聯絡電話"]), phone(rng)),
        ("email", "label", rng.choice(["電子郵件", "E-mail"]),
         "".join(rng.choice(string.ascii_lowercase) for _ in range(7)) + f"{rng.randint(1, 99)}@example.com.tw"),
        ("card", "label", "信用卡號", "-".join(card[i:i + 4] for i in range(0, 16, 4))),
        ("arc", "label", "居留證號", arc),
        ("passport", "label", "護照號碼", digits(rng, 9)),
        ("health_card", "label", "健保卡號", f"{digits(rng, 4)} {digits(rng, 4)} {digits(rng, 4)}"),
        ("account", "label", rng.choice(["銀行帳號", "匯款帳號"]), account),
        ("address", "label", rng.choice(["地址", "通訊地址", "戶籍地址"]), address(rng, True)),
        ("address", "no-road", "地址", address(rng, False)),
    ]


def kept(rng: random.Random) -> list[tuple[str, str]]:
    """What is not personal data and should stay: (label, value)."""
    return [("公司名稱", "大安環保股份有限公司"), ("統一編號", digits(rng, 8)),
            ("金額", f"NT$ {rng.randint(1, 9)},{digits(rng, 3)},{digits(rng, 3)}"),
            ("清運日期", f"2026年{rng.randint(1, 12)}月{rng.randint(1, 28)}日"),
            ("訂單編號", "PO" + digits(rng, 12)), ("重量", f"{rng.randint(100, 9000):,} 公斤")]


SENTENCES = {  # kind, case -> the text before and after the value: no label a rule knows
    ("name", "label"): ("本案由", "先生負責辦理。"), ("name", "other-label"): ("現場由", "小姐簽收。"),
    ("tw_id", "label"): ("經查 ", " 資料無誤。"), ("phone", "label"): ("有問題請撥 ", " 洽詢。"),
    ("email", "label"): ("文件請寄到 ", " 信箱。"), ("card", "label"): ("款項由 ", " 扣繳。"),
    ("arc", "label"): ("移工 ", " 已到職。"), ("passport", "label"): ("持 ", " 辦理入境。"),
    ("health_card", "label"): ("就醫時出示 ", " 即可。"), ("account", "label"): ("款項請匯入 ", " 帳戶。"),
    ("address", "label"): ("清運地點位於", "，請準時到場。"), ("address", "no-road"): ("住戶住在", "，需另行通知。"),
}


# ---------------------------------------------------------------------------------------------- drawing

def fonts(size: int) -> list[ImageFont.FreeTypeFont]:
    found: list[ImageFont.FreeTypeFont] = []
    for name, face in FONTS:
        for place in FONT_PLACES:
            paths = sorted(glob.glob(place.format(name)))
            if paths:
                found.append(ImageFont.truetype(paths[0], size, index=face))
                break
    if not found:
        sys.exit("no Traditional Chinese font of macOS was found")
    return found


class Page:
    """A page being drawn, with a second picture that says which pixels belong to which value."""

    def __init__(self, font: ImageFont.FreeTypeFont, paper: int):
        self.image = Image.new("L", SIZE, paper)
        self.mask = Image.new("L", SIZE, 0)
        self.draw = ImageDraw.Draw(self.image)
        self.font = font

    def text(self, x: float, y: float, text: str, mark: int = 0) -> float:
        """Draw, mark the ink with `mark` when it is not 0, and return where the text ends."""
        self.draw.text((x, y), text, font=self.font, fill=25)
        if mark:
            ink = Image.new("L", SIZE, 0)
            ImageDraw.Draw(ink).text((x, y), text, font=self.font, fill=255)
            self.mask.paste(mark, mask=Image.fromarray((np.asarray(ink) > 96).astype(np.uint8) * 255))
        return x + self.draw.textlength(text, font=self.font)


def lay_out(page: Page, layout: str, rows: list[tuple[str, str, int]], rng: random.Random) -> None:
    """rows: (label or text before, value or nothing, mark of the value), and for sentences the text after."""
    y = 150
    page.text(100, 70, "事業廢棄物清運登記表（測試資料，內容全部虛構）")
    if layout == "table":
        for label, value, mark in rows:
            page.draw.rectangle((90, y, 1150, y + 70), outline=40, width=2)
            page.draw.line((360, y, 360, y + 70), fill=40, width=2)
            page.text(108, y + 18, label)
            page.text(380, y + 18, value, mark)
            y += 70
        return
    for label, value, mark in rows:
        x = page.text(100 + rng.randint(0, 40), y, f"{label}：")
        page.text(x, y, value, mark)
        y += 72


def draw_page(layout: str, look: str, font: ImageFont.FreeTypeFont, rng: random.Random,
              index: int) -> tuple[Image.Image, Image.Image, list[dict[str, Any]], list[dict[str, Any]]]:
    paper = 255 if look == "clean" else rng.randint(236, 248)
    page = Page(font, paper)
    values: list[dict[str, Any]] = []
    keep: list[dict[str, Any]] = []
    data = fields(rng, index)
    others = kept(rng)
    rng.shuffle(data)

    if layout == "sentence":
        page.text(100, 70, "清運作業說明（測試資料，內容全部虛構）")
        for number, (kind, case, _, value) in enumerate(data, start=1):
            before, after = SENTENCES[kind, case]
            x, y = 100 + rng.randint(0, 40), 150 + (number - 1) * 84
            x = page.text(x, y, before)
            # the start of the value on the same baseline
            x = page.text(x, y, value, number)
            page.text(x, y, after)
            values.append({"id": number, "kind": kind, "case": "no-label" if case != "no-road" else case,
                           "text": value})
        for offset, (label, value) in enumerate(others):
            y = 150 + len(data) * 84 + offset * 62
            x = page.text(100, y, f"{label} ")
            page.text(x, y, value, 100 + offset)
            keep.append({"id": 100 + offset, "what": label, "text": value})
    else:
        rows: list[tuple[str, str, int]] = []
        for number, (kind, case, label, value) in enumerate(data, start=1):
            rows.append((label, value, number))
            values.append({"id": number, "kind": kind, "case": case, "text": value})
        for offset, (label, value) in enumerate(others):
            rows.insert(rng.randrange(len(rows) + 1), (label, value, 100 + offset))
            keep.append({"id": 100 + offset, "what": label, "text": value})
        lay_out(page, layout, rows, rng)
    return (*degrade(page, look, paper, rng), values, keep)


def degrade(page: Page, look: str, paper: int, rng: random.Random) -> tuple[Image.Image, Image.Image]:
    image, mask = page.image, page.mask
    if look == "clean":
        return image, mask
    angle = rng.uniform(-1.2, 1.2)
    image = image.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=paper)
    mask = mask.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0)
    noise = np.random.default_rng(rng.randrange(1 << 30)).normal(0, 6 if look == "scan" else 3, (SIZE[1], SIZE[0]))
    image = Image.fromarray(np.clip(np.asarray(image) + noise, 0, 255).astype(np.uint8))
    image = image.filter(ImageFilter.GaussianBlur(0.6))
    if look == "lowres":
        small = image.resize((SIZE[0] * 11 // 20, SIZE[1] * 11 // 20), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        small.save(out, "JPEG", quality=55)
        image = Image.open(out).convert("L").resize(SIZE, Image.Resampling.BILINEAR)
    return image, mask


def box_of(mask: np.ndarray, mark: int) -> list[int]:
    ys, xs = np.nonzero(mask == mark)
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def generate(out: Path, repeats: int, seed: int) -> int:
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    faces = fonts(30)
    lines: list[str] = []
    index = 0
    for repeat in range(repeats):
        for layout in LAYOUTS:
            for look in LOOKS:
                font = faces[(index + repeat) % len(faces)]
                image, mask, values, keep = draw_page(layout, look, font, rng, index)
                index += 1
                name = f"page-{index:03d}"
                image.convert("RGB").save(out / f"{name}.png")
                mask.save(out / f"{name}.mask.png")
                pixels = np.asarray(mask)
                for item in values + keep:
                    item["box"] = box_of(pixels, item["id"])
                lines.append(json.dumps({"image": f"{name}.png", "mask": f"{name}.mask.png", "layout": layout,
                                         "look": look, "font": font.getname()[0], "values": values, "keep": keep},
                                        ensure_ascii=False))
    (out / "labels.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{index} pages in {out}")
    return index


# ---------------------------------------------------------------------------------------------- scoring

def ink_of(item: dict[str, Any], mask: np.ndarray | None, size: tuple[int, int]) -> np.ndarray:
    """The pixels of a value: its own in the mask, or without a mask the whole labelled box."""
    if mask is not None and "id" in item:
        return mask == item["id"]
    ink = np.zeros((size[1], size[0]), bool)
    x0, y0, x1, y1 = item["box"]
    ink[y0:y1, x0:x1] = True
    return ink


def judge(page: dict[str, Any], findings: list[dict[str, Any]], mask: np.ndarray | None,
          size: tuple[int, int]) -> dict[str, list[dict[str, Any]]]:
    """For one page: what share of every value and kept field the boxes cover, and which boxes are on a value."""
    painted = np.zeros((size[1], size[0]), bool)
    for finding in findings:
        x0, y0, x1, y1 = finding["box"]
        painted[y0:y1, x0:x1] = True
    inks = [ink_of(item, mask, size) for item in page["values"]]
    values = [{**item, "covered": float(painted[ink].mean()) if ink.any() else 0.0}
              for item, ink in zip(page["values"], inks)]
    keep = [{**item, "covered": float(painted[ink].mean()) if ink.any() else 0.0}
            for item, ink in ((item, ink_of(item, mask, size)) for item in page.get("keep", []))]
    boxes: list[dict[str, Any]] = []
    for finding in findings:
        x0, y0, x1, y1 = finding["box"]
        on_value = any(ink.any() and ink[y0:y1, x0:x1].sum() >= TOUCHED * ink.sum() for ink in inks)
        boxes.append({"type": finding["type"], "on_value": on_value})
    return {"values": values, "keep": keep, "boxes": boxes}


def share(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f} %" if whole else "—"


def f2(precision: float, recall: float) -> float:
    return 5 * precision * recall / (4 * precision + recall) if precision + recall else 0.0


def report(results: list[dict[str, Any]]) -> str:
    """Markdown tables: per kind, per case, per layout and look, and what should have stayed."""
    values = [{**value, "layout": r["layout"], "look": r["look"]} for r in results for value in r["values"]]
    boxes = [box for r in results for box in r["boxes"]]
    out = [f"{len(results)} pages, {len(values)} values, {len(boxes)} boxes", "",
           "| kind | values | found | partly | missed | recall | precision | F2 |",
           "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]

    def counts(group: list[dict[str, Any]]) -> tuple[int, int, int]:
        found = sum(v["covered"] >= FOUND for v in group)
        missed = sum(v["covered"] < TOUCHED for v in group)
        return found, len(group) - found - missed, missed

    for kind in sorted({v["kind"] for v in values}):
        group = [v for v in values if v["kind"] == kind]
        found, partly, missed = counts(group)
        mine = [b for b in boxes if b["type"] == kind]
        right = sum(b["on_value"] for b in mine)
        precision = right / len(mine) if mine else 0.0
        out.append(f"| {kind} | {len(group)} | {found} | {partly} | {missed} | {share(found, len(group))} | "
                   f"{share(right, len(mine))} | {f2(precision, found / len(group)):.2f} |")
    found, partly, missed = counts(values)
    right = sum(b["on_value"] for b in boxes)
    out.append(f"| all | {len(values)} | {found} | {partly} | {missed} | {share(found, len(values))} | "
               f"{share(right, len(boxes))} | {f2(right / len(boxes) if boxes else 0.0, found / len(values)):.2f} |")

    for title, keys in (("kind and case", ("kind", "case")), ("layout", ("layout",)), ("look", ("look",))):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for value in values:
            groups[" ".join(str(value.get(key, "")) for key in keys)].append(value)
        out += ["", f"| {title} | values | found | partly | missed | recall |",
                "| :--- | ---: | ---: | ---: | ---: | ---: |"]
        for name in sorted(groups):
            found, partly, missed = counts(groups[name])
            out.append(f"| {name} | {len(groups[name])} | {found} | {partly} | {missed} | "
                       f"{share(found, len(groups[name]))} |")

    fields_kept = [field for r in results for field in r["keep"]]
    erased = Counter(field["what"] for field in fields_kept if field["covered"] >= TOUCHED)
    out += ["", f"Fields that should stay: {len(fields_kept)}, erased wholly or partly: {sum(erased.values())}"
            + (f" ({', '.join(f'{what} {count}' for what, count in erased.most_common())})" if erased else "")]
    return "\n".join(out)


def ask(port: int, raw: bytes, ocr_model: str) -> list[dict[str, Any]]:
    page = "data:image/png;base64," + base64.b64encode(raw).decode()
    body = {"model": "redact", "ocr_model": ocr_model, "dry_run": True,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}]}
    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    for _ in range(20):
        try:
            with urllib.request.urlopen(request, timeout=900) as reply:
                return json.loads(json.load(reply)["choices"][0]["message"]["content"])["findings"]
        except urllib.error.HTTPError as error:
            if error.code != 429:
                sys.exit(f"the service answered {error.code}: {error.read().decode(errors='replace')}")
            time.sleep(int(error.headers.get("Retry-After", "1")))
    sys.exit("the service stayed busy")


def score(labels: Path, port: int, ocr_model: str, show_misses: bool) -> None:
    results: list[dict[str, Any]] = []
    for line in labels.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        page = json.loads(line)
        raw = (labels.parent / page["image"]).read_bytes()
        size = Image.open(io.BytesIO(raw)).size
        mask = np.asarray(Image.open(labels.parent / page["mask"])) if page.get("mask") else None
        judged = judge(page, ask(port, raw, ocr_model), mask, size)
        results.append({**judged, "layout": page.get("layout", ""), "look": page.get("look", "")})
        if show_misses:
            for value in judged["values"]:
                if value["covered"] < FOUND:
                    print(f"{page['image']} {value['kind']} {value.get('case', '')} "
                          f"covered {value['covered']:.0%} {value.get('text', '')}", file=sys.stderr)
    if not results:
        sys.exit("no pages in the labels file")
    print(report(results))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("generate", help="draw pages with invented data and their labels")
    make.add_argument("--out", type=Path, required=True)
    make.add_argument("--repeats", type=int, default=4, help="pages of each layout and look (default: 4)")
    make.add_argument("--seed", type=int, default=1)
    check = commands.add_parser("score", help="send labelled pages to the service and count what it finds")
    check.add_argument("labels", type=Path)
    check.add_argument("--port", type=int, default=8002, help="of the de-identification service")
    check.add_argument("--ocr-model", default="pp-ocr", choices=["pp-ocr", "hybrid-ocr", "apple-vision"])
    check.add_argument("--misses", action="store_true", help="list on stderr every value that was not wholly covered")
    args = parser.parse_args()
    if args.command == "generate":
        generate(args.out, args.repeats, args.seed)
    else:
        score(args.labels, args.port, args.ocr_model, args.misses)


if __name__ == "__main__":
    main()
