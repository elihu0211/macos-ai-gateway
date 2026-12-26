"""Paint the boxes out of an image."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from redaction.inpaint import erase
from redaction.plan import FILLS, Finding, Options, is_fill, plan, vision_boxes
from redaction.rulings import protected, rulings
from redaction.shapes import Box, Detector, Mask

if TYPE_CHECKING:
    from aigw_client import Reading


class SizeMismatch(ValueError):
    """The reading is of a picture of another size than this one."""


def upright(image: Image.Image) -> Image.Image:
    """The OCR service applies EXIF orientation before it reads, so its boxes are in this orientation."""
    return ImageOps.exif_transpose(image)


def paint(image: Image.Image, boxes: list[Box], fill: str = "black", keep: Mask | None = None,
          lines: Mask | None = None) -> Image.Image:
    """A new image with the boxes in solid black or the `#RRGGBB` colour of `fill`, or made to look like the paper
    around them when `fill` is "background". Built from pixels alone: no EXIF, no text chunks, no alpha channel that could hide what is
    underneath. The pixels `keep` marks, which are the table lines that cross a box, are left as they were; `lines`
    are all the table lines of the page, which the background fill leaves alone around the boxes too."""
    if not is_fill(fill):
        raise ValueError(f"fill is one of {', '.join(FILLS)}, or #RRGGBB")
    if fill == "background":
        return erase(image, boxes, keep, lines)
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image.convert("RGB"))
    draw = ImageDraw.Draw(clean)
    for box in boxes:
        draw.rectangle(box, fill=fill)
    if keep is not None:
        out = np.asarray(clean).copy()
        out[keep] = np.asarray(image.convert("RGB"))[keep]
        return Image.fromarray(out)
    return clean


def _checked(image: Image.Image, reading: Reading) -> Image.Image:
    """The picture the boxes belong to. A reading of a picture of another size is refused: its boxes would paint
    the wrong place and leave the data showing."""
    image = upright(image)
    if image.size != (reading.width, reading.height):
        raise SizeMismatch(f"the reading is of a {reading.width}x{reading.height} image, this one is "
                           f"{image.width}x{image.height}")
    return image


def analyze(image: Image.Image, reading: Reading, options: Options = Options(),
            detect: Detector = vision_boxes, names: Sequence[str] = ()) -> list[Finding]:
    """(image, reading of the same image) -> what would be painted, without painting it."""
    return plan(_checked(image, reading), reading, options, detect, names=names)


def redact(image: Image.Image, reading: Reading, options: Options = Options(),
           detect: Detector = vision_boxes, names: Sequence[str] = ()) -> tuple[Image.Image, list[Finding]]:
    """(image, reading of the same image) -> (the image with the data painted over, what was found)."""
    image = _checked(image, reading)
    lines = rulings(image)
    findings = plan(image, reading, options, detect, lines, names)
    # a table line that crosses a box of text is the table's, and stays; it is never kept inside a seal, a picture,
    # a face or a barcode, whose strokes it could be made of
    keep = protected(lines, [finding.box for finding in findings if finding.source in ("text", "review")])
    return paint(image, [finding.box for finding in findings], options.fill, keep, lines.both), findings
