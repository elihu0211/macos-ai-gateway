"""Where the personal data is on a page: boxes for what the text says and for what is not text.

Pure functions over a reading (see aigw_client.Reading) and pixels. Nothing here touches the network.
"""
from __future__ import annotations

import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image

from redaction.detect import ENTITIES, find

Box = tuple[int, int, int, int]

# `visual` kind -> the layout regions it paints. `image` is every picture the layout model finds, a logo and a
# photo alike. The layout model has no class for a signature.
REGION_KINDS = {"seal": {"seal"}, "image": {"image", "header_image", "footer_image"}}
VISION_KINDS = ("faces", "barcodes")  # found by Apple Vision, in the process that paints
VISUAL = (*REGION_KINDS, *VISION_KINDS)


class NoVision(RuntimeError):
    """Faces or barcodes were asked for and Apple Vision could not look."""


@dataclass(frozen=True)
class Options:
    entities: tuple[str, ...] = ENTITIES  # kinds of text to look for; () looks for none
    visual: tuple[str, ...] = ()  # what to paint besides text, see VISUAL
    mask_review: bool = False  # paint every line a hybrid-ocr reading left marked for review
    pad: int = 4  # pixels added around every box
    slack: float = 0.2  # a hit is also widened along its text by this share of the height of its characters


@dataclass(frozen=True)
class Finding:
    """One box that is painted. It never carries the data itself."""
    kind: str  # an entity (tw_id, phone, ...), a visual kind (seal, image, faces, barcodes) or "review"
    box: Box  # as painted
    source: str  # text | layout | vision | review


def grow(box: Box, pad: int, width: int, height: int, pad_y: int | None = None) -> Box:
    """The box widened by `pad` pixels on every side, or by `pad` across and `pad_y` up and down; kept in the image."""
    x0, y0, x1, y1 = box
    pad_y = pad if pad_y is None else pad_y
    return max(0, x0 - pad), max(0, y0 - pad_y), min(width, x1 + pad), min(height, y1 + pad_y)


def size_of(polygon) -> float:
    """The longer side of a character's box: its height, whichever way it is turned."""
    return max(math.dist(polygon[0], polygon[1]), math.dist(polygon[1], polygon[2]))


def runs_up_or_down(line) -> bool:
    """Does the text of this line run along the y axis of the image? From its first character to its last."""
    def centre(polygon):
        return sum(p[0] for p in polygon) / len(polygon), sum(p[1] for p in polygon) / len(polygon)
    (x0, y0), (x1, y1) = centre(line.chars[0].polygon), centre(line.chars[-1].polygon)
    return abs(y1 - y0) > abs(x1 - x0)


def text_findings(reading, options: Options) -> list[Finding]:
    """The boxes of the personal data the text of the reading holds.

    A line with no character boxes is painted whole, because a hit somewhere in it cannot be placed closer; a
    line still marked for review is painted whole when `mask_review` is set, because its text may be wrong
    exactly where the data is.

    Character boxes come from the peaks of the recogniser's output, so their ends are a few pixels off: along the
    text a hit is widened by `pad` or by `slack` times the height of its characters, whichever is more; across it
    by `pad`, so that a neighbouring line is not cut. Which way the text runs is read from the character boxes
    themselves, because a page photographed on its side has horizontal lines that run up the image."""
    width, height, pad = reading.width, reading.height, options.pad
    out: list[Finding] = []
    for line in reading.lines:
        hits = find(line.text, options.entities) if options.entities else []
        whole = (options.mask_review and line.status == "review") or (hits and line.chars is None)
        if whole:
            box = grow(line.bbox, pad, width, height)
            out += [Finding(hit.kind, box, "text") for hit in hits] or [Finding("review", box, "review")]
            continue
        for hit in hits:
            run = line.chars[hit.start:hit.end]  # type: ignore[index]
            xs = [p[0] for c in run for p in c.polygon]
            ys = [p[1] for c in run for p in c.polygon]
            reach = max(pad, round(options.slack * statistics.median(size_of(c.polygon) for c in run)))
            box = (min(xs), min(ys), max(xs), max(ys))
            out.append(Finding(hit.kind, grow(box, pad, width, height, reach) if runs_up_or_down(line)
                               else grow(box, reach, width, height, pad), "text"))
    return out


def regions_of(reading, kinds) -> list[tuple[str, Box]]:
    """(kind, box) of the layout regions in the reading that belong to the asked kinds."""
    kind_of = {region_type: kind for kind in kinds if kind in REGION_KINDS for region_type in REGION_KINDS[kind]}
    return [(kind_of[r.type], r.bbox) for r in reading.regions if r.type in kind_of]


def from_vision(x: float, y: float, w: float, h: float, width: int, height: int) -> Box:
    """A Vision box (0 to 1, origin at the bottom left) -> pixels from the top left, rounded outwards."""
    return (max(0, math.floor(x * width)), max(0, math.floor((1 - y - h) * height)),
            min(width, math.ceil((x + w) * width)), min(height, math.ceil((1 - y) * height)))


def vision_boxes(image: Image.Image, kinds) -> list[tuple[str, Box]]:
    """(kind, box) of the faces and barcodes Apple Vision finds in the pixels, which stay on this machine.

    It fails rather than return less: a page meant to lose its faces must not come out looking as if it had
    none. A barcode's payload is not read."""
    try:
        import objc
        import Quartz
        import Vision
        from Foundation import NSData
    except ImportError as error:
        raise NoVision(f"faces and barcodes need Apple Vision (macOS with pyobjc): {error}") from error
    width, height = image.size
    makers = {"faces": Vision.VNDetectFaceRectanglesRequest, "barcodes": Vision.VNDetectBarcodesRequest}
    requests = {kind: makers[kind].alloc().init() for kind in kinds}
    with objc.autorelease_pool():
        pixels = image.convert("RGB").tobytes()
        data = NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
            Quartz.kCGImageAlphaNone, Quartz.CGDataProviderCreateWithCFData(data), None, False,
            Quartz.kCGRenderingIntentDefault)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_(list(requests.values()), None)
        if not ok:
            raise NoVision(f"Apple Vision failed: {error}")
        found = []
        for kind, request in requests.items():
            for observation in request.results() or []:
                box = observation.boundingBox()
                found.append((kind, from_vision(box.origin.x, box.origin.y, box.size.width, box.size.height,
                                                width, height)))
    return found


def margin(kind: str, box: Box, pad: int) -> int:
    """A face rectangle stops at the brow and the chin, so a face is painted a fifth wider than Vision drew it."""
    x0, y0, x1, y1 = box
    return max(pad, round(0.2 * max(x1 - x0, y1 - y0))) if kind == "faces" else pad


def visual_findings(image: Image.Image, reading, options: Options,
                    detect: Callable[[Image.Image, list[str]], list[tuple[str, Box]]] = vision_boxes) -> list[Finding]:
    """The boxes of what is not text. `detect` looks for faces and barcodes."""
    layout = [(kind, box, "layout") for kind, box in regions_of(reading, options.visual)]
    asked = [kind for kind in VISION_KINDS if kind in options.visual]
    seen = layout + [(kind, box, "vision") for kind, box in (detect(image, asked) if asked else [])]
    return [Finding(kind, grow(box, margin(kind, box, options.pad), reading.width, reading.height), source)
            for kind, box, source in seen]


def plan(image: Image.Image, reading, options: Options = Options(), detect=vision_boxes) -> list[Finding]:
    """Every box to paint on this picture, from the text of the reading and from what is not text."""
    return text_findings(reading, options) + visual_findings(image, reading, options, detect)
