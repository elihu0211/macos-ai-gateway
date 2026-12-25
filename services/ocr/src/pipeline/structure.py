"""Page structure without a language model: layout regions (PP-DocLayoutV3) and table cells (SLANet_plus),
filled with the lines that the recognisers read.

Every character comes from a recognised line, so nothing is written that is not on the paper.
"""
from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from pipeline import checks, form_fields, sheets, stamp_check, stamps
from pipeline.detector import MEAN, STD, cpu_session, infer, read_yaml
from pipeline.preprocess.stages.geometry import quarter_turn
from pipeline.regions import Regions
from pipeline.versions import version_of

TITLES = {"doc_title": "#", "paragraph_title": "##"}
PICTURES = {"image", "chart", "seal", "header_image", "footer_image"}


@dataclass(frozen=True)
class Region:
    type: str
    score: float
    bbox: tuple[float, float, float, float]
    order: float


@dataclass(frozen=True)
class Cell:
    bbox: tuple[float, float, float, float]
    colspan: int
    rowspan: int
    row: int


def overlap(line: list[float], box: tuple[float, float, float, float]) -> float:
    """Share of the line's area that lies inside the box."""
    width = min(line[2], box[2]) - max(line[0], box[0])
    height = min(line[3], box[3]) - max(line[1], box[1])
    area = (line[2] - line[0]) * (line[3] - line[1])
    return max(0.0, width) * max(0.0, height) / area if area else 0.0


class Layout:
    def __init__(self, folder: Path, threads: int):
        shipped = read_yaml(folder / "inference.yml")
        self.labels, self.threshold = shipped["label_list"], shipped["draw_threshold"]
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)

    def __call__(self, image: np.ndarray) -> list[Region]:
        """RGB page -> regions in reading order."""
        height, width = image.shape[:2]
        resized = cv2.resize(image, (800, 800), interpolation=cv2.INTER_CUBIC)
        feed = {"im_shape": np.array([[800, 800]], np.float32),
                "image": (resized.astype(np.float32) / 255).transpose(2, 0, 1)[None],
                "scale_factor": np.array([[800 / height, 800 / width]], np.float32)}
        found = infer(self.session, feed)[0]
        regions = [Region(self.labels[int(row[0])], float(row[1]),
                          (float(row[2]), float(row[3]), float(row[4]), float(row[5])), float(row[6]))
                   for row in found if int(row[0]) >= 0 and row[1] >= self.threshold]
        # two boxes on the same place: keep the surer one
        kept: list[Region] = []
        for region in sorted(regions, key=lambda r: -r.score):
            if not any(overlap(list(region.bbox), other.bbox) > 0.8 for other in kept):
                kept.append(region)
        return sorted(kept, key=lambda r: (r.order, r.bbox[1], r.bbox[0]))


def table_tokens(characters: list[str]) -> list[str]:
    """The class list of PaddleOCR's table models, from the dictionary shipped with them."""
    merged = [c for c in characters if c != "<td>"] + ([] if "<td></td>" in characters else ["<td></td>"])
    return ["sos", *merged, "eos"]


def decode_table(tokens: list[str], boxes: np.ndarray) -> list[Cell]:
    """Structure tokens and one four-point box per step -> cells with their spans."""
    cells: list[Cell] = []
    row, spans, opened = -1, {"colspan": 1, "rowspan": 1}, None
    for token, box in zip(tokens, boxes):
        if token == "<tr>":
            row += 1
        elif token in ("<td", "<td></td>"):
            xs, ys = box[0::2], box[1::2]
            opened = (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))
            spans = {"colspan": 1, "rowspan": 1}
        elif token.strip().startswith(("colspan", "rowspan")):
            name, _, value = token.strip().partition("=")
            spans[name] = int(value.strip('"'))
        if opened and token in ("<td></td>", "</td>"):
            cells.append(Cell(opened, spans["colspan"], spans["rowspan"], max(row, 0)))
            opened = None
    return cells


