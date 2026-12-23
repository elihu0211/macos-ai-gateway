"""Image decoding and Apple Vision (bound to the CPU). Runs in the worker processes.

Vision serialises its work inside a process, so throughput comes from running several processes:
four recognise about three times as many pages as one.
"""
import base64
import contextlib
import importlib
import io
import platform

from typing import Any

from PIL import Image, UnidentifiedImageError

from aigw.images import FORMATS, NAMES
from aigw.queueing import Rejected
from aigw.settings import Ocr, load
from pipeline.layout import reading_order
from pipeline.pixels import to_rgb

# PyObjC has no types: its modules are `Any`, and everything that comes out of them is checked where it is used
objc: Any = importlib.import_module("objc")
Quartz: Any = importlib.import_module("Quartz")
Vision: Any = importlib.import_module("Vision")
NSData: Any = importlib.import_module("Foundation").NSData

settings = load(Ocr)
LANGUAGES = settings.ocr_languages.split(",")
MAX_PIXELS = settings.ocr_max_megapixels * 1_000_000
SRGB = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)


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

def warm():
    """Load Vision's model now so that the first request does not wait for it."""
    vision_lines(Image.new("RGB", (64, 64), "white"))

