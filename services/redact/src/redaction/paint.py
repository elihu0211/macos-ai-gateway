"""Paint the boxes out of an image."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageOps

from redaction.inpaint import erase
from redaction.plan import FILLS, Finding, Options, plan, vision_boxes
from redaction.shapes import Box, Detector

if TYPE_CHECKING:
    from aigw_client import Reading


class SizeMismatch(ValueError):
    """The reading is of a picture of another size than this one."""


def upright(image: Image.Image) -> Image.Image:
    """The OCR service applies EXIF orientation before it reads, so its boxes are in this orientation."""
    return ImageOps.exif_transpose(image)


def paint(image: Image.Image, boxes: list[Box], fill: str = "black") -> Image.Image:
    """A new image with the boxes in solid black, or made to look like the paper around them when `fill` is
    "background". Built from pixels alone: no EXIF, no text chunks, no alpha channel that could hide what is
    underneath."""
    if fill not in FILLS:
        raise ValueError(f"fill is one of {', '.join(FILLS)}")
    if fill == "background":
        return erase(image, boxes)
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image.convert("RGB"))
    draw = ImageDraw.Draw(clean)
    for box in boxes:
        draw.rectangle(box, fill="black")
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
            detect: Detector = vision_boxes) -> list[Finding]:
    """(image, reading of the same image) -> what would be painted, without painting it."""
    return plan(_checked(image, reading), reading, options, detect)


def redact(image: Image.Image, reading: Reading, options: Options = Options(),
           detect: Detector = vision_boxes) -> tuple[Image.Image, list[Finding]]:
    """(image, reading of the same image) -> (the image with the data painted over, what was found)."""
    image = _checked(image, reading)
    findings = plan(image, reading, options, detect)
    return paint(image, [finding.box for finding in findings], options.fill), findings