class Table:
    def __init__(self, folder: Path, threads: int):
        shipped = read_yaml(folder / "inference.yml")
        self.tokens = table_tokens(shipped["PostProcess"]["character_dict"])
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)

    def __call__(self, image: np.ndarray) -> list[Cell]:
        """RGB image of one table -> its cells, in the image's coordinates."""
        longest = max(image.shape[:2])
        scale = 488 / longest
        resized = cv2.resize(image[:, :, ::-1], None, fx=scale, fy=scale)  # the model expects BGR
        pixels = (resized.astype(np.float32) / 255 - MEAN) / STD
        canvas = np.zeros((488, 488, 3), np.float32)
        canvas[:pixels.shape[0], :pixels.shape[1]] = pixels[:488, :488]
        boxes, scores = infer(self.session, {self.session.get_inputs()[0].name: canvas.transpose(2, 0, 1)[None]})[:2]
        tokens, at = [], []
        for step, index in enumerate(scores[0].argmax(1)):
            token = self.tokens[index]
            if token == "eos":
                break
            tokens.append(token)
            at.append(boxes[0][step] * longest)  # boxes are fractions of the padded square
        return decode_table(tokens, np.array(at).reshape(len(at), 8))


def cluster(values: list[float], gap: float) -> list[float]:
    """Sorted positions; values closer than gap are the same ruling line."""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= gap:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


