"""A PDF to page pictures and back.

The PDF that comes out is made of the painted pictures alone. The text layer of the original, its form fields,
annotations, attachments and document information are not in it, so nothing hides under a black box and nothing
else is carried over either. Pages are built one at a time and merged at the end, so a long document is never
held as decoded pictures all at once.
"""
from __future__ import annotations

import io
import math
from collections.abc import Iterator
from contextlib import contextmanager

import pypdfium2
from PIL import Image


class PdfRefused(ValueError):
    """This PDF cannot be taken. `status` is the HTTP status that tells the caller why."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def is_pdf(raw: bytes) -> bool:
    """By content, not by what the caller says it is."""
    return raw.startswith(b"%PDF-")


@contextmanager
def open_pages(raw: bytes, dpi: int, max_pages: int, max_pixels: int):
    """Yield (page count, an iterator of the pages as RGB pictures rendered at `dpi`).

    The count and the size of every page are checked before the first page is rendered, so that a PDF that
    would be refused is refused before any of it is read. A page that is too large is refused, not shrunk:
    the pictures and the PDF built from them must keep the size of the pages."""
    try:
        document = pypdfium2.PdfDocument(raw)
    except pypdfium2.PdfiumError as error:
        raise PdfRefused(400, "cannot open the PDF: it is damaged or needs a password") from error
    try:
        count = len(document)
        if count == 0:
            raise PdfRefused(400, "the PDF has no pages")
        if count > max_pages:
            raise PdfRefused(413, f"the PDF has {count} pages; the limit is {max_pages}")
        scale = dpi / 72
        for number in range(count):
            # in points, 72 to the inch; document[number].get_size() would unpack the whole content of the page first,
            # and a file of 1 KB can unpack to hundreds of megabytes
            width, height = document.get_page_size(number)
            if math.ceil(width * scale) * math.ceil(height * scale) > max_pixels:
                raise PdfRefused(413, f"page {number + 1} is larger than {max_pixels // 1_000_000} megapixels "
                                      f"at {dpi} dpi")
        document.init_forms()  # without this the filled-in fields of a PDF form are not drawn

        def render() -> Iterator[Image.Image]:
            for number in range(count):
                try:
                    yield document[number].render(scale=scale).to_pil().convert("RGB")
                except pypdfium2.PdfiumError as error:
                    raise PdfRefused(400, f"cannot render page {number + 1} of the PDF") from error

        yield count, render()
    finally:
        document.close()


def page_pdf(image: Image.Image, dpi: int) -> bytes:
    """A PDF of one page holding this picture, as large on paper as the page it was rendered from."""
    out = io.BytesIO()
    image.convert("RGB").save(out, "PDF", resolution=dpi, quality=95)
    return out.getvalue()


def merge(pages: list[bytes]) -> bytes:
    """One PDF from single-page PDFs. Built by pdfium from the pages alone: the document information that
    the single pages carry is left behind."""
    merged = pypdfium2.PdfDocument.new()
    try:
        for data in pages:
            single = pypdfium2.PdfDocument(data)
            try:
                merged.import_pages(single)
            finally:
                single.close()
        out = io.BytesIO()
        merged.save(out)
        return out.getvalue()
    finally:
        merged.close()
