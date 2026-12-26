"""Where the personal data is on a page: boxes for what the text says and for what is not text.

Pure functions over a reading (see aigw_client.Reading) and pixels. Nothing here touches the network.
"""
from __future__ import annotations

import importlib
import math
import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from redaction.color import red_boxes
from redaction.detect import ENTITIES, Hit, find, is_label, label_kinds, normalise, value_span
from redaction.rulings import Rulings, fence, rulings
from redaction.shapes import Box, Detector, Gray, Mask, Polygon

if TYPE_CHECKING:  # the reading is the OCR client's; this package only needs its shape
    from aigw_client import Line, Reading

# `visual` kind -> the layout regions it paints. `image` is every picture the layout model finds, a logo and a
# photo alike. The layout model has no class for a signature.
REGION_KINDS = {"seal": {"seal"}, "image": {"image", "header_image", "footer_image"}}
COLOR_KINDS = ("red_seal",)  # found by colour alone: the patches of red ink that are large enough to be a stamp
VISION_KINDS = ("faces", "barcodes")  # found by Apple Vision, in the process that paints
VISUAL = (*REGION_KINDS, *COLOR_KINDS, *VISION_KINDS)


FILLS = ("black", "background")  # solid black, or made to look like the paper around it
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")  # or one solid colour of the caller's own


def is_fill(value: str) -> bool:
    return value in FILLS or COLOUR.fullmatch(value) is not None


class NoVision(RuntimeError):
    """Faces or barcodes were asked for and Apple Vision could not look."""


@dataclass(frozen=True)
class Options:
    entities: tuple[str, ...] = ENTITIES  # kinds of text to look for; () looks for none
    visual: tuple[str, ...] = ()  # what to paint besides text, see VISUAL
    mask_review: bool = False  # paint every line a hybrid-ocr reading left marked for review
    pad: int = 4  # pixels added around every box
    slack: float = 0.2  # a hit is also widened along its text by this share of the height of its characters
    fill: str = "black"  # how a box is erased: one of FILLS, or #RRGGBB


@dataclass(frozen=True)
class Finding:
    """One box that is painted. It never carries the data itself."""
    kind: str  # an entity (tw_id, phone, ...), a visual kind (seal, image, red_seal, faces, barcodes) or "review"
    box: Box  # as painted
    source: str  # text | layout | color | vision | review


def grow(box: Box, pad: int, width: int, height: int, pad_y: int | None = None) -> Box:
    """The box widened by `pad` pixels on every side, or by `pad` across and `pad_y` up and down; kept in the image."""
    x0, y0, x1, y1 = box
    pad_y = pad if pad_y is None else pad_y
    return max(0, x0 - pad), max(0, y0 - pad_y), min(width, x1 + pad), min(height, y1 + pad_y)


def size_of(polygon: Polygon) -> float:
    """The longer side of a character's box: its height, whichever way it is turned."""
    return max(math.dist(polygon[0], polygon[1]), math.dist(polygon[1], polygon[2]))


def runs_up_or_down(line: Line) -> bool:
    """Does the text of this line run along the y axis of the image? From its first character to its last. A line
    with no character boxes (apple-vision) is judged by its shape: a line of several characters that is taller
    than it is wide."""
    if not line.chars:
        x0, y0, x1, y1 = line.bbox
        return len(line.text) > 1 and y1 - y0 > x1 - x0

    def centre(polygon: Polygon) -> tuple[float, float]:
        return sum(p[0] for p in polygon) / len(polygon), sum(p[1] for p in polygon) / len(polygon)

    (x0, y0), (x1, y1) = centre(line.chars[0].polygon), centre(line.chars[-1].polygon)
    return abs(y1 - y0) > abs(x1 - x0)


