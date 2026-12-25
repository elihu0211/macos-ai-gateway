"""What a page is like to read from: each defect is found by its own measure, and by no other."""
import pathlib
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import quality  # noqa: E402

ROWS = [(100 + 90 * row, 140 + 90 * row) for row in range(8)]  # top and bottom of each line: 40 pixels high


def page(paper=245, ink=20, size=(900, 1400)):
    """A sheet with eight lines of strokes on it, and the lines as a reader reports them."""
    pixels = np.full((*size, 3), paper, np.uint8)
    lines = []
    for top, bottom in ROWS:
        for left in range(200, 1200, 20):
            pixels[top:bottom, left:left + 8] = ink
            pixels[top + 16:top + 24, left:left + 20] = ink  # a stroke across, so that edges run both ways
        lines.append({"bbox": [200, top, 1200, bottom]})
    return pixels, lines


def measure(pixels, lines, engine="pp-ocr", spread=True) -> dict:
    """The quality of a page that has one."""
    found = quality.measure(pixels, lines, engine, spread)
    assert found is not None
    return found


def smaller(pixels, lines, factor):
    height, width = pixels.shape[:2]
    made = cv2.resize(pixels, (round(width * factor), round(height * factor)), interpolation=cv2.INTER_AREA)
    return made, [{"bbox": [round(v * factor) for v in line["bbox"]]} for line in lines]


class Quality(unittest.TestCase):
    def test_a_clean_page_has_no_defect(self):
        found = measure(*page())
        self.assertEqual((found["score"], found["defects"]), (1.0, []))
        self.assertEqual((found["text_height"], found["blur"], found["cut_off"]), (40.0, 0.0, 0.0))
        self.assertAlmostEqual(found["contrast"], 225 / 255, places=2)
        self.assertAlmostEqual(found["brightness"], 245 / 255, places=2)
        self.assertLess(found["noise"], 0.01)

    def test_small_writing(self):
        found = measure(*smaller(*page(), 0.15))
        self.assertEqual(found["text_height"], 6.0)
        self.assertEqual(found["defects"], ["text_too_small"])
        self.assertEqual(found["score"], 0.0)
        lines = page()[1]
        for height, defects in ((12, []), (11, []), (10, ["text_too_small"])):  # of the boxes; the pixels stay
            boxes = [{"bbox": [left, top, right, top + height]}
                     for left, top, right, _ in (line["bbox"] for line in lines)]
            self.assertEqual(measure(page()[0], boxes)["defects"], defects, height)

    def test_writing_of_half_the_size_is_still_sharp(self):
        """Small is not blurred: an edge cannot take less than the pixels it lies between."""
        found = measure(*smaller(*page(), 0.5))
        self.assertEqual((found["defects"], found["text_height"]), ([], 20.0))
        self.assertLess(found["blur"], 0.02)

    def test_a_blurred_page(self):
        pixels, lines = page()
        sharp = measure(pixels, lines)["blur"]
        blurs = [measure(cv2.GaussianBlur(pixels, (0, 0), sigma), lines)["blur"] for sigma in (2, 4, 6)]
        self.assertEqual(sorted(blurs), blurs)
        self.assertLess(sharp, blurs[0])
        found = measure(cv2.GaussianBlur(pixels, (0, 0), 6), lines)
        self.assertIn("blurry", found["defects"])
        self.assertLess(found["score"], 0.5)

    def test_a_faded_page_is_faint_and_one_without_light_is_dark(self):
        faded = measure(*page(paper=250, ink=244))
        self.assertEqual((faded["defects"], faded["score"]), (["faint"], 0.0))
        self.assertAlmostEqual(faded["contrast"], 6 / 255, places=2)
        unlit = measure(*page(paper=14, ink=8))
        self.assertEqual((unlit["defects"], unlit["score"]), (["dark"], 0.0))
        self.assertAlmostEqual(unlit["brightness"], 14 / 255, places=2)

    def test_a_page_is_graded_for_the_engine_that_reads_it(self):
        """Apple Vision draws its boxes higher around the same writing, and needs larger writing to read it."""
        pixels, lines = page()
        boxes = [{"bbox": [left, top, right, top + 17]} for left, top, right, _ in (line["bbox"] for line in lines)]
        ours, theirs = measure(pixels, boxes), measure(pixels, boxes, "apple-vision")
        self.assertEqual((ours["defects"], theirs["defects"]), ([], ["text_too_small"]))
        for name in quality.DEFECTS:  # the measures are the same; what they are held against is not
            self.assertEqual(ours[name], theirs[name], name)
        soft = cv2.GaussianBlur(pixels, (0, 0), 3)  # blurred by 3 pixels, with lines 40 high
        self.assertEqual((measure(soft, lines)["defects"], measure(soft, lines, "apple-vision")["defects"]),
                         ([], ["blurry"]))

    def test_every_engine_has_a_limit_for_every_measure(self):
        for engine, limits in quality.LIMITS.items():
            self.assertEqual(set(limits), set(quality.DEFECTS), engine)
        self.assertEqual(set(quality.AS_IT_CAME), set(quality.LIMITS))

    def test_a_faded_page_that_is_read_as_it_came_is_faint_much_sooner(self):
        """With preprocess.full_range off, a fifth of the range between paper and writing is no longer enough."""
        pixels, lines = page(paper=250, ink=205)
        self.assertEqual(measure(pixels, lines)["defects"], [])
        self.assertEqual(measure(pixels, lines, spread=False)["defects"], ["faint"])
        self.assertEqual(measure(pixels, lines, "apple-vision", spread=False)["defects"], [])  # it bears more
        clear = page(paper=250, ink=150)
        self.assertEqual(measure(*clear, spread=False)["defects"], [])

    def test_a_page_that_is_spread_out_before_it_is_read_is_no_defect(self):
        """A fifth of the range between paper and writing is read as well as all of it (pipeline.preprocess.stages.lighting.full_range)."""
        for paper, ink in ((250, 200), (60, 10)):
            found = measure(*page(paper=paper, ink=ink))
            self.assertEqual((found["defects"], found["score"]), ([], 1.0), paper)

    def test_a_dark_page_with_enough_contrast_is_no_defect(self):
        found = measure(*page(paper=110, ink=10))
        self.assertEqual((found["defects"], found["score"]), ([], 1.0))
        self.assertLess(found["brightness"], quality.DARK)

    def test_light_writing_on_a_dark_ground_is_not_dark(self):
        found = measure(*page(paper=15, ink=240))
        self.assertEqual(found["defects"], [])
        self.assertAlmostEqual(found["brightness"], 240 / 255, places=2)

    def test_noise_is_measured_against_the_contrast(self):
        pixels, lines = page(paper=200, ink=150)
        grain = np.random.default_rng(0).normal(0, 20, pixels.shape)
        found = measure(np.clip(pixels + grain, 0, 255).astype(np.uint8), lines)
        self.assertGreater(found["noise"], 0.25)  # 20 levels of noise on 50 of contrast, which the noise widens
        self.assertEqual(found["defects"], ["noisy"])
        same_grain_more_contrast = np.clip(page(paper=235)[0] + grain, 0, 255).astype(np.uint8)
        found = measure(same_grain_more_contrast, lines)
        self.assertLess(found["noise"], 0.12)
        self.assertEqual(found["defects"], [])

    def test_small_writing_bears_less_noise(self):
        pixels, lines = page(paper=235)
        grain = np.random.default_rng(0).normal(0, 50, pixels.shape)
        noisy = np.clip(pixels + grain, 0, 255).astype(np.uint8)
        large = measure(noisy, lines)
        half = [{"bbox": [left, top, right, top + 20]} for left, top, right, _ in (line["bbox"] for line in lines)]
        small = measure(noisy, half)  # the same pixels, taken for lines half as high
        self.assertEqual((large["defects"], small["defects"]), ([], ["noisy"]))
        self.assertAlmostEqual(large["noise"], small["noise"], delta=0.03)

    def test_a_line_that_runs_out_of_the_image_is_cut_off(self):
        pixels, lines = page()
        cut = pixels[:, :700]  # the right half of every line is missing
        boxes = [{"bbox": [200, top, 700, bottom]} for top, bottom in ROWS]
        found = measure(np.ascontiguousarray(cut), boxes)
        self.assertEqual((found["cut_off"], found["defects"]), (1.0, ["text_cut_off"]))
        margin = [{"bbox": [200, top, 1400, bottom]} for top, bottom in ROWS]  # a box up to the edge, the writing not
        self.assertEqual(measure(pixels, margin)["cut_off"], 0.0)

    def test_the_worst_measure_is_the_score(self):
        pixels, lines = smaller(*page(paper=250, ink=244), 0.15)
        found = measure(pixels, lines)
        self.assertEqual((found["score"], sorted(found["defects"])), (0.0, ["faint", "text_too_small"]))

    def test_a_polygon_gives_the_height_of_a_slanted_line(self):
        pixels, _ = page()
        slanted = [{"bbox": [200, 100, 1200, 400], "polygon": [[200, 100], [1200, 360], [1190, 400], [190, 140]]}]
        self.assertAlmostEqual(measure(pixels, slanted)["text_height"], 41.2, delta=0.2)

    def test_a_page_with_many_lines_is_measured_on_some_of_them(self):
        pixels, lines = page()
        self.assertEqual(measure(pixels, lines * 40)["score"], 1.0)


