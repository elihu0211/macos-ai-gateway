"""The work of one request, in a worker process: read the page through the OCR service, find the personal data,
paint it out. Nothing here is written to disk or logged: the page and what is on it stay in memory."""
import base64
import binascii
import io
import os
import time
from collections import Counter
from dataclasses import dataclass

import aigw_client
import redaction
from aigw.queueing import Rejected
from PIL import Image, UnidentifiedImageError

OCR_URL = os.environ.get("REDACT_OCR_URL") or "http://127.0.0.1:8001"
OCR_TIMEOUT = int(os.environ.get("REDACT_OCR_TIMEOUT") or 300)
MAX_PIXELS = int(os.environ.get("REDACT_MAX_MEGAPIXELS") or 50) * 1_000_000


@dataclass(frozen=True)
class Job:
    url: str  # the page, as an inline data URI
    ocr_model: str  # the OCR model that reads it
    options: redaction.Options
    dry_run: bool  # find, but do not paint


def warm():
    """Load Apple Vision's bindings now, so that the first request with faces or barcodes does not wait for them.
    If they are missing the text track still works, and a request that needs them is refused when it comes."""
    try:
        import Quartz  # noqa: F401
        import Vision  # noqa: F401
    except ImportError:
        pass


def decode(url: str) -> tuple[bytes, str, Image.Image]:
    """(the bytes, their media type, the decoded picture) of an inline data URI. The service never fetches an address."""
    head, _, payload = url.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise Rejected(400, "image_url must be an inline data:...;base64, URI")
    try:
        raw = base64.b64decode(payload, validate=True)
        image = Image.open(io.BytesIO(raw))
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        image.load()
    except (binascii.Error, UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error
    return raw, head[len("data:"):-len(";base64")] or "image/png", image


def upstream(error: Exception) -> Rejected:
    """What the caller is told when the page could not be read or the detectors could not run."""
    if isinstance(error, redaction.NoVision):
        return Rejected(503, str(error))
    if isinstance(error, (aigw_client.RateLimited, aigw_client.Unavailable)):
        return Rejected(503, f"the OCR service cannot read the page now: {error}")
    if isinstance(error, aigw_client.Rejected) and error.status in (400, 413, 422):
        return Rejected(error.status, str(error))
    # not `str(error)`: the message of an invalid reading quotes a line of the page
    return Rejected(502, "the OCR service gave no usable reading")


def run(job: Job) -> dict:
    """One page -> {image, findings, ...}. Findings say what and where, never what it said."""
    started = time.perf_counter()
    raw, media_type, image = decode(job.url)
    layout = any(kind in redaction.REGION_KINDS for kind in job.options.visual)
    client = aigw_client.OcrClient(OCR_URL, "unused", model=job.ocr_model, timeout=OCR_TIMEOUT, max_retries=2)
    try:
        reading = client.read(raw, media_type, char_boxes=job.ocr_model != "apple-vision",
                              task="json" if layout else "text")
        if job.dry_run:
            painted, findings = None, redaction.analyze(image, reading, job.options)
        else:
            painted, findings = redaction.redact(image, reading, job.options)
    except (aigw_client.GatewayError, redaction.NoVision) as error:
        raise upstream(error) from None  # no chain: a traceback would carry the message of the original
    except redaction.SizeMismatch as error:
        raise Rejected(502, f"the OCR service read another picture: {error}") from error

    url = None
    if painted is not None:
        out = io.BytesIO()
        painted.save(out, "PNG")
        url = "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    return {
        "image": url,
        "findings": [{"type": f.kind, "source": f.source, "box": list(f.box)} for f in findings],
        "counts": dict(Counter(f.kind for f in findings)),
        "width": reading.width, "height": reading.height,
        "ocr_model": reading.engine,
        "review": reading.review,  # lines hybrid-ocr could not settle; mask_review paints them
        "truncated": reading.truncated,  # the reading ran too long, so lines may be missing
        "dry_run": job.dry_run,
        "seconds": round(time.perf_counter() - started, 3),
    }
