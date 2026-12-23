"""Stage 0: whatever an image file holds, as the page the pipeline reads: upright, RGB, 8 bits, on paper.

Pillow's own `convert("RGB")` is not enough for two kinds of file that scanners and screens write. It drops
transparency and shows what was stored under it, which is black as a rule: writing on a transparent ground comes
out black on black. And it cuts 16 bits off at 255, which leaves a blank white page.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps

OPAQUE = 128  # of 255: a pixel that shows more of itself than of what lies under it
LIGHT = 128  # of 255: lighter writing than this needs a dark ground to be seen
SMALL = 256  # the longer side of the copy that the ground is chosen on


def _ground(image: Image.Image) -> int:
    """The grey to lay a picture with transparency on: white paper, or black when the ground is the transparency
    itself and what is written on it is light (a logo made for a dark page)."""
    shrink = max(1, max(image.size) // SMALL)
    small = image.reduce(shrink) if shrink > 1 else image
    alpha = np.asarray(small.getchannel("A"))
    shown = alpha >= OPAQUE
    if not shown.any() or 2 * np.count_nonzero(shown) > shown.size:  # transparent corners or margins: paper around it
        return 255
    return 0 if float(np.asarray(small.convert("L"))[shown].mean()) > LIGHT else 255


def _on_paper(image: Image.Image) -> Image.Image:
    """An image with an alpha channel -> RGB, laid on a ground that its writing shows on."""
    alpha = image.getchannel("A")
    if alpha.getextrema()[0] == 255:  # an alpha channel with nothing in it, as most screenshots have
        return image.convert("RGB")
    page = Image.new("RGB", image.size, (_ground(image),) * 3)
    page.paste(image.convert("RGB"), mask=alpha)
    return page


def _eight_bits(image: Image.Image) -> Image.Image:
    """Grey levels of more than 8 bits, or as floating point -> 8 bits. The levels a file uses decide: 12 bits in a
    16 bit file are common, and cutting 8 bits off them would leave a page nearly black."""
    levels = np.asarray(image)
    if image.mode == "F":
        levels = np.nan_to_num(levels, nan=0.0, posinf=0.0, neginf=0.0)
        highest = float(levels.max(initial=0.0))
        if highest <= 1.0:  # from 0 to 1
            return Image.fromarray(np.clip(np.rint(levels * 255), 0, 255).astype(np.uint8))
        levels = np.clip(levels, 0, 2.0 ** 31 - 1).astype(np.int32)
    # the smallest whole number of bits that holds the lightest level; a level below 0 is black
    bits = max(8, int(levels.max(initial=0)).bit_length())
    return Image.fromarray((np.clip(levels, 0, None) >> (bits - 8)).astype(np.uint8))


def to_rgb(image: Image.Image) -> Image.Image:
    """An opened image -> an RGB image of 8 bits, turned as its EXIF tag says.

    Transparency is laid on paper, levels beyond 8 bits are brought down to 8, and every other mode (palette, CMYK,
    1 bit, grey) is what Pillow makes of it."""
    image = ImageOps.exif_transpose(image)
    if image.mode in ("P", "L", "RGB") and "transparency" in image.info:  # a colour that stands for "nothing here"
        image = image.convert("RGBA")
    if image.mode in ("RGBa", "La"):  # colours multiplied by their alpha
        image = image.convert("RGBA" if image.mode == "RGBa" else "LA")
    if image.mode in ("RGBA", "LA", "PA"):
        return _on_paper(image if image.mode != "PA" else image.convert("RGBA"))
    if image.mode == "F" or image.mode.startswith("I"):  # I, I;16, I;16L, I;16B, I;16N
        image = _eight_bits(image)
    return image.convert("RGB")
