"""Stage 1 where it goes by what a page is like: the levels of a faded page, and the size of small writing."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from typing import cast
from unittest import mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import Preprocess, load_config  # noqa: E402
from pipeline import dual_read_engine  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from pipeline.preprocess import prepare  # noqa: E402
from pipeline.preprocess.stages.borders import trim_borders  # noqa: E402
from pipeline.preprocess.stages.geometry import closer, line_height, slant, straighter  # noqa: E402
from pipeline.preprocess.stages.lighting import boost_contrast, full_range, normalize_illumination  # noqa: E402
from pipeline.preprocess.stages.perspective import unwarp_perspective  # noqa: E402
from pipeline.preprocess.stages.quality_gate import is_blank_page  # noqa: E402
from pipeline.regions import Regions  # noqa: E402

OPTIONS = Preprocess(max_side=4000, min_side=64, full_range=True, enlarge_below=12, enlarge_to=24, orientation=False,
                     deskew=False, deskew_max_angle=10, denoise="none", binarize="none")
LINE = (slice(200, 220), slice(150, 950))  # where the writing is


def page(paper, ink, grain=0.0):
    """A sheet with one line on it, in these levels, with noise of this standard deviation."""
    made = np.full((600, 1100, 3), paper, np.float32)
    made[LINE] = ink
    if grain:
        made += np.random.default_rng(0).normal(0, grain, made.shape)
    return np.clip(made, 0, 255).astype(np.uint8)


def aslant(found, degrees):
    """The lines as they are found on a page that is to be turned by this many degrees, counterclockwise, to stand
    straight: turned the other way round the middle of the page."""
    turn = cv2.getRotationMatrix2D((300, 200), -degrees, 1.0)
    return [(polygon @ turn[:, :2].T + turn[:, 2]).astype(np.float32) for polygon in found]


def lines(height, count=5):
    """Lines of this height, as the detector gives them: four corners each."""
    return [np.array([[10, top], [410, top], [410, top + height], [10, top + height]], np.float32)
            for top in range(10, 10 + 60 * count, 60)]


class FullRange(unittest.TestCase):
    def test_a_page_that_uses_the_range_is_returned_as_it_is(self):
        for made in (page(250, 20), page(120, 20), page(250, 150)):  # well over a third of the range between them
            self.assertIs(full_range(made), made)

    def test_a_faded_page_is_spread_over_the_whole_range(self):
        out = full_range(page(250, 215))
        self.assertEqual((out[0, 0].tolist(), out[210, 500].tolist()), ([255] * 3, [0] * 3))

    def test_a_dark_page_too(self):
        out = full_range(page(50, 10, grain=1.0))
        self.assertGreater(out[:150].mean(), 235)
        self.assertLess(out[LINE].mean(), 20)

    def test_every_channel_goes_by_the_same_table(self):
        made = page(250, 215)
        made[300:320, 150:950] = (250, 215, 215)  # a faded red line
        red, green, blue = full_range(made)[310, 500].tolist()
        self.assertEqual((red, green, blue), (255, 0, 0))

    def test_a_sheet_with_nothing_on_it_is_left_alone(self):
        for made in (page(250, 250), page(240, 240, grain=2.0), page(128, 128, grain=6.0)):
            self.assertIs(full_range(made), made)

    def test_a_few_specks_are_not_what_the_page_is_spread_between(self):
        made = page(250, 215)
        made[10:14, 10:14] = 0  # dust on the glass
        self.assertEqual(full_range(made)[210, 500].tolist(), [0] * 3)

    def test_an_image_of_a_pixel_or_two_is_left_alone(self):
        for shape in ((1, 1, 3), (1, 100, 3), (3, 3, 3)):
            made = np.full(shape, 200, np.uint8)
            self.assertIs(full_range(made), made)

    def test_the_shipped_settings_ask_for_it(self):
        self.assertTrue(load_config().preprocess.full_range)


class LineHeight(unittest.TestCase):
    def test_it_is_the_shorter_side_whichever_way_the_line_runs_and_whichever_corner_comes_first(self):
        self.assertEqual(line_height(lines(10)), 10)
        self.assertEqual(line_height([polygon[[1, 2, 3, 0]] for polygon in lines(10)]), 10)
        self.assertEqual(line_height([polygon[:, ::-1] for polygon in lines(10)]), 10)  # columns

    def test_the_median_line_decides(self):
        self.assertEqual(line_height(lines(40, 3) + lines(8, 2)), 40)  # small print under a text
        self.assertEqual(line_height(lines(40, 2) + lines(8, 3)), 8)
        self.assertEqual(line_height([]), 0)


class Closer(unittest.TestCase):
    """What is done about lines the detector saw too small: (the page that many times larger, looked at how large)."""

    def test_lines_that_were_seen_high_enough_are_left_as_they_are(self):
        for height in (12, 40, 0):  # 0: no line was found
            self.assertEqual(closer(height, 1.0, 600, OPTIONS), (1.0, None))
        self.assertEqual(closer(24, 0.5, 4000, OPTIONS), (1.0, None))  # seen at half the size, and 12 pixels still

    def test_a_page_that_was_seen_in_full_is_enlarged_until_they_are_as_high_as_asked(self):
        larger, look = closer(10, 1.0, 600, OPTIONS)
        self.assertAlmostEqual(larger, 2.4)
        self.assertEqual(look, 1.0)  # and the detector is to look at all of that, beyond what it takes at once too

    def test_never_more_than_three_times_nor_beyond_the_largest_page(self):
        self.assertEqual(closer(5, 1.0, 600, OPTIONS), (3.0, 1.0))
        self.assertEqual(closer(10, 1.0, 2000, OPTIONS), (2.0, 1.0))
        self.assertEqual(closer(10, 1.0, 3600, OPTIONS), (1.0, 1.0))  # a ninth more is not worth preparing it again
        smaller = Preprocess(**{**OPTIONS.__dict__, "max_side": 1536})
        self.assertEqual(closer(10, 1.0, 1024, smaller), (1.5, 1.0))

    def test_a_page_that_was_seen_reduced_is_first_looked_at_less_reduced(self):
        self.assertEqual(closer(30, 0.25, 4000, OPTIONS), (1.0, 0.75))  # three times closer, and not yet in full
        self.assertEqual(closer(20, 0.5, 4000, OPTIONS), (1.0, 1.0))  # in full, and no larger than the largest page
        self.assertEqual(closer(12, 0.5, 2000, OPTIONS), (1.5, 1.0))  # in full and half as large again: three times

    def test_0_turns_it_off(self):
        never = Preprocess(**{**OPTIONS.__dict__, "enlarge_below": 0})
        self.assertEqual(closer(6, 1.0, 600, never), (1.0, None))

    def test_what_is_found_on_the_enlarged_page_is_reported_where_it_is_on_the_original(self):
        image = np.full((300, 400, 3), 255, np.uint8)
        enlarged = prepare(image, OPTIONS, enlarge=2.5)
        self.assertEqual(enlarged.image.shape[:2], (750, 1000))
        np.testing.assert_allclose(enlarged.original_points(np.array([[250.0, 500.0]])), [[100, 200]], atol=1e-6)
        turned = prepare(image, OPTIONS, turn=90, enlarge=2.0)
        self.assertEqual(turned.image.shape[:2], (800, 600))
        self.assertLess(np.abs(turned.original_points(np.array([[0.0, 0.0]])) - [[399, 0]]).max(), 1)

    def test_a_page_already_made_smaller_is_not_enlarged_beyond_the_largest_page(self):
        image = np.full((1000, 5000, 3), 255, np.uint8)
        self.assertEqual(prepare(image, OPTIONS, enlarge=3.0).image.shape[:2], (800, 4000))


class Slant(unittest.TestCase):
    def test_it_is_what_the_lines_run_off_by_rows_and_columns_alike(self):
        for degrees in (-30, -4, 0, 4, 30):
            found = aslant(lines(10), degrees)
            self.assertAlmostEqual(slant(found), degrees, places=4)
            self.assertAlmostEqual(slant([polygon[[1, 2, 3, 0]] for polygon in found]), degrees, places=4)
            self.assertAlmostEqual(slant(aslant([polygon[:, ::-1] for polygon in lines(10)], degrees)), degrees, places=4)
        self.assertEqual(slant([]), 0)

    def test_the_longer_lines_decide(self):
        text, stray = aslant(lines(10, 3), 6), aslant(lines(10, 4), 40)
        self.assertAlmostEqual(slant(text + [polygon / 8 for polygon in stray]), 6, places=4)  # 50 pixels each

    def test_a_page_prepared_with_that_angle_has_its_lines_straight(self):
        image = np.full((400, 600, 3), 255, np.uint8)
        bar = aslant([np.array([[100, 190], [500, 190], [500, 210], [100, 210]], np.float32)], 20)[0]
        cv2.fillPoly(image, [np.round(bar).astype(np.int32)], (0, 0, 0))
        self.assertGreater(np.ptp(np.nonzero(image[:, :, 0] < 128)[0]), 140)  # it runs down the page
        straight = prepare(image, OPTIONS, angle=slant([bar]))
        self.assertLess(np.ptp(np.nonzero(straight.image[:, :, 0] < 128)[0]), 24)  # and is 20 pixels high again
        self.assertAlmostEqual(straight.angle, 20, places=4)
        middle = np.array([[straight.image.shape[1] / 2, straight.image.shape[0] / 2]])
        np.testing.assert_allclose(straight.original_points(middle), [[300, 200]], atol=1)

    def test_few_degrees_and_few_lines_are_left_alone(self):
        options = Preprocess(**{**OPTIONS.__dict__, "deskew": True})
        self.assertIsNone(straighter(aslant(lines(10), 2), 0.0, options))
        self.assertIsNone(straighter(aslant(lines(10, 2), 30), 0.0, options))  # a stray note is not a page
        self.assertAlmostEqual(cast(float, straighter(aslant(lines(10), 30), 0.0, options)), 30, places=4)
        self.assertAlmostEqual(cast(float, straighter(aslant(lines(10), -5), 9.0, options)), 4, places=4)  # what is left of it
        self.assertIsNone(straighter(aslant(lines(10), 30), 0.0, OPTIONS))  # deskew is off


class Engine(unittest.TestCase):
    """The engine looks at the page, and where its lines are small or aslant, prepares it again and looks again."""

    def prepared(self, height, options=OPTIONS, shape=(300, 400), degrees=0.0):
        """-> the page as it is read, how lines are looked for on it, and each look there was: (shape, how close)"""
        engine = DualReadEngine.__new__(DualReadEngine)
        looked = []

        def detector(image, look=None):
            looked.append((image.shape[:2], look))
            return aslant(lines(height), degrees)

        for name, value in (("detector", detector),
                            ("config", SimpleNamespace(preprocess=options, detector=SimpleNamespace(max_side=2048)))):
            setattr(engine, name, value)
        page, _, detect, found = engine.prepared(np.full((*shape, 3), 255, np.uint8), 0)
        self.assertEqual(len(found), len(lines(height)))
        return page, detect, looked

    def test_a_page_with_lines_of_ordinary_size_is_looked_at_once_and_left_as_it_is(self):
        prepared, _, looked = self.prepared(20)
        self.assertEqual((prepared.image.shape[:2], looked), ((300, 400), [((300, 400), None)]))

    def test_a_page_with_small_lines_is_prepared_again_enlarged_and_looked_at_again(self):
        prepared, _, looked = self.prepared(8)
        self.assertEqual(looked, [((300, 400), None), ((900, 1200), 1.0)])
        self.assertEqual(prepared.image.shape[:2], (900, 1200))
        np.testing.assert_allclose(prepared.original_points(np.array([[600.0, 300.0]])), [[200, 100]], atol=1e-6)

    def test_a_large_page_with_small_lines_is_looked_at_closer_as_it_is(self):
        prepared, _, looked = self.prepared(16, shape=(500, 4000))  # seen at about half its size: 8 pixels
        self.assertEqual((prepared.image.shape[:2], looked), ((500, 4000), [((500, 4000), None), ((500, 4000), 1.0)]))
        self.assertEqual(self.prepared(40, shape=(500, 4000))[2], [((500, 4000), None)])  # 20 pixels as it was seen

    def test_a_page_with_its_lines_aslant_is_prepared_again_turned(self):
        turning = Preprocess(**{**OPTIONS.__dict__, "deskew": True})
        prepared, _, looked = self.prepared(20, turning, degrees=20)
        self.assertAlmostEqual(prepared.angle, 20, places=4)
        self.assertGreater(min(prepared.image.shape[:2]), 400)  # all of the page is still on it
        self.assertEqual(looked, [((300, 400), None), (prepared.image.shape[:2], None)])
        prepared, _, looked = self.prepared(20, turning, degrees=2)
        self.assertEqual((prepared.angle, len(looked)), (0, 1))

    def test_small_and_aslant_it_is_prepared_once_more_with_both(self):
        turning = Preprocess(**{**OPTIONS.__dict__, "deskew": True})
        with mock.patch.object(dual_read_engine, "prepare", wraps=dual_read_engine.prepare) as asked:
            prepared, _, looked = self.prepared(8, turning, degrees=20)
        self.assertEqual((asked.call_count, [look for _, look in looked]), (2, [None, 1.0]))
        self.assertAlmostEqual(prepared.angle, 20, places=4)
        self.assertGreater(min(prepared.image.shape[:2]), 1200)

    def test_with_both_turned_off_the_page_is_looked_at_once(self):
        prepared, _, looked = self.prepared(8, Preprocess(**{**OPTIONS.__dict__, "enlarge_below": 0}))
        self.assertEqual((prepared.image.shape[:2], looked), ((300, 400), [((300, 400), None)]))

    def test_whoever_looks_at_the_page_again_looks_as_close(self):
        """The page without its stamps is looked at like the page with them."""
        _, detect, looked = self.prepared(16, shape=(500, 4000))
        detect(np.full((500, 4000, 3), 255, np.uint8))
        self.assertEqual(looked[-1], ((500, 4000), 1.0))

    def test_the_lines_found_while_preparing_are_the_ones_that_are_read(self):
        engine = DualReadEngine.__new__(DualReadEngine)
        page = prepare(np.full((300, 400, 3), 255, np.uint8), OPTIONS)
        found, given = lines(20), []

        def detect(image):
            raise AssertionError("the page has no stamp, so nobody looks again")

        def separate(image, polygons, again, roi=False):
            given.append((polygons, again))
            return image, polygons, [None] * len(polygons)

        for name, value in (("orientation", None), ("_run_up", lambda crops, vertical: [False] * len(crops))):
            setattr(engine, name, value)
        with mock.patch.object(engine, "prepared", return_value=(page, Regions(), detect, found)), \
                mock.patch.object(dual_read_engine.stamps, "separate", side_effect=separate):
            engine.segment(page.image)
        self.assertEqual(given, [(found, detect)])


class Illumination(unittest.TestCase):
    def test_clean_page_is_returned_unchanged(self):
        clean = page(248, 20)
        self.assertIs(normalize_illumination(clean), clean)

    def test_shadow_gradient_is_flattened(self):
        h, w = 400, 600
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        bg = 245.0 - 150.0 * (0.5 * (x / w) + 0.5 * (y / h))
        shadowed = np.repeat(bg[:, :, None], 3, axis=2)
        shadowed[180:200, 120:480] = 30.0  # dark text ink
        img = np.clip(shadowed, 0, 255).astype(np.uint8)
        out = normalize_illumination(img)
        self.assertIsNot(out, img)
        self.assertEqual(out.shape, img.shape)
        self.assertLess(out[:120, :, 0].std(), img[:120, :, 0].std() * 0.5)
        self.assertLess(out[185:195, 200:400, 0].mean(), 90.0)

    def test_unknown_illumination_raises(self):
        opts = Preprocess(**{**OPTIONS.__dict__, "illumination": "magic"})
        with self.assertRaises(ValueError):
            prepare(page(248, 20), opts)


class Perspective(unittest.TestCase):
    def test_borderless_clean_scan_is_identity(self):
        clean = page(248, 20)
        warped, homography = unwarp_perspective(clean)
        self.assertIs(warped, clean)
        np.testing.assert_allclose(homography, np.eye(3))

    def test_angled_document_is_unwarped_and_maps_back(self):
        canvas = np.full((600, 800, 3), 35, np.uint8)
        quad = np.array([[180, 90], [640, 120], [700, 510], [110, 490]], dtype=np.int32)
        cv2.fillPoly(canvas, [quad], (245, 245, 245))
        opts = Preprocess(**{**OPTIONS.__dict__, "perspective": "auto"})
        prepared = prepare(canvas, opts)
        self.assertGreater(prepared.image.shape[0], 300)
        self.assertGreater(prepared.image.shape[1], 350)
        h, w = prepared.image.shape[:2]
        dst_corners = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float64)
        mapped = prepared.original_points(dst_corners)
        # Allow a few pixels tolerance due to Canny edge dilation / approxPolyDP
        np.testing.assert_allclose(mapped, quad.astype(np.float64), atol=6.0)

    def test_unknown_perspective_raises(self):
        opts = Preprocess(**{**OPTIONS.__dict__, "perspective": "warp"})
        with self.assertRaises(ValueError):
            prepare(page(248, 20), opts)


class BorderTrim(unittest.TestCase):
    def test_clean_scan_is_identity(self):
        clean = page(248, 20)
        trimmed, shift = trim_borders(clean)
        self.assertIs(trimmed, clean)
        np.testing.assert_allclose(shift, np.eye(3))

    def test_black_scanner_border_is_cropped_and_maps_back(self):
        bordered = page(248, 20)
        bordered[:25, :] = 10
        bordered[-25:, :] = 10
        bordered[:, :25] = 10
        bordered[:, -25:] = 10
        opts = Preprocess(**{**OPTIONS.__dict__, "border_trim": "auto"})
        prepared = prepare(bordered, opts)
        self.assertEqual(prepared.image.shape[:2], (550, 1050))
        np.testing.assert_allclose(
            prepared.original_points(np.array([[0.0, 0.0]])),
            [[25.0, 25.0]],
            atol=1e-6,
        )

    def test_dark_mode_page_is_left_alone(self):
        dark = page(40, 220)
        trimmed, shift = trim_borders(dark)
        self.assertIs(trimmed, dark)
        np.testing.assert_allclose(shift, np.eye(3))

    def test_unknown_border_trim_raises(self):
        opts = Preprocess(**{**OPTIONS.__dict__, "border_trim": "crop"})
        with self.assertRaises(ValueError):
            prepare(page(248, 20), opts)


class ContrastBoost(unittest.TestCase):
    def test_crisp_scan_is_left_alone(self):
        crisp = page(248, 20)
        self.assertIs(boost_contrast(crisp), crisp)

    def test_faint_scan_gains_contrast(self):
        faint = page(220, 140)
        before_gray = cv2.cvtColor(faint, cv2.COLOR_RGB2GRAY)
        out = boost_contrast(faint)
        after_gray = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
        self.assertIsNot(out, faint)
        self.assertEqual(out.shape, faint.shape)
        self.assertEqual(out.dtype, np.uint8)
        before_spread = float(np.percentile(before_gray, 99) - np.percentile(before_gray, 1))
        after_spread = float(np.percentile(after_gray, 99) - np.percentile(after_gray, 1))
        self.assertGreater(after_spread, before_spread)

    def test_blank_sheet_is_left_alone(self):
        blank = page(240, 240, grain=2.0)
        self.assertIs(boost_contrast(blank), blank)

    def test_unknown_contrast_boost_raises(self):
        opts = Preprocess(**{**OPTIONS.__dict__, "contrast_boost": "ultra"})
        with self.assertRaises(ValueError):
            prepare(page(248, 20), opts)


class BlankPageAndTelemetry(unittest.TestCase):
    def test_blank_white_page_is_detected(self):
        blank = np.full((600, 400, 3), 252, dtype=np.uint8)
        self.assertTrue(is_blank_page(blank))

    def test_text_page_and_dark_page_are_not_blank(self):
        self.assertFalse(is_blank_page(page(248, 20)))
        self.assertFalse(is_blank_page(page(40, 220)))

    def test_prepared_page_records_applied_stages(self):
        bordered = page(248, 20)
        bordered[:20, :] = 10
        bordered[-20:, :] = 10
        opts = Preprocess(**{**OPTIONS.__dict__, "border_trim": "auto", "illumination": "auto"})
        prepared = prepare(bordered, opts)
        self.assertIn("border_trim", prepared.applied)
        self.assertNotIn("illumination", prepared.applied)
        clean = prepare(page(248, 20), opts)
        self.assertEqual(clean.applied, ())


if __name__ == "__main__":
    unittest.main()
