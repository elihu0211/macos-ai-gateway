"""The work of one request, in a worker process: read the page through the OCR service, find the personal data,
paint it out. Nothing here is written to disk or logged: the page and what is on it stay in memory."""
import base64
import importlib
import io
import time
from collections import Counter
from dataclasses import dataclass
from typing import NotRequired, TypedDict

import aigw_client
import redaction
from aigw.images import FORMATS, PILLOW_NAMES
from aigw.queueing import Rejected
from aigw.settings import Redact, load
from PIL import Image, UnidentifiedImageError

settings = load(Redact)
OCR_URL = settings.redact_ocr_url
OCR_TIMEOUT = settings.redact_ocr_timeout
NAME_MODEL = settings.redact_name_model
MAX_PIXELS = settings.redact_max_megapixels * 1_000_000
MAX_PAGES = settings.redact_max_pages
PDF_DPI = settings.redact_pdf_dpi


class Report(TypedDict):
    """One box that was painted: what it is and where. Never what it said."""
    type: str
    source: str
    box: list[int]
    page: NotRequired[int]  # in a PDF


class PageReport(TypedDict):
    page: int
    width: int
    height: int
    review: int
    truncated: bool
    name_model: bool | None


class Result(TypedDict):
    image: str | None  # the painted page as a data URI, for an image
    pdf: str | None  # the painted pages as a data URI, for a PDF
    findings: list[Report]
    counts: dict[str, int]
    width: int | None
    height: int | None
    pages: list[PageReport] | None
    dpi: int | None
    ocr_model: str
    review: int  # lines hybrid-ocr could not settle, and with either engine those under a red stamp
    truncated: bool  # the reading ran too long, so lines may be missing
    # whether Apple's model looked for names in all of the text; None when names were not asked for
    name_model: bool | None


class Answer(Result):
    fill: str
    dry_run: bool
    seconds: float


@dataclass(frozen=True)
class Job:
    url: str  # the page or the PDF, as an inline data URI
    ocr_model: str  # the OCR model that reads it
    options: redaction.Options
    dry_run: bool  # find, but do not paint
    dpi: int = 0  # the resolution PDF pages are rendered at; 0 is PDF_DPI


def warm() -> None:
    """Load Apple Vision's bindings now, so that the first request with faces or barcodes does not wait for them.
    If they are missing the text track still works, and a request that needs them is refused when it comes."""
    try:
        importlib.import_module("Quartz")
        importlib.import_module("Vision")
    except ImportError:
        pass


def open_uri(url: str) -> tuple[bytes, str]:
    """(the bytes, their media type) of an inline data URI. The service never fetches an address."""
    head, _, payload = url.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise Rejected(400, "image_url must be an inline data:...;base64, URI")
    try:
        return base64.b64decode(payload, validate=True), head[len("data:"):-len(";base64")] or "image/png"
    except ValueError as error:  # binascii.Error is one; text that is not ASCII raises another
        raise Rejected(400, f"cannot decode image: {error}") from error


def decode(raw: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(raw), formats=FORMATS)
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        image.load()
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {PILLOW_NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error
    return image


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def data_uri(media_type: str, data: bytes) -> str:
    return f"data:{media_type};base64," + base64.b64encode(data).decode("ascii")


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


def report(finding: redaction.Finding, page: int | None = None) -> Report:
    out = Report(type=finding.kind, source=finding.source, box=list(finding.box))
    if page is not None:
        out["page"] = page
    return out


def run(job: Job) -> Answer:
    """One page or PDF -> {image or pdf, findings, ...}. Findings say what and where, never what it said."""
    started = time.perf_counter()
    raw, media_type = open_uri(job.url)
    client = aigw_client.OcrClient(OCR_URL, "unused", model=job.ocr_model, timeout=OCR_TIMEOUT, max_retries=2)
    try:
        result: Result
        if redaction.is_pdf(raw):
            result = run_pdf(job, raw, client)
        else:
            result = run_image(job, raw, media_type, client)
    except (aigw_client.GatewayError, redaction.NoVision) as error:
        raise upstream(error) from None  # no chain: a traceback would carry the message of the original
    except redaction.SizeMismatch as error:
        raise Rejected(502, f"the OCR service read another picture: {error}") from None
    except redaction.PdfRefused as error:
        raise Rejected(error.status, str(error)) from None
    return Answer(**result, fill=job.options.fill, dry_run=job.dry_run,
                  seconds=round(time.perf_counter() - started, 3))


def read(client: aigw_client.OcrClient, job: Job, raw: bytes, media_type: str) -> aigw_client.Reading:
    layout = any(kind in redaction.REGION_KINDS for kind in job.options.visual)
    return client.read(raw, media_type, char_boxes=job.ocr_model != "apple-vision", task="json" if layout else "text")


def names_on(job: Job, reading: aigw_client.Reading) -> tuple[tuple[str, ...], bool | None]:
    """(the names the model finds in the text of the reading, whether it looked at all of it)"""
    if "name" not in job.options.entities:
        return (), None
    if not NAME_MODEL:
        return (), False
    names = redaction.find_names("\n".join(line.text for line in reading.lines))
    return names.found, names.complete


def run_image(job: Job, raw: bytes, media_type: str, client: aigw_client.OcrClient) -> Result:
    image = decode(raw)
    reading = read(client, job, raw, media_type)
    names, name_model = names_on(job, reading)
    painted: Image.Image | None
    if job.dry_run:
        painted, findings = None, redaction.analyze(image, reading, job.options, names=names)
    else:
        painted, findings = redaction.redact(image, reading, job.options, names=names)
    return Result(
        image=data_uri("image/png", png(painted)) if painted is not None else None,
        pdf=None,
        findings=[report(f) for f in findings],
        counts=dict(Counter(f.kind for f in findings)),
        width=reading.width, height=reading.height,
        pages=None, dpi=None,
        ocr_model=reading.engine,
        review=reading.review,
        truncated=reading.truncated,  # the reading ran too long, so lines may be missing
        name_model=name_model,
    )


def run_pdf(job: Job, raw: bytes, client: aigw_client.OcrClient) -> Result:
    """Each page is rendered, read and painted in turn; the painted pages become a new PDF with no text layer."""
    dpi = job.dpi or PDF_DPI
    findings: list[Report] = []
    pages: list[PageReport] = []
    painted_pages: list[bytes] = []
    engine = job.ocr_model
    with redaction.open_pages(raw, dpi, MAX_PAGES, MAX_PIXELS) as (_, rendered):
        for number, image in enumerate(rendered, start=1):
            reading = read(client, job, png(image), "image/png")
            names, name_model = names_on(job, reading)
            if job.dry_run:
                found = redaction.analyze(image, reading, job.options, names=names)
            else:
                painted, found = redaction.redact(image, reading, job.options, names=names)
                painted_pages.append(redaction.page_pdf(painted, dpi))
            engine = reading.engine
            findings += [report(f, number) for f in found]
            pages.append(PageReport(page=number, width=reading.width, height=reading.height,
                                    review=reading.review, truncated=reading.truncated,
                                    name_model=name_model))
    return Result(
        image=None,
        pdf=data_uri("application/pdf", redaction.merge(painted_pages)) if not job.dry_run else None,
        findings=findings,
        counts=dict(Counter(f["type"] for f in findings)),
        width=None, height=None,
        pages=pages, dpi=dpi,
        ocr_model=engine,
        review=sum(p["review"] for p in pages),
        truncated=any(p["truncated"] for p in pages),
        name_model=None if "name" not in job.options.entities else all(p["name_model"] for p in pages),
    )