def named_hits(text: str, names: Sequence[str], others: Sequence[Hit]) -> list[Hit]:
    """Every place in `text` where one of `names` stands, except where a rule found a name already. A name in Latin
    letters is not looked for inside a longer word: Ann is not in Annual."""
    norm, origin = normalise(text)
    taken = [(h.start, h.end) for h in others if h.kind == "name"]
    out: list[Hit] = []
    for name in sorted(names, key=len, reverse=True):  # the longest first, so 王小明 is one hit and not 小明 too
        pattern = re.escape(normalise(name)[0])
        for match in re.finditer(rf"(?<![A-Za-z]){pattern}(?![A-Za-z])" if name.isascii() else pattern, norm):
            start, end = origin[match.start()], origin[match.end() - 1] + 1
            if not any(start < b and a < end for a, b in taken):
                taken.append((start, end))
                out.append(Hit("name", start, end))
    return out


def text_findings(reading: Reading, options: Options, lines: Rulings | None = None,
                  names: Sequence[str] = ()) -> list[Finding]:
    """The boxes of the personal data the text of the reading holds.

    A line with no character boxes is painted whole, because a hit somewhere in it cannot be placed closer; a
    line still marked for review is painted whole when `mask_review` is set, because its text may be wrong
    exactly where the data is.

    Character boxes come from the peaks of the recogniser's output, so their ends are a few pixels off: along the
    text a hit is widened by `pad` or by `slack` times the height of its characters, whichever is more; across it
    by `pad`, so that a neighbouring line is not cut. Which way the text runs is read from the character boxes
    themselves, because a page photographed on its side has horizontal lines that run up the image.

    The margin that is added stops at a ruling of a table (`lines`, see redaction.rulings): it is there so that a
    stroke is not cut short, and it would otherwise be painted over the line and over the cell on its other side."""
    width, height, pad = reading.width, reading.height, options.pad

    def held(core: Box, grown: Box) -> Box:
        return grown if lines is None else fence(core, grown, lines)

    def place(line: Line, hit: Hit) -> Finding:
        if line.chars is None:  # a hit somewhere in the line cannot be placed closer
            return Finding(hit.kind, held(line.bbox, grow(line.bbox, pad, width, height)), "text")
        run = line.chars[hit.start:hit.end]
        xs = [p[0] for c in run for p in c.polygon]
        ys = [p[1] for c in run for p in c.polygon]
        reach = max(pad, round(options.slack * statistics.median(size_of(c.polygon) for c in run)))
        box = (min(xs), min(ys), max(xs), max(ys))
        grown = grow(box, pad, width, height, reach) if runs_up_or_down(line) else grow(box, reach, width, height, pad)
        return Finding(hit.kind, held(box, grown), "text")

    out: list[Finding] = []
    seen: set[tuple[int, str, int, int]] = set()
    cells = cell_values(reading, options)  # values in cells of their own, away from their labels
    for line in reading.lines:
        hits = find(line.text, options.entities) if options.entities else []
        if names and "name" in options.entities:
            hits += named_hits(line.text, names, [*hits, *(hit for other, hit in cells if other is line)])
        if options.mask_review and line.status == "review":
            box = held(line.bbox, grow(line.bbox, pad, width, height))
            out += [Finding(hit.kind, box, "text") for hit in hits] or [Finding("review", box, "review")]
            continue
        for hit in hits:
            seen.add((id(line), hit.kind, hit.start, hit.end))
            out.append(place(line, hit))
    for line, hit in cells:
        if (id(line), hit.kind, hit.start, hit.end) not in seen:
            out.append(place(line, hit))
    return out


def same_row(a: Line, b: Line) -> bool:
    """Whether two horizontal lines stand side by side: they share at least half of the height of the shorter."""
    overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    return overlap >= 0.5 * min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])


