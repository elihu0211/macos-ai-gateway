"""Image decoding and Apple Vision. Runs in the Vision processes (and decodes for the model path).

Vision serialises its work inside a process, so throughput comes from running several processes:
four recognise about three times as many pages as one.
"""
import base64
import binascii
import contextlib
import io
import os

import numpy as np
import objc
import Quartz
import Vision
from Foundation import NSData
from PIL import Image, ImageOps, UnidentifiedImageError

from aigw.queueing import Rejected

LANGUAGES = os.environ.get("OCR_LANGUAGES", "zh-Hant,en-US").split(",")
MAX_PIXELS = int(os.environ.get("OCR_MAX_MEGAPIXELS") or 50) * 1_000_000
CROP_PAD = 0.18
ROW_GAP = 0.6
SRGB = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)


@contextlib.contextmanager
def open_image(url: str):
    """Only data URIs: the service never fetches remote addresses. Yields the image before decoding."""
    head, _, payload = url.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise Rejected(400, "image_url must be an inline data:...;base64, URI")
    try:
        image = Image.open(io.BytesIO(base64.b64decode(payload, validate=True)))
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        yield image
    except (binascii.Error, UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error


def decode_image(url: str) -> Image.Image:
    with open_image(url) as image:
        return ImageOps.exif_transpose(image).convert("RGB")


def is_column(line):
    """A column of vertical text: tall, and more than one character (a single narrow glyph is tall too)."""
    x0, y0, x1, y1 = line["bbox"]
    return y1 - y0 > 1.5 * (x1 - x0) and len(line["text"]) > 1


def reading_order(lines):
    """Mostly columns: right to left. Otherwise rows top to bottom, left to right within a row."""
    if sum(map(is_column, lines)) * 2 > len(lines):
        return sorted(lines, key=lambda l: -l["bbox"][0])
    rows = []
    for line in sorted(lines, key=lambda l: (l["bbox"][1] + l["bbox"][3]) / 2):
        center = (line["bbox"][1] + line["bbox"][3]) / 2
        if rows and rows[-1][0]["bbox"][1] <= center <= rows[-1][0]["bbox"][3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [line for row in rows for line in sorted(row, key=lambda l: l["bbox"][0])]


def vision_lines(image: Image.Image):
    """Apple Vision on the decoded pixels; boxes are [x0, y0, x1, y1] from the top left."""
    width, height = image.size
    with objc.autorelease_pool():
        # hand over the pixels as they are: encoding to PNG first costs more than recognition on photos
        pixels = image.tobytes()
        data = NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, SRGB, Quartz.kCGImageAlphaNone,
            Quartz.CGDataProviderCreateWithCFData(data), None, False, Quartz.kCGRenderingIntentDefault,
        )
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(LANGUAGES)
        request.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Apple Vision failed: {error}")
        lines = []
        for observation in request.results() or []:
            best = observation.topCandidates_(1)[0]
            box = observation.boundingBox()
            x0 = max(0, int(box.origin.x * width))
            x1 = min(width, int((box.origin.x + box.size.width) * width) + 1)
            y0 = max(0, int((1 - box.origin.y - box.size.height) * height))
            y1 = min(height, int((1 - box.origin.y) * height) + 1)
            if x1 > x0 and y1 > y0:
                lines.append({"text": str(best.string()), "confidence": round(float(best.confidence()), 2),
                              "bbox": [x0, y0, x1, y1]})
    return reading_order(lines)


def merge_rows(lines):
    """Vision often splits one handwritten line into several boxes; join neighbours on the same row."""
    merged = []
    for line in lines:
        if merged:
            a, b = merged[-1]["bbox"], line["bbox"]
            heights = (a[3] - a[1], b[3] - b[1])
            overlap = min(a[3], b[3]) - max(a[1], b[1])
            upright = not (is_column(merged[-1]) or is_column(line))
            if upright and b[0] >= a[0] and overlap > 0.5 * min(heights) and b[0] - a[2] < ROW_GAP * max(heights):
                merged[-1] = {"text": merged[-1]["text"] + line["text"],
                              "confidence": min(merged[-1]["confidence"], line["confidence"]),
                              "bbox": [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]}
                continue
        merged.append(line)
    return merged


# Jobs: what the worker processes run. Arguments and results cross process boundaries.

def warm():
    """Load Vision's model now so that the first request does not wait for it."""
    vision_lines(Image.new("RGB", (64, 64), "white"))


def recognise(url):
    """apple-vision: (size, result)."""
    image = decode_image(url)
    lines = vision_lines(image)
    return image.size, {"text": "\n".join(l["text"] for l in lines), "lines": lines}


def find_lines(url):
    """First half of hybrid-ocr: (size, lines, [(crop, vertical)], page).

    Only the crops travel on, so the full page is freed while the request waits for the model.
    `page` is set only when no line was found, for the whole-image fallback.
    """
    image = decode_image(url)
    lines = merge_rows(vision_lines(image))
    width, height = image.size
    pixels = np.asarray(image)
    crops = []
    for line in lines:
        x0, y0, x1, y1 = line["bbox"]
        pad = int(min(x1 - x0, y1 - y0) * CROP_PAD)
        crop = pixels[max(0, y0 - pad):min(height, y1 + pad), max(0, x0 - pad):min(width, x1 + pad)]
        crops.append((crop.copy(), is_column(line)))
    return image.size, lines, crops, None if lines else pixels


def load_page(url):
    """sikadeer-ocr: (size, pixels)."""
    image = decode_image(url)
    return image.size, np.asarray(image)
