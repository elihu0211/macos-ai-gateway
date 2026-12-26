"""Uploaded files to page images. Runs in the worker processes: a damaged or hostile file can then
only take down the process that was reading it. A PDF is parsed one process further, in a sandbox (aigw/pdf.py).
"""
from __future__ import annotations

import atexit
import math
import os
import threading
import time
from typing import NamedTuple, cast

from PIL import Image, UnidentifiedImageError

from aigw import pdf
from aigw.images import FORMATS
from aigw.queueing import Rejected
from pipeline.pixels import to_rgb

# characters of a list of pages, or numbers in it: taking apart one as long as a request may be takes gigabytes
MAX_SELECTION = 1000


class PageRef(NamedTuple):
    """One page of a stored upload; small enough to hand to a worker process."""

    path: str
    media_type: str
    number: int
    dpi: int


def parse_pages(spec: str) -> list[tuple[int, int]]:
    """"1-3,5" -> [(1, 3), (5, 5)]"""
    ranges = []
    for part in spec.split(","):
        first, dash, last = part.strip().partition("-")
        last = last if dash else first
        if not (first.isdecimal() and last.isdecimal() and 0 < int(first) <= int(last)):
            raise Rejected(400, 'pages must be page numbers and ranges from 1, such as "1-3,5"')
        ranges.append((int(first), int(last)))
    return ranges


def select_pages(spec: str | None, count: int) -> list[int]:
    """The page numbers asked for, in order and once each; None: all `count` pages."""
    if spec is None:
        return list(range(1, count + 1))
    chosen: set[int] = set()
    for first, last in parse_pages(spec):
        if last > count:
            raise Rejected(400, f"page {last} was asked for, the file has {count}")
        chosen.update(range(first, last + 1))
    return sorted(chosen)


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
            return to_rgb(image)
    except (UnidentifiedImageError, Image.DecompressionBombError, EOFError, OSError) as error:
        raise Rejected(400, "cannot decode the image") from error


def _open_pdf(path: str, max_pixels: int = 0) -> pdf.Document:
    try:
        return pdf.Document(path, max_pixels=max_pixels)
    except pdf.Unreadable as error:
        raise Rejected(400, "cannot open the PDF: it is damaged or needs a password") from error


PDF_CACHE_TTL = 15.0  # seconds an idle sandboxed PDF parser stays open in a worker process


class _PdfCache:
    """Keeps at most one sandboxed PDF parser open per worker so multi-page renders reuse it."""

    def __init__(self, ttl: float = PDF_CACHE_TTL) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._key: tuple[str, int, int, int] | None = None
        self._doc: pdf.Document | None = None
        self._used_at = 0.0

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._doc is not None:
            self._doc.close()
            self._doc = None
            self._key = None

    def get(self, path: str, max_pixels: int) -> pdf.Document:
        stat = os.stat(path)
        key = (path, stat.st_mtime_ns, stat.st_size, max_pixels)
        now = time.monotonic()
        with self._lock:
            if self._doc is not None and (self._key != key or now - self._used_at > self.ttl):
                self._close_locked()
            if self._doc is None:
                self._doc = _open_pdf(path, max_pixels)
                self._key = key
            self._used_at = now
            return self._doc

    def discard(self) -> None:
        with self._lock:
            self._close_locked()


_pdf_cache = _PdfCache()
# One parser answers one question at a time, and the answering process renders from several threads.
_pdf_turn = threading.Lock()
atexit.register(_pdf_cache.close)


def close_pdf_cache() -> None:
    _pdf_cache.close()


def _render_pdf(page: PageRef, max_pixels: int) -> Image.Image:
    with _pdf_turn:
        try:
            document = _pdf_cache.get(page.path, max_pixels)
            width, height = document.size(page.number - 1)  # in points, 72 to the inch
            # a very large sheet is rendered smaller rather than refused
            scale = min(page.dpi / 72, math.sqrt(max_pixels / (width * height)))
            # lib/ is type-checked against the Pillow of another environment
            return cast("Image.Image", document.render(page.number - 1, scale))
        except pdf.Unreadable as error:
            _pdf_cache.discard()
            raise Rejected(400, f"cannot render page {page.number} of the PDF") from error
        except OSError as error:
            _pdf_cache.discard()
            raise Rejected(400, "cannot open the PDF: it is damaged or needs a password") from error
        except BaseException:
            _pdf_cache.discard()
            raise
