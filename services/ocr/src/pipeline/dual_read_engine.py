"""Stage 3 and the main line: prepare, detect, read every line twice in parallel, arbitrate, and send
only the disputed lines to a third reader.

One engine lives in each worker process. The two CTC readers run on the CPU. With `coreml` enabled (on by default)
detection, reader A and reader B (MPS BF16) run on the GPU for its shapes, in the service's inference process.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from functools import partial

import numpy as np

from config import Config
from pipeline import stamps
from pipeline.arbiter import (REVIEW, Arbitrator, apply_third_readings, covered, finalise, for_decoder,
                              load_common_characters)
from pipeline.chars import attach
from pipeline.detector import TextDetector, crop_line, is_blank, is_vertical, reduction
from pipeline.direction import set_right
from pipeline.layout import page_order
from pipeline.orientation import Orientation
from pipeline.preprocess import PageContext, PreparedPage, prepare
from pipeline.preprocess.stages.geometry import closer, line_height, quarter_turn, straighter
from pipeline.regions import Regions
from pipeline.reread import reread
from recognizers.base import LineRead, ReadOptions
from recognizers.ppocr_v6_reader import PPOCRv6Reader

# A tall line is read as a column, from the top down, unless PP-OCRv6 is this sure of it as a line that runs up the page
# and surer by this much than of the column. A piece this many times as long as it is wide is enough to tell
UPWARD, UPWARD_LEAD, UPWARD_PIECE = 0.75, 0.25, 10

# crops -> the decoder's text for each, "" where it has none
ThirdReader = Callable[[list[np.ndarray]], list[str]]
# a page, or a part of one -> the lines found on it
Detect = Callable[[np.ndarray], list[np.ndarray]]


@dataclass
class Segmented:
    page: PreparedPage
    turn: int  # degrees the page was turned counterclockwise to stand upright
    regions: Regions  # the sheets and notes that lie on the page
    plain: tuple[np.ndarray, np.ndarray]  # the page, and the page without what lies on it
    lifted: tuple[np.ndarray, np.ndarray]  # the same two without the ink of the red stamps
    polygons: list[np.ndarray] = field(default_factory=list)
    crops: list[np.ndarray] = field(default_factory=list)
    vertical: list[bool] = field(default_factory=list)
    stamped: list[stamps.Part | None] = field(default_factory=list)  # what a stamp is to each line
    upward: list[bool] = field(default_factory=list)  # lies on its side, runs up; the polygon starts at the first character

    def add(self, polygon: np.ndarray, part: stamps.Part | None) -> None:
        """A line, unless nothing is written in it. Under a stamp it is cut from the page without the red ink."""
        whole, lowest = self.lifted if part == "over" else self.plain
        # a line that is cut off must not take in the edge of what covers it
        above = self.regions and self.regions.place(polygon) != (1, None)
        crop = crop_line(whole if above else lowest, polygon)
        if not is_blank(crop):
            self.polygons.append(polygon)
            self.crops.append(crop)
            self.vertical.append(is_vertical(crop))
            self.stamped.append(part)
            self.upward.append(False)

    def only(self, places: list[int]) -> Segmented:
        """The same page with these lines alone."""
        return replace(self, **{name: [getattr(self, name)[at] for at in places] for name in LINES})

    def with_lines(self, other: Segmented) -> Segmented:
        return replace(self, **{name: getattr(self, name) + getattr(other, name) for name in LINES})


LINES = ("polygons", "crops", "vertical", "stamped", "upward")


class DualReadEngine:
    def __init__(self, config: Config, third_reader: ThirdReader | None = None):
        self.third_reader = third_reader
        self.config = config
        recognizer = config.recognizer
        ppocr = config.models.ppocr
        self.detector = TextDetector(ppocr / "det", config.detector, config.cpu.det_threads, config.coreml)
        self.reader_a = PPOCRv6Reader(ppocr / "rec", config.cpu.reader_a_threads, recognizer.a_height,
                                      recognizer.a_max_ratio, recognizer.a_batch, recognizer.traditional_only, config.coreml)
        folder = config.models.orientation
        wanted = config.preprocess.orientation and (folder / "inference.onnx").is_file()
        self.orientation = Orientation(folder, config.cpu.det_threads, self.detector) if wanted else None
        self.arbitrate = Arbitrator(config.arbiter, load_common_characters(config.models.common_chars))
        self.parallel = ThreadPoolExecutor(1, thread_name_prefix="reader-a")
        self._reader_b = None

    @property
    def reader_b(self):
        """Loaded on first use: processes that only run PP-OCRv6 never import PyTorch."""
        if self._reader_b is None:
            from recognizers.sikadeer_flash_reader import SikaDeerFlashReader

            recognizer = self.config.recognizer
            self._reader_b = SikaDeerFlashReader(self.config.models.sikadeer, self.config.cpu.reader_b_threads,
                                                 recognizer.b_backend, recognizer.b_height, recognizer.b_max_ratio,
                                                 recognizer.b_batch, recognizer.traditional_only, self.config.coreml,
                                                 self.config.models.sikadeer_full)
        return self._reader_b

    def versions(self) -> dict[str, str | None]:
        """The weights every reading of this engine goes through, for the result of a page."""
        found = {"pp_ocrv6_det": self.detector.version, "pp_ocrv6_rec": self.reader_a.version}
        if self.orientation:
            found["orientation"] = self.orientation.version
        return found

    @staticmethod
    def _rotate_prepared(page: PreparedPage, turn: int) -> PreparedPage:
        """Rotate an already-prepared page by a quarter turn while preserving exact inverse mapping."""
        if not turn:
            return page
        k = turn // 90
        height, width = page.image.shape[:2]
        q = quarter_turn(turn, width, height)
        rotated = np.ascontiguousarray(np.rot90(page.image, k))
        to_original = page.to_original @ np.linalg.inv(q)
        base = page.base
        if base is not None:
            bh, bw = base.image.shape[:2]
            qb = quarter_turn(turn, bw, bh)
            base = PageContext(
                image=np.ascontiguousarray(np.rot90(base.image, k)),
                matrix=qb @ base.matrix,
                angle=base.angle,
                applied=base.applied,
                timings_ms=(),
                requested_angle=None,
            )
        return PreparedPage(
            image=rotated,
            to_original=to_original,
            angle=page.angle,
            applied=page.applied,
            timings_ms=page.timings_ms,
            base=base,
        )

    def prepared(
        self,
        image: np.ndarray,
        turn: int,
        *,
        _page: PreparedPage | None = None,
    ) -> tuple[PreparedPage, Regions, Detect, list[np.ndarray]]:
        """The page as it is read, the sheets and notes that lie on it, how lines are looked for on it, and the lines
        that were found.

        The lines tell what the page still lacks: where they run aslant, it is prepared again turned by that; where
        the detector saw them too small to be read well, it is to look closer, and a page it already saw in full is
        enlarged. Only such a page is looked at a second time."""
        options = self.config.preprocess
        page = _page if _page is not None else prepare(image, options, turn)
        regions, detector = Regions.of(page.image), self.detector
        lines = regions.detect(page.image, detector)
        if options.enlarge_below or options.deskew:
            seen = reduction(page.image.shape, self.config.detector.max_side)
            larger, look = closer(line_height(lines), seen, max(page.image.shape[:2]), options)
            angle = straighter(lines, page.angle, options)
            if larger > 1 or angle is not None:
                page = prepare(image, options, turn, larger, angle, _base=page.base)
                regions = Regions.of(page.image)
            if look is not None:
                detector = partial(self.detector, look=look)
            if larger > 1 or angle is not None or look is not None:
                lines = regions.detect(page.image, detector)
        return page, regions, partial(regions.detect, detector=detector), lines

    def segment(self, image: np.ndarray) -> Segmented:
        """RGB page -> straightened line crops; boxes with nothing written in them are dropped. The lines under a
        stamp are cut from the page without its ink, and a line that lies on its side is turned upright here."""
        if self.orientation:
            base_page = prepare(image, self.config.preprocess, 0)
            turn = self.orientation.page_turn(base_page.image)
            oriented_page = self._rotate_prepared(base_page, turn)
            page, regions, detect, lines = self.prepared(image, turn, _page=oriented_page)
        else:
            turn = 0
            page, regions, detect, lines = self.prepared(image, 0)
        lifted, *found = stamps.separate(page.image, lines, detect, roi=not regions)
        segmented = Segmented(page, turn, regions, (page.image, regions.lowest(page.image)), (lifted, regions.lowest(lifted)))
        for polygon, part in zip(*found):
            segmented.add(polygon, part)
        segmented.upward = self._run_up(segmented.crops, segmented.vertical)
        for at in np.flatnonzero(segmented.upward):
            # its bottom left corner is the top left one of the text: every reader gets the line as it is read
            segmented.polygons[at] = np.roll(segmented.polygons[at], 1, axis=0)
            segmented.crops[at] = np.ascontiguousarray(np.rot90(segmented.crops[at], 3))
            segmented.vertical[at] = False
        return segmented

    def _set_right(self, segmented: Segmented, reads: list[LineRead], banned: str) -> tuple[Segmented, list[LineRead], list[int]]:
        """Lines that run across the words are cut again along them. -> the lines, reader A's readings of them and
        which of the lines before are left; the new ones follow those. Every sheet and note is looked at alone, so that
        no line is put together from two of them, and without the lines that run up the page."""
        papers: dict[tuple[int, int | None], list[int]] = {}
        for at, polygon in enumerate(segmented.polygons):
            if not segmented.upward[at]:
                papers.setdefault(segmented.regions.place(polygon), []).append(at)
        dropped: set[int] = set()
        new = segmented.only([])
        for lines in papers.values():
            turned = set_right([segmented.polygons[at] for at in lines], [segmented.vertical[at] for at in lines],
                               [reads[at] for at in lines])
            gone = {lines[at] for at in turned.dropped}
            stamped = any(segmented.stamped[at] == "over" for at in gone)
            for polygon in turned.polygons:
                new.add(polygon, "over" if stamped else None)
            dropped |= gone
        kept = [at for at in range(len(reads)) if at not in dropped]
        if not dropped:
            return segmented, reads, kept
        return segmented.only(kept).with_lines(new), [reads[at] for at in kept] + self._read_a(new, banned), kept

    def _run_up(self, crops: list[np.ndarray], vertical: list[bool]) -> list[bool]:
        """Which tall lines are text that lies on its side and runs up the page, as on a note stuck to the margin."""
        upward = [False] * len(crops)
        tall = [at for at, column in enumerate(vertical) if column]
        if not tall:
            return upward
        pieces = [crops[at][:UPWARD_PIECE * crops[at].shape[1]] for at in tall]
        down = self.reader_a.read([np.rot90(piece) for piece in pieces])
        up = self.reader_a.read([np.rot90(piece, 3) for piece in pieces])
        for at, column, line in zip(tall, down, up):
            sure, other = (float(np.mean(read.confidences)) if read.confidences else 0.0 for read in (line, column))
            # one character says little, and a dot or a dash reads the same either way
            upward[at] = sum(map(str.isalnum, line.text)) > 1 and sure >= UPWARD and sure - other >= UPWARD_LEAD
        return upward

    def _read_a(self, segmented: Segmented, banned: str = "") -> list[LineRead]:
        # PP-OCRv6 reads left to right only, so a column is turned on its side
        crops = [np.rot90(c) if v else c for c, v in zip(segmented.crops, segmented.vertical)]
        under_stamp = [at for at, part in enumerate(segmented.stamped) if part == "over"]
        return reread(crops, self.reader_a.read(crops, banned), under_stamp, lambda again: self.reader_a.read(again, banned))

    @staticmethod
    def _place(segmented: Segmented, index: int, line: dict) -> dict:
        polygon = segmented.polygons[index]
        low, high = polygon.min(0), polygon.max(0)
        line["bbox"] = [float(low[0]), float(low[1]), float(high[0]), float(high[1])]
        line["polygon"] = polygon
        line["vertical"] = segmented.vertical[index]
        if segmented.stamped[index]:
            line["stamp"] = segmented.stamped[index]
        if segmented.upward[index]:
            line["upward"] = True
        if segmented.regions:
            sheet, note = segmented.regions.place(polygon)
            if segmented.regions.upper:
                line["sheet"] = sheet
            if note:
                line["note"] = note
            if segmented.regions.cut_off(polygon):
                line["cut_off"] = True
        return line

    @staticmethod
    def _parts(segmented: Segmented, shape: tuple[int, ...]) -> dict[str, list[dict]]:
        """Where the sheets on top and the notes lie on the original image; nothing for a page without them."""
        def points(polygon: np.ndarray) -> list[list[int]]:
            original = np.clip(segmented.page.original_points(polygon), 0, np.array([shape[1], shape[0]]))
            return [[round(float(x)), round(float(y))] for x, y in original]

        upper, notes = segmented.regions.upper, segmented.regions.notes
        return {**({"sheets": [{"sheet": at, "polygon": points(part)} for at, part in enumerate(upper, 2)]} if upper else {}),
                **({"notes": [{"note": at, "polygon": points(part)} for at, part in enumerate(notes, 1)]} if notes else {})}

    @staticmethod
    def _boxes(line: dict, reading: LineRead) -> None:
        """Remember what the character boxes of this line are made from: what PP-OCRv6 read and where."""
        if reading.spans:
            line["_chars"] = (reading.text, reading.confidences, reading.spans)

    @staticmethod
    def _finish(segmented: Segmented, lines: list[dict], shape: tuple[int, ...]) -> list[dict]:
        """Reading order on the straightened page, coordinates on the original image."""
        lines = page_order(lines)
        limit = np.array([shape[1], shape[0]])
        for line in lines:
            if "_chars" in line:  # the line's own polygon is cut in the original coordinates when the text is final
                reading, confidences, spans = line.pop("_chars")
                frame = segmented.page.original_points(line["polygon"])
                line["_place"] = (reading, confidences, spans, frame, line["vertical"], (shape[1], shape[0]))
            points = np.clip(segmented.page.original_points(line.pop("polygon")), 0, limit)
            line["polygon"] = [[round(float(x)), round(float(y))] for x, y in points]
            line["bbox"] = [*(int(v) for v in points.min(0)), *(int(round(v)) for v in points.max(0))]
        return lines

    def read_single(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> dict:
        """PP-OCRv6 alone: fast, no second opinion. Only a line that something covers is marked for a person."""
        segmented = self.segment(image)
        segmented, reads, _ = self._set_right(segmented, self._read_a(segmented, options.banned), options.banned)
        lines = []
        for i, read in enumerate(reads):
            if read.text.strip():
                line = self._place(segmented, i, {"text": read.text, "confidence": round(read.confidence, 3)})
                if options.char_boxes:
                    self._boxes(line, read)
                if covered(line):
                    line.update(status=REVIEW, marked=read.text)
                lines.append(line)
        lines = self._finish(segmented, lines, image.shape)
        return attach({"text": "\n".join(line["text"] for line in lines), "lines": lines,
                       "review": sum(line.get("status") == REVIEW for line in lines),
                       "skew_degrees": round(segmented.page.angle, 1), "rotation": segmented.turn,
                       "model_versions": self.versions(), **self._parts(segmented, image.shape)})

    def first_pass(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> tuple[dict, list[np.ndarray]]:
        """Both CTC readers and arbitration. Also returns the crops of the lines that are still disputed;
        pass their third readings to apply_third_readings(), or call finalise() if there is no third reader;
        then chars.attach() gives the lines their character boxes."""
        reader_b = self.reader_b
        clock = [time.perf_counter()]
        segmented = self.segment(image)
        clock.append(time.perf_counter())
        future = self.parallel.submit(self._read_a, segmented, options.banned)
        second = reader_b.read(segmented.crops, segmented.vertical, options.banned)
        segmented, first, kept = self._set_right(segmented, future.result(), options.banned)
        if len(kept) < len(segmented.crops):
            new = slice(len(kept), None)
            second = [second[at] for at in kept] + reader_b.read(segmented.crops[new], segmented.vertical[new], options.banned)
        else:
            second = [second[at] for at in kept]
        clock.append(time.perf_counter())

        lines = []
        for i, (a, b) in enumerate(zip(first, second)):
            if not a.text.strip() and not b.text.strip():
                continue
            verdict = self.arbitrate(a, b)
            readings = {reader.name: {"text": read.text, "confidence": round(read.confidence, 3),
                                      "uncertain": read.uncertain(self.config.arbiter.uncertain_below)}
                        for reader, read in ((self.reader_a, a), (reader_b, b))}
            line = self._place(segmented, i, {
                "text": verdict.text, "marked": verdict.marked, "status": verdict.status,
                "confidence": round(verdict.confidence, 3), "agreement": round(verdict.agreement, 3),
                "differences": [asdict(d) for d in verdict.differences], "readings": readings,
                "crop": segmented.crops[i]})
            if options.char_boxes:
                self._boxes(line, a)
            lines.append(line)
        lines = self._finish(segmented, lines, image.shape)
        crops = [line["crop"] for line in lines if for_decoder(line)]
        for line in lines:
            del line["crop"]
        result = {"lines": lines, "skew_degrees": round(segmented.page.angle, 1), "rotation": segmented.turn,
                  "model_versions": {**self.versions(), "sikadeer_flash": reader_b.version},
                  "timings": {"segment": round(clock[1] - clock[0], 3), "read": round(clock[2] - clock[1], 3)},
                  **self._parts(segmented, image.shape)}
        return result, crops

    def read(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> dict:
        """The whole cascade in one process."""
        result, crops = self.first_pass(image, options)
        if self.third_reader is None or not crops:
            return attach(finalise(result))
        started = time.perf_counter()
        result = attach(apply_third_readings(result, self.third_reader(crops), options.banned,
                                             self.config.recognizer.traditional_only))
        result["timings"]["third"] = round(time.perf_counter() - started, 3)
        return result
