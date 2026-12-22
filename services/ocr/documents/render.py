"""Uploaded files to page images. Runs in the worker processes: a damaged or hostile file can then
only take down the process that was reading it. A PDF is parsed one process further, in a sandbox (aigw/pdf.py).
"""
from __future__ import annotations

import math
from typing import NamedTuple, cast

from PIL import Image, ImageOps, UnidentifiedImageError

from aigw import pdf
from aigw.images import FORMATS
from aigw.queueing import Rejected


class PageRef(NamedTuple):
    """One page of a stored upload; small enough to hand to a worker process."""

    path: str
    media_type: str
    number: int
    dpi: int


def media_type(head: bytes) -> str | None:
    """By content, not by file name or by what the caller claims."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    return None


def count_pages(path: str, kind: str) -> int:
    if kind == "application/pdf":
        with _open_pdf(path) as document:
            return document.count
    if kind != "image/tiff":
        return 1
    try:
        with Image.open(path, formats=FORMATS) as image:
            return getattr(image, "n_frames", 1)
    except (UnidentifiedImageError, OSError) as error:
        raise Rejected(400, "cannot decode the image") from error


def render(page: PageRef, max_pixels: int) -> Image.Image:
    if page.media_type == "application/pdf":
        return _render_pdf(page, max_pixels)
    try:
        with Image.open(page.path, formats=FORMATS) as image:
            image.seek(page.number - 1)
            if image.width * image.height > max_pixels:
                raise Rejected(413, f"image larger than {max_pixels // 1_000_000} megapixels")
            return ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, EOFError, OSError) as error:
        raise Rejected(400, "cannot decode the image") from error


def _open_pdf(path: str, max_pixels: int = 0) -> pdf.Document:
    try:
        return pdf.Document(path, max_pixels=max_pixels)
    except pdf.Unreadable as error:
        raise Rejected(400, "cannot open the PDF: it is damaged or needs a password") from error


def _render_pdf(page: PageRef, max_pixels: int) -> Image.Image:
    with _open_pdf(page.path, max_pixels) as document:
        try:
            width, height = document.size(page.number - 1)  # in points, 72 to the inch
            # a very large sheet is rendered smaller rather than refused
            scale = min(page.dpi / 72, math.sqrt(max_pixels / (width * height)))
            # lib/ is type-checked against the Pillow of another environment
            return cast("Image.Image", document.render(page.number - 1, scale))
        except pdf.Unreadable as error:
            raise Rejected(400, f"cannot render page {page.number} of the PDF") from error