class WithoutLines(unittest.TestCase):
    def test_a_sheet_with_nothing_on_it_has_no_quality(self):
        grain = np.random.default_rng(0).normal(0, 2, (600, 800, 3))
        for sheet in (np.full((600, 800, 3), 250, np.uint8), np.clip(240 + grain, 0, 255).astype(np.uint8),
                      np.full((600, 800, 3), 90, np.uint8)):
            self.assertIsNone(quality.measure(sheet, []))

    def test_a_sheet_too_dark_for_anything_to_stand_out_on_it_is_dark(self):
        grain = np.random.default_rng(0).normal(0, 1, (600, 800, 3))
        for sheet in (np.zeros((600, 800, 3), np.uint8), np.clip(9 + grain, 0, 255).astype(np.uint8)):
            found = measure(sheet, [])
            self.assertEqual((found["defects"], found["score"]), (["dark"], 0.0))

    def test_writing_too_faint_to_find_is_still_seen_on_the_page_as_a_whole(self):
        pixels, _ = page(paper=250, ink=239)
        found = measure(pixels, [])
        self.assertEqual((found["defects"], found["text_height"], found["blur"], found["cut_off"]),
                         (["faint"], None, None, None))
        self.assertAlmostEqual(found["contrast"], 11 / 255, places=2)
        dark = measure(*page(paper=20, ink=9)[:1], [])
        self.assertEqual(dark["defects"], ["dark"])

    def test_a_picture_without_writing_has_no_defect(self):
        pixels, _ = page()
        self.assertEqual(measure(pixels, [])["defects"], [])

    def test_a_box_too_small_to_measure_is_no_line(self):
        self.assertIsNone(quality.measure(np.full((600, 800, 3), 250, np.uint8), [{"bbox": [10, 10, 12, 12]}]))


if __name__ == "__main__":
    unittest.main()