def cell_values(reading: Reading, options: Options) -> list[tuple[Line, Hit]]:
    """(line, hit) for each value that a form keeps in a cell of its own: the line is only 姓名： and the name is
    the line to its right on the same row. When that neighbour is another label, as in a row of column headings,
    the value is the line right below the label, if there is one. A line that is itself a label is never a value,
    and a label with nothing beside it takes nothing: the next field is not its value."""
    if not options.entities:
        return []
    found: list[tuple[Line, Hit]] = []
    for label in reading.lines:
        kinds = label_kinds(label.text, options.entities)
        if not kinds or runs_up_or_down(label):
            continue
        x0, y0, x1, y1 = label.bbox
        tall = y1 - y0
        beside = [other for other in reading.lines if other is not label and not runs_up_or_down(other)
                  and same_row(label, other) and other.bbox[0] >= x1 - tall]
        if not beside:
            continue
        nearest = min(beside, key=lambda other: other.bbox[0])
        value = nearest
        if is_label(nearest.text):  # a row of headings: the values are under them
            below = [other for other in reading.lines if other is not label and not runs_up_or_down(other)
                     and 0 <= other.bbox[1] - y1 <= 2.5 * tall
                     and min(x1, other.bbox[2]) - max(x0, other.bbox[0]) >= 0.3 * (x1 - x0)]
            if not below:
                continue
            value = min(below, key=lambda other: other.bbox[1])
        if is_label(value.text):
            continue
        for kind in kinds:
            span = value_span(kind, value.text)
            if span:
                found.append((value, Hit(kind, *span)))
    return found


def regions_of(reading: Reading, kinds: Iterable[str]) -> list[tuple[str, Box]]:
    """(kind, box) of the layout regions in the reading that belong to the asked kinds."""
    kind_of = {region_type: kind for kind in kinds if kind in REGION_KINDS for region_type in REGION_KINDS[kind]}
    return [(kind_of[r.type], r.bbox) for r in reading.regions if r.type in kind_of]


def from_vision(x: float, y: float, w: float, h: float, width: int, height: int) -> Box:
    """A Vision box (0 to 1, origin at the bottom left) -> pixels from the top left, rounded outwards."""
    return (max(0, math.floor(x * width)), max(0, math.floor((1 - y - h) * height)),
            min(width, math.ceil((x + w) * width)), min(height, math.ceil((1 - y) * height)))


def vision_boxes(image: Image.Image, kinds: Sequence[str]) -> list[tuple[str, Box]]:
    """(kind, box) of the faces and barcodes Apple Vision finds in the pixels, which stay on this machine.

    It fails rather than return less: a page meant to lose its faces must not come out looking as if it had
    none. A barcode's payload is not read."""
    try:  # pyobjc builds its classes at run time and ships no types, so the frameworks are `Any` and stay in here
        objc, Quartz, Vision, Foundation = (importlib.import_module(name)
                                            for name in ("objc", "Quartz", "Vision", "Foundation"))
    except ImportError as error:
        raise NoVision(f"faces and barcodes need Apple Vision (macOS with pyobjc): {error}") from error
    width, height = image.size
    makers = {"faces": Vision.VNDetectFaceRectanglesRequest, "barcodes": Vision.VNDetectBarcodesRequest}
    requests = {kind: makers[kind].alloc().init() for kind in kinds}
    with objc.autorelease_pool():
        pixels = image.convert("RGB").tobytes()
        data = Foundation.NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
            Quartz.kCGImageAlphaNone, Quartz.CGDataProviderCreateWithCFData(data), None, False,
            Quartz.kCGRenderingIntentDefault)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_(list(requests.values()), None)
        if not ok:
            raise NoVision(f"Apple Vision failed: {error}")
        found: list[tuple[str, Box]] = []
        for kind, request in requests.items():
            observations: list[Any] = list(request.results() or [])
            for observation in observations:
                box: Any = observation.boundingBox()
                found.append((kind, from_vision(float(box.origin.x), float(box.origin.y), float(box.size.width),
                                                float(box.size.height), width, height)))
    return found


def margin(kind: str, box: Box, pad: int) -> int:
    """A face rectangle stops at the brow and the chin, so a face is painted a fifth wider than Vision drew it."""
    x0, y0, x1, y1 = box
    return max(pad, round(0.2 * max(x1 - x0, y1 - y0))) if kind == "faces" else pad


