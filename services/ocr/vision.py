"""Image decoding and Apple Vision (bound to the CPU). Runs in the worker processes.

Vision serialises its work inside a process, so throughput comes from running several processes:
four recognise about three times as many pages as one.
"""
import base64
import contextlib
import importlib
import io
import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path

from typing import Any

from PIL import Image, UnidentifiedImageError

from aigw.images import FORMATS, NAMES, media_type
from aigw.queueing import Rejected
from aigw.settings import Ocr, load
from pipeline.layout import reading_order
from pipeline.pixels import to_rgb

# PyObjC has no types: its modules are `Any`, and everything that comes out of them is checked where it is used
objc: Any = importlib.import_module("objc")
Quartz: Any = importlib.import_module("Quartz")
Vision: Any = importlib.import_module("Vision")
Foundation: Any = importlib.import_module("Foundation")
NSData: Any = Foundation.NSData

settings = load(Ocr)
LANGUAGES = settings.ocr_languages.split(",")
MAX_PIXELS = settings.ocr_max_megapixels * 1_000_000
SRGB = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)


def _decode_heic(raw: bytes) -> Image.Image:
    """Decode HEIC/HEIF images natively via macOS ImageIO (zero extra Python deps)."""
    with objc.autorelease_pool():
        data = NSData.dataWithBytes_length_(raw, len(raw))
        src = Quartz.CGImageSourceCreateWithData(data, None)
        if src is None or Quartz.CGImageSourceGetCount(src) < 1:
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        props = Quartz.CGImageSourceCopyPropertiesAtIndex(src, 0, None) or {}
        width = int(props.get("PixelWidth", 0) or 0)
        height = int(props.get("PixelHeight", 0) or 0)
        if width <= 0 or height <= 0:
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        if width * height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        out = Foundation.NSMutableData.data()
        dest = Quartz.CGImageDestinationCreateWithData(out, "public.png", 1, None)
        if dest is None:
            raise Rejected(400, "cannot initialize HEIC decoder")
        Quartz.CGImageDestinationAddImageFromSource(dest, src, 0, None)
        if not Quartz.CGImageDestinationFinalize(dest):
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        png_bytes = bytes(out)
    return Image.open(io.BytesIO(png_bytes), formats=("PNG",))


@contextlib.contextmanager
def open_image(source: str | bytes):
    """The bytes of an image file, or a data URI with them: the service never fetches remote addresses. Yields the
    image before decoding."""
    if isinstance(source, str):
        head, _, payload = source.partition(",")
        if not (head.startswith("data:") and head.endswith(";base64")):
            raise Rejected(400, "image_url must be an inline data:...;base64, URI")
        try:
            raw = base64.b64decode(payload, validate=True)
        except ValueError as error:  # binascii.Error is one; text that is not ASCII raises another
            raise Rejected(400, f"cannot decode image: {error}") from error
    else:
        raw = source
    try:
        if media_type(raw[:16]) == "image/heic":
            yield _decode_heic(raw)
            return
        image = Image.open(io.BytesIO(raw), formats=FORMATS)
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        yield image
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error


def decode_image(source: str | bytes) -> Image.Image:
    with open_image(source) as image:
        return to_rgb(image)


def bind_to_cpu(request):
    """Run recognition on the CPU instead of letting Vision pick the Neural Engine or the GPU."""
    devices, error = request.supportedComputeStageDevicesAndReturnError_(None)
    if error:
        raise RuntimeError(f"Apple Vision has no compute device list: {error}")
    for stage, available in devices.items():
        cpu = next((d for d in available if type(d).__name__ == "MLCPUComputeDevice"), None)
        if cpu is None:
            raise RuntimeError(f"Apple Vision cannot run stage {stage} on the CPU")
        request.setComputeDevice_forComputeStage_(cpu, stage)


def version() -> str | None:
    """What reads for apple-vision. The recogniser is part of macOS and has no weights of ours, so it is named by the
    system's version and the revision a new request takes; None when macOS does not tell its version."""
    system = platform.mac_ver()[0]
    if not system:
        return None
    with objc.autorelease_pool():
        return f"macOS {system}, revision {Vision.VNRecognizeTextRequest.alloc().init().revision()}"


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
        bind_to_cpu(request)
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


# Jobs: what the worker processes run. Arguments and results cross process boundaries.

VISION_DOCS_BIN = Path(__file__).resolve().parent / "vision-docs-native"


def vision_docs_available() -> bool:
    """True when the native Swift RecognizeDocumentsRequest helper is compiled and executable."""
    return VISION_DOCS_BIN.is_file() and os.access(VISION_DOCS_BIN, os.X_OK)


def format_document_markdown(doc: dict[str, Any]) -> str:
    """Render paragraphs, lists, and tables from RecognizeDocumentsRequest as Markdown."""
    blocks: list[str] = []
    for paragraph in doc.get("paragraphs", []):
        text = str(paragraph).strip()
        if text:
            blocks.append(text)
    for items in doc.get("lists", []):
        rendered = [f"- {str(item).strip()}" for item in items if str(item).strip()]
        if rendered:
            blocks.append("\n".join(rendered))
    for table in doc.get("tables", []):
        rows = [[str(cell).replace("\n", " ").strip() for cell in row] for row in table if row]
        if not rows:
            continue
        width = max(len(r) for r in rows)
        padded = [r + [""] * (width - len(r)) for r in rows]
        lines = [
            "| " + " | ".join(padded[0]) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        for row in padded[1:]:
            lines.append("| " + " | ".join(row) + " |")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def vision_document(image: Image.Image, *, timeout: float = 30.0) -> dict[str, Any] | None:
    """Run native macOS 26+ RecognizeDocumentsRequest via Swift CLI, or return None if unavailable."""
    if not vision_docs_available():
        return None
    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as tmp:
        image.save(tmp.name, format="PNG")
        cmd = [str(VISION_DOCS_BIN), tmp.name]
        if LANGUAGES:
            cmd.extend(["--languages", ",".join(LANGUAGES)])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("supported"):
        return None
    data["markdown"] = format_document_markdown(data)
    return data


def warm():
    """Load Vision's model now so that the first request does not wait for it."""
    vision_lines(Image.new("RGB", (64, 64), "white"))

