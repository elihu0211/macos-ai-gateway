"""Stage 0: what the pipeline is given of each kind of image file. Writing has to stay apart from its ground."""
import io
import pathlib
import sys
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline.pixels import to_rgb  # noqa: E402

SIZE = (120, 40)  # width and height
STROKE = np.zeros(SIZE[::-1], bool)  # where the writing is
for left in range(20, 100, 16):
    STROKE[10:30, left:left + 8] = True
INK, PAPER = (20, 24), (2, 2)  # a pixel of the writing, and one of the ground


def stored(image, format="PNG", **options):
    """The image as a file of this format holds it."""
    out = io.BytesIO()
    image.save(out, format, **options)
    return Image.open(io.BytesIO(out.getvalue()))


def grey(ink, paper, dtype: type = np.uint8):
    return Image.fromarray(np.where(STROKE, ink, paper).astype(dtype))


def with_alpha(colour, shown):
    """One colour everywhere; only where `shown` is it to be seen."""
    image = Image.new("RGB", SIZE, colour)
    image.putalpha(Image.fromarray(np.where(shown, 255, 0).astype(np.uint8)))
    return image


class Pixels(unittest.TestCase):
    def levels(self, image):
        """-> (the level of the writing, the level of its ground) of what the pipeline gets"""
        page = to_rgb(image)
        self.assertEqual(page.mode, "RGB")
        pixels = np.asarray(page)
        self.assertEqual(pixels.dtype, np.uint8)
        return int(pixels[INK].mean()), int(pixels[PAPER].mean())

    def test_writing_on_a_transparent_ground_is_laid_on_paper(self):
        black = with_alpha((0, 0, 0), STROKE)
        self.assertEqual(self.levels(stored(black)), (0, 255))
        self.assertEqual(self.levels(stored(black, "WEBP", lossless=True)), (0, 255))
        self.assertEqual(self.levels(stored(black.convert("LA"))), (0, 255))

    def test_light_writing_on_a_transparent_ground_is_laid_on_black(self):
        self.assertEqual(self.levels(stored(with_alpha((255, 255, 255), STROKE))), (255, 0))

    def test_a_page_with_transparent_corners_stays_as_it_is(self):
        corners = np.ones(STROKE.shape, bool)
        corners[:4, :4] = False
        page = grey(250, 10).convert("RGB")
        page.putalpha(with_alpha((0, 0, 0), corners).getchannel("A"))
        pixels = np.asarray(to_rgb(stored(page)))
        self.assertEqual((int(pixels[INK].mean()), int(pixels[20, 2].mean())), (250, 10))
        self.assertEqual(int(pixels[0, 0].mean()), 255)  # dark page or not, a corner cut away is paper

    def test_an_alpha_channel_with_nothing_in_it_changes_nothing(self):
        page = grey(0, 255).convert("RGBA")
        self.assertEqual(self.levels(stored(page)), (0, 255))

    def test_a_transparent_colour_of_a_palette_is_paper(self):
        palette = Image.new("P", SIZE, 0)
        palette.putpalette([0, 0, 0, 0, 0, 0, 255, 255, 255])
        palette.paste(1, mask=Image.fromarray(np.where(STROKE, 255, 0).astype(np.uint8)))
        self.assertEqual(self.levels(stored(palette, transparency=0)), (0, 255))

    def test_a_colour_that_stands_for_transparency_is_paper_too(self):
        """Grey and RGB files can name one colour as transparent; here it is nearly the black of the writing."""
        ground = grey(0, 7)
        self.assertEqual(self.levels(stored(ground, transparency=7)), (0, 255))
        self.assertEqual(self.levels(stored(ground.convert("RGB"), transparency=(7, 7, 7))), (0, 255))

    def test_sixteen_bits_are_brought_down_to_eight(self):
        for format in ("PNG", "TIFF"):
            self.assertEqual(self.levels(stored(grey(3000, 60000, np.uint16), format)), (11, 234), format)
        self.assertEqual(self.levels(stored(grey(3000, 60000, np.int32), "TIFF")), (11, 234))

    def test_the_bits_a_file_uses_decide_and_not_those_it_has_room_for(self):
        self.assertEqual(self.levels(stored(grey(3000 >> 4, 60000 >> 4, np.uint16))), (11, 234))  # 12 bits of 16

    def test_floating_point_levels_are_read_as_0_to_1_or_as_whole_levels(self):
        self.assertEqual(self.levels(stored(grey(0.05, 0.9, np.float32), "TIFF")), (13, 230))
        self.assertEqual(self.levels(stored(grey(3000, 60000, np.float32), "TIFF")), (11, 234))

    def test_the_modes_pillow_converts_well_are_left_to_it(self):
        page = grey(0, 255)
        self.assertEqual(self.levels(stored(page.convert("RGB").convert("CMYK"), "JPEG", quality=95)), (0, 255))
        self.assertEqual(self.levels(stored(page.convert("1"))), (0, 255))
        self.assertEqual(self.levels(stored(page)), (0, 255))

    def test_a_photo_is_turned_as_its_exif_tag_says(self):
        photo = grey(0, 255).convert("RGB")
        exif = photo.getexif()
        exif[0x0112] = 6  # the camera was held on its side
        self.assertEqual(to_rgb(stored(photo, "JPEG", exif=exif)).size, STROKE.shape)


if __name__ == "__main__":
    unittest.main()