def visual_findings(image: Image.Image, reading: Reading, options: Options,
                    detect: Detector = vision_boxes) -> list[Finding]:
    """The boxes of what is not text. `detect` looks for faces and barcodes."""
    layout = [(kind, box, "layout") for kind, box in regions_of(reading, options.visual)]
    colour = [("red_seal", box, "color") for box in red_boxes(image)] if "red_seal" in options.visual else []
    asked = [kind for kind in VISION_KINDS if kind in options.visual]
    seen = layout + colour + [(kind, box, "vision") for kind, box in (detect(image, asked) if asked else [])]
    return [Finding(kind, grow(box, margin(kind, box, options.pad), reading.width, reading.height), source)
            for kind, box, source in seen]


SNAP = 10  # the most a box is widened to take in ink that sticks out of it, in pixels
SNAP_INK = 40  # a pixel this much darker or lighter than the paper around the box is ink
SNAP_RULING = 0.9  # a column or row that is ink over this share of the box is a ruled line, not part of a character


def snap(gray: Gray, finding: Finding, lines: Mask | None = None) -> Finding:
    """The box widened at its ends to take in the ink that sticks out of it. The character boxes of a reading end a
    few pixels off, and a sliver of a stroke left outside the box would stay readable on the page. It follows ink
    that touches the box (a gap of one pixel is bridged) up to SNAP pixels, and stops at a ruled line: the line of
    a table next to a value is not part of it. Table lines that are known (`lines`) are not ink to follow: a box whose
    rows have a line across them would otherwise be widened along it."""
    height, width = gray.shape
    x0, y0, x1, y1 = finding.box
    rx0, ry0, rx1, ry1 = max(0, x0 - SNAP), max(0, y0 - SNAP), min(width, x1 + SNAP), min(height, y1 + SNAP)
    paper = float(np.median(gray[ry0:ry1, rx0:rx1]))
    inked = np.abs(gray[ry0:ry1, rx0:rx1] - paper) > SNAP_INK
    if lines is not None:
        inked &= ~lines[ry0:ry1, rx0:rx1]

    def reach(across: Mask, beside: Mask) -> int:
        """How many lines outwards from the box are covered by ink that touches it. `across` holds each line over the
        box and its margin, `beside` over the box alone: a line that is ink all across the margin as well is a ruling."""
        taken = gap = 0
        for i, (whole, part) in enumerate(zip(across[:SNAP], beside[:SNAP])):
            if len(whole) and float(whole.mean()) >= SNAP_RULING:
                break
            if len(part) and part.any():
                taken, gap = i + 1, 0
            else:
                gap += 1
                if gap >= 2:
                    break
        return taken

    cx0, cy0, cx1, cy1 = x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0
    if x1 - x0 >= y1 - y0:  # text that runs along the page: widen at the left and the right
        left = reach(inked[:, :cx0][:, ::-1].T, inked[cy0:cy1, :cx0][:, ::-1].T)
        right = reach(inked[:, cx1:].T, inked[cy0:cy1, cx1:].T)
        return Finding(finding.kind, (x0 - left, y0, x1 + right, y1), finding.source)
    top = reach(inked[:cy0][::-1], inked[:cy0, cx0:cx1][::-1])  # text that runs up or down: top and bottom
    bottom = reach(inked[cy1:], inked[cy1:, cx0:cx1])
    return Finding(finding.kind, (x0, y0 - top, x1, y1 + bottom), finding.source)


def plan(image: Image.Image, reading: Reading, options: Options = Options(), detect: Detector = vision_boxes,
         lines: Rulings | None = None, names: Sequence[str] = ()) -> list[Finding]:
    """Every box to paint on this picture, from the text of the reading and from what is not text. `names` are the
    names found in that text by other means than the rules (redaction.names). `lines` are the
    table lines of the picture, found here if they are not given."""
    found = text_findings(reading, options, names=names)
    if found:
        lines = rulings(image) if lines is None else lines
        found = text_findings(reading, options, lines, names)
        gray: Gray = np.asarray(image.convert("L"), dtype=np.int16)
        found = [snap(gray, finding, lines.both) for finding in found]
    return found + visual_findings(image, reading, options, detect)