def _without_frames(lines: np.ndarray, stamps: Sequence[Sequence[float]], reach: tuple[int, int]) -> np.ndarray:
    """A mask of straight lines without those that lie within a stamp: the frame of a square one would pass for a cell.
    The lines of the table under a stamp go on beyond it; in a photo they slant and break into pieces, which `reach`
    (rows, columns) joins again."""
    if not stamps:
        return lines
    _, labels, found, _ = cv2.connectedComponentsWithStats(cv2.dilate(lines, np.ones(reach, np.uint8)))
    x, y, width, height = found[:, :4].T
    kept = np.ones(len(found), bool)
    down, right = (size // 2 + 2 for size in reach)
    for x0, y0, x1, y1 in stamps:
        kept &= ~((x >= x0 - right) & (y >= y0 - down) & (x + width <= x1 + right) & (y + height <= y1 + down))
    kept[0] = True  # the background is 0 in the mask anyway
    return np.where(kept[labels.astype(np.intp)], lines, 0).astype(np.uint8)


def ruled_cells(image: np.ndarray, text_height: float, stamps: Sequence[Sequence[float]] = ()) -> list[Cell]:
    """Cells of a table drawn with ruling lines, exact where a model guesses; [] when the lines do not close
    into a grid, as in a table without borders. `stamps` are the boxes of the stamps on the image."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    # a stroke of this length is a ruling line: longer than any stroke inside a character
    length = max(8, int(text_height * 1.1))
    across = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (length * 2, 1)))
    down = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, length)))
    across, down = _without_frames(across, stamps, (3, length)), _without_frames(down, stamps, (length, 3))
    lines = cv2.dilate(cv2.bitwise_or(across, down), np.ones((3, 3), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(255 - lines, connectivity=4)
    height, width = gray.shape
    boxes = []
    for x, y, w, h, area in stats[1:count]:
        outside = x == 0 or y == 0 or x + w == width or y + h == height
        if not outside and w >= text_height * 0.8 and h >= text_height * 0.7 and area >= 0.8 * w * h:
            boxes.append((float(x), float(y), float(x + w), float(y + h)))
    if len(boxes) < 2:
        return []
    gap = text_height * 0.6
    xs = cluster([b[0] for b in boxes] + [b[2] for b in boxes], gap)
    ys = cluster([b[1] for b in boxes] + [b[3] for b in boxes], gap)
    covered = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes)
    if covered < 0.85 * (xs[-1] - xs[0]) * (ys[-1] - ys[0]):
        return []  # parts of the grid are open: let the model decide

    def nearest(edges: list[float], value: float) -> int:
        return min(range(len(edges)), key=lambda i: abs(edges[i] - value))

    cells = [Cell(b, max(1, nearest(xs, b[2]) - nearest(xs, b[0])), max(1, nearest(ys, b[3]) - nearest(ys, b[1])),
                  nearest(ys, b[1])) for b in boxes]
    return sorted(cells, key=lambda c: (c.row, c.bbox[0]))


def fill(cells: list[Cell], lines: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    """Put every line into the cell that holds most of it. -> (each cell's lines, lines left over)."""
    held: list[list[dict]] = [[] for _ in cells]
    left = []
    for line in lines:
        shares = [overlap(line["bbox"], cell.bbox) for cell in cells]
        best = max(range(len(cells)), key=shares.__getitem__, default=None)
        if best is None or shares[best] == 0:
            left.append(line)
        else:
            held[best].append(line)
    return held, left


def table_html(cells: list[Cell], held: list[list[dict]]) -> str:
    rows: dict[int, list[str]] = {}
    for cell, lines in zip(cells, held):
        span = "".join(f' {name}="{value}"' for name, value in (("colspan", cell.colspan), ("rowspan", cell.rowspan))
                       if value > 1)
        rows.setdefault(cell.row, []).append(
            f"<td{span}>{html.escape(''.join(line['text'] for line in lines), quote=False)}</td>")
    return "<table>" + "".join(f"<tr>{''.join(rows[r])}</tr>" for r in sorted(rows)) + "</table>"


def move(box: Sequence[float], matrix: np.ndarray) -> list[int]:
    """[x0, y0, x1, y1] through an axis-aligned 3x3 matrix."""
    corners = matrix @ np.array([[box[0], box[2]], [box[1], box[3]], [1, 1]], np.float64)
    low, high = corners[:2].min(1), corners[:2].max(1)
    return [round(float(low[0])), round(float(low[1])), round(float(high[0])), round(float(high[1]))]


def _shift(box: Sequence[float], x: int, y: int) -> list[float]:
    return [box[0] + x, box[1] + y, box[2] + x, box[3] + y]


class Structure:
    def __init__(self, folder: Path, threads: int):
        self.layout = Layout(folder / "layout", threads)
        self.table = Table(folder / "table", threads)

    def describe(self, image: np.ndarray, result: dict, stamp_fields: Sequence[str] = ()) -> dict:
        """The page as sent and what was read on it -> the same result, its text now Markdown, plus regions and fields.

        Disputed characters keep their marks; a field has the chosen reading and `review` instead. Boxes stay in the
        coordinates of the image as sent. Amounts and dates that contradict one another are named in `warnings`, and
        their lines and fields are for a person to check. With `stamp_fields` also the stamps, and for each of these
        fields where it stands and whether it is stamped (stamp_check.places).
        """
        turn = result.get("rotation", 0)
        upright = quarter_turn(turn, image.shape[1], image.shape[0])
        lines = [{"text": line.get("marked") or line["text"], "plain": line["text"],
                  "review": line.get("status") == "review", "confidence": line.get("confidence"),
                  **{key: line.get(key) for key in ("stamp", "sheet", "note", "upward")},
                  "bbox": move(line["bbox"], upright)}
                 for line in result["lines"]]
        found = checks.of_page(lines)
        contradicted = {at: finding.code for finding in reversed(found) for at in finding.lines}
        for at in contradicted:
            lines[at]["review"] = True

        def places(name: str) -> list[np.ndarray]:
            return [cv2.perspectiveTransform(np.array([part["polygon"]], np.float64), upright)[0].astype(np.float32)
                    for part in result.get(name, [])]

        page, notes = np.ascontiguousarray(np.rot90(image, turn // 90)), places("notes")
        stamped = stamps.on_page(sheets.without(page, notes))  # a note is coloured, and what is on it is not on the form
        document = self(page, lines, places("sheets"), notes, stamped, stamp_fields)
        back = np.linalg.inv(upright)
        for part in (*document["regions"], *document["fields"]):
            part["bbox"] = move(part["bbox"], back)
        answer = {**result, "text": document["markdown"], "regions": document["regions"], "fields": document["fields"]}
        if stamp_fields:
            answer["stamps"] = [{"bbox": move(stamp.box, back), "color": stamp.colour} for stamp in stamped]
            answer["stamp_places"] = [{**place, "bbox": move(place["bbox"], back)} for place in document["stamp_places"]]
        if found:
            answer["lines"] = [{**line, "contradicted": contradicted[at]} if at in contradicted else line
                               for at, line in enumerate(result["lines"])]
            answer["review"] = sum(line.get("status") == "review" or "contradicted" in line for line in answer["lines"])
            answer["warnings"] = [{"code": finding.code, "labels": list(finding.labels)} for finding in found]
        return answer

    def __call__(self, image: np.ndarray, lines: list[dict], upper: Sequence[np.ndarray] = (),
                 notes: Sequence[np.ndarray] = (), found: Sequence[stamps.Found] = (),
                 stamp_fields: Sequence[str] = ()) -> dict:
        """Upright RGB page and its lines (bbox in page coordinates) -> {markdown, regions, fields, stamp_places}. `upper`
        and `notes` are the sheets and the sticky notes that lie on the page, `found` the stamps on it: each
        sheet is taken apart alone, so that no table or region reaches from one into another and no stamp counts for a
        place on another. What runs up the page or stands on a note belongs to no row or field."""
        blocks: list[dict] = []
        fields: list[dict] = []
        places: list[dict] = []
        bare = sheets.without(image, notes)
        parts = Regions(list(upper))
        lies_on = [parts.place(np.reshape(stamp.box, (2, 2)))[0] for stamp in found]
        for number, polygon in enumerate((None, *upper), 1):
            x0, y0, page = 0, 0, sheets.without(bare, upper)
            if polygon is not None:
                x0, y0 = (max(0, int(low)) for low in polygon.min(0))
                right, bottom = (int(np.ceil(high)) for high in polygon.max(0))
                page = np.ascontiguousarray(bare[y0:bottom, x0:right])
            own = [line for line in lines if (line.get("sheet") or 1) == number and not line.get("note")]
            here = [at for at, sheet in enumerate(lies_on) if sheet == number]
            stamped = [found[at]._replace(box=_shift(found[at].box, -x0, -y0)) for at in here]
            part = self._sheet(page, [{**line, "bbox": _shift(line["bbox"], -x0, -y0)} for line in own],
                               [stamp.box for stamp in stamped])
            for entry in (*part["regions"], *part["fields"]):
                entry["bbox"] = _shift(entry["bbox"], x0, y0)
                if upper:
                    entry["sheet"] = number
            blocks += part["regions"]
            fields += part["fields"]
            if stamp_fields:
                places += [{**place, "bbox": _shift(place["bbox"], x0, y0), "stamps": [here[at] for at in place["stamps"]]}
                           for place in stamp_check.places(stamp_fields, part["tables"], part["outside"], stamped)]
        for number, polygon in enumerate(notes, 1):
            written = [line for line in lines if line.get("note") == number]
            low, high = polygon.min(0), polygon.max(0)
            blocks.append({"type": "note", "bbox": [round(float(at)) for at in (*low, *high)], "score": 1.0,
                           "text": "\n".join(line["text"] for line in written),
                           **({"sheet": written[0].get("sheet") or 1} if upper and written else {})})
        return {"markdown": markdown(blocks), "regions": blocks, "fields": fields, "stamp_places": places}

    def _sheet(self, image: np.ndarray, lines: list[dict], found: Sequence[Sequence[float]]) -> dict:
        """One sheet, its lines and the boxes of its stamps -> its regions in reading order, its fields, the cells of every
        table with their lines, and the lines outside the tables."""
        regions = self.layout(image)
        owner: dict[int, list[dict]] = {i: [] for i in range(len(regions))}
        loose = []
        for line in lines:
            shares = [overlap(line["bbox"], region.bbox) for region in regions]
            best = max(range(len(regions)), key=shares.__getitem__, default=None)
            if best is None or shares[best] < 0.5:
                loose.append(line)
            else:
                owner[best].append(line)
        aside = [line for line in loose if line.get("upward")]
        loose = [line for line in loose if not line.get("upward")]
        blocks = []
        outside, fields = list(loose), []  # the lines outside every table; what the tables hold
        tables: list[list[form_fields.Place]] = []
        for i, region in enumerate(regions):
            block = {"type": region.type, "bbox": [round(v) for v in region.bbox], "score": round(region.score, 2)}
            if region.type == "table":
                pad = max(12, int(0.015 * max(image.shape[:2])))  # the box may cut through the outer ruling
                x0, y0 = max(0, int(region.bbox[0]) - pad), max(0, int(region.bbox[1]) - pad)
                crop = image[y0:int(region.bbox[3]) + pad + 1, x0:int(region.bbox[2]) + pad + 1]
                cells = []
                if min(crop.shape[:2]) >= 16:
                    heights = sorted(line["bbox"][3] - line["bbox"][1] for line in owner[i])
                    cells = ruled_cells(crop, heights[len(heights) // 2] if heights else 24,
                                        [_shift(box, -x0, -y0) for box in found]) or self.table(crop)
                local = [{**line, "bbox": [line["bbox"][0] - x0, line["bbox"][1] - y0,
                                           line["bbox"][2] - x0, line["bbox"][3] - y0]} for line in owner[i]]
                held, left = fill(cells, local)
                tables.append([form_fields.Place(_shift(cell.bbox, x0, y0), cell.row, cell.rowspan, [
                    {**line, "bbox": _shift(line["bbox"], x0, y0)} for line in inside])
                    for cell, inside in zip(cells, held)])
                block["html"] = table_html(cells, held)
                for field in form_fields.of_table([form_fields.Place(cell.bbox, cell.row, cell.rowspan, inside)
                                                   for cell, inside in zip(cells, held)]):
                    x, y, right, bottom = field["bbox"]
                    fields.append({**field, "bbox": [x + x0, y + y0, right + x0, bottom + y0]})
                # nothing that was read may disappear because the table model missed a cell
                block["text"] = "\n".join(line["text"] for line in left)
            else:
                aside += [line for line in owner[i] if line.get("upward")]
                owner[i] = [line for line in owner[i] if not line.get("upward")]
                block["text"] = "\n".join(line["text"] for line in owner[i])
                outside += owner[i]
            blocks.append(block)
        for line in loose:  # outside every region: keep its place from top to bottom
            at = next((n for n, b in enumerate(blocks) if b["bbox"][1] > line["bbox"][1]), len(blocks))
            blocks.insert(at, {"type": "text", "bbox": [round(v) for v in line["bbox"]], "score": 0.0,
                               "text": line["text"]})
        for line in aside:  # it runs up the page beside the others and follows them; in a table it stays in its cell
            blocks.append({"type": "text", "bbox": [round(v) for v in line["bbox"]], "score": 0.0, "text": line["text"]})
        return {"regions": blocks, "fields": form_fields.of_lines(outside) + fields, "tables": tables, "outside": outside}


def markdown(blocks: list[dict]) -> str:
    parts = []
    for block in blocks:
        text = block.get("text", "")
        if block["type"] == "table":
            parts += [block["html"], text]
        elif block["type"] == "note" and text:
            parts.append("\n".join(f"> {line}" for line in text.split("\n")))
        elif block["type"] in TITLES and text:
            parts.append(f"{TITLES[block['type']]} {text.replace(chr(10), '')}")
        elif block["type"] in PICTURES:
            parts += [f"![{block['type']}]()", text]
        else:
            parts.append(text)
    return "\n\n".join(part for part in parts if part)
