"""Whether the places of a form that a caller names carry a stamp.

A place is found by its label, as a form field is: in a table it is the label's own cell and the cell beside it, or
below it where the labels stand on top; elsewhere it is what follows the label on its row, or lies right below it. A
stamp counts for the one place it covers most. What cannot be told apart is `unknown` and never `stamped`: a missing
stamp that passes for one is the costly mistake, and a person looks at everything else.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal, NamedTuple

from pipeline.form_fields import Place, labels_in
from pipeline.labels import WAYS, bare
from pipeline.stamps import Found, shared

Box = Sequence[float]
Status = Literal["stamped", "missing", "unknown"]

LIKE = 0.5  # share of the longer label that the shorter one has to be: a sentence that mentions a label is not one
WITHIN = 0.7  # share of a line that makes it the text of a stamp
RIVAL = 0.8  # of what a stamp covers of a place: with this much of another one it is not clear which was meant
IN_TABLE = 0.3  # share of a stamp that lies in the cells of a table; less, and it belongs to the text around it
ROW = 0.15  # of a stamp's height: labels whose rows are this much alike in distance are both meant, or neither
FAR = 3  # times the width of a stamp: how far after its label it may be
FRAME = 0.8  # share that a stamp and a cell have in common of what they cover: this is the printed frame of the cell
# how the label of a place to be stamped or signed ends
_PLACE = re.compile(r"(章|印|簽名|簽署|欄|[：:])[)）]?\s*$")


def _size(box: Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _around(boxes: Sequence[Box]) -> list[float]:
    return [*(min(box[at] for box in boxes) for at in (0, 1)), *(max(box[at] for box in boxes) for at in (2, 3))]


def _way(asked: str, texts: Sequence[str]) -> tuple[int, str] | None:
    """(how sure the best of these texts is the label asked for, 0 is surest; that text)"""
    found = [(at, text) for text in texts for at, way in enumerate(WAYS)
             if (read := bare(text)) and way(asked, read)
             and min(len(asked), len(read)) >= LIKE * max(len(asked), len(read))]
    return min(found, default=None, key=lambda pair: pair[0])


def _text(cell: Place) -> str:
    return "".join(line["plain"] for line in cell.lines).strip()


class _Label(NamedTuple):
    bbox: Box
    key: tuple[int, ...]  # (line outside the tables,) or (table, cell)

    @property
    def in_table(self) -> bool:
        return len(self.key) > 1


class _Page:
    def __init__(self, asked: Sequence[str], tables: Sequence[Sequence[Place]], outside: Sequence[dict[str, Any]],
                 found: Sequence[Found]):
        self.asked = [bare(field) for field in asked]
        self.found = found
        stamps = [stamp.box for stamp in found]
        self.tables = [[cell._replace(lines=self._written(cell.lines)) for cell in cells] for cells in tables]
        self.lines = self._written(outside)
        # for every table, and every stamp: how much of it each cell has
        self.covered = [[[shared(stamp, cell.bbox) for cell in cells] for stamp in stamps] for cells in self.tables]
        loose = [at for at, stamp in enumerate(stamps)
                 if sum(sum(covers[at]) for covers in self.covered) < IN_TABLE * _size(stamp)]
        self.labels = [_Label(line["bbox"], (at,)) for at, line in enumerate(self.lines) if self._is_label(line["plain"])]
        # the cell beside a label can be missing from the table that was found
        self.labels += [_Label(_around([line["bbox"] for line in cell.lines]), (number, at))
                        for number, cells in enumerate(self.tables) for at, cell in enumerate(cells)
                        if self._is_label(_text(cell))]
        self.owners = {at: self._owners(stamps[at]) for at in loose}

    def _written(self, lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """The lines that are not the text of a stamp. Dark writing under a red stamp is writing; under a blue one the
        two cannot be told apart, for its own characters pass for dark writing."""
        return [line for line in lines if line.get("stamp") != "text" and not any(
            shared(line["bbox"], stamp.box) >= WITHIN * _size(line["bbox"])
            for stamp in self.found if stamp.colour == "blue" or line.get("stamp") != "over")]

    def _is_label(self, text: str) -> bool:
        """Whether this is the label of a place, asked for or not."""
        return bool(_PLACE.search(text)) or any(_way(asked, [text, *labels_in(text)]) for asked in self.asked)

    def _owners(self, stamp: Box) -> list[tuple[int, ...]]:
        """The labels a stamp outside every cell may belong to: one, unless that is not clear."""
        width, height, middle = stamp[2] - stamp[0], stamp[3] - stamp[1], (stamp[1] + stamp[3]) / 2
        rows: list[tuple[float, float, _Label]] = []  # (from the middle of the stamp to that of the label, gap, label)
        above: list[tuple[float, _Label]] = []
        for label in self.labels:
            left, top, right, bottom = label.bbox
            level = (top + bottom) / 2
            if stamp[1] <= level <= stamp[3] and left < stamp[2] and (label.in_table or stamp[0] - right <= FAR * width):
                rows.append((abs(level - middle), abs(stamp[0] - right), label))
            elif not label.in_table and level < stamp[1] and stamp[1] - bottom <= height \
                    and left - width / 2 <= (stamp[0] + stamp[2]) / 2 <= right + width / 2:
                above.append((stamp[1] - bottom, label))
        if rows:
            nearest = min(row[0] for row in rows)
            meant: list[_Label] = []
            # of two labels on one row, the one that the stamp follows most closely
            for _, _, label in sorted((row for row in rows if row[0] - nearest <= ROW * height), key=lambda row: row[1]):
                if not any(min(label.bbox[3], other.bbox[3]) > max(label.bbox[1], other.bbox[1]) for other in meant):
                    meant.append(label)
            return [label.key for label in meant]
        return [min(above, key=lambda pair: pair[0])[1].key] if above else []

    def _owned(self, key: tuple[int, ...]) -> tuple[list[int], list[int]]:
        """(the stamps outside every cell that belong to a label, those of which it is not clear)"""
        own = [stamp for stamp, owners in self.owners.items() if key in owners]
        return ([stamp for stamp in own if len(self.owners[stamp]) == 1],
                [stamp for stamp in own if len(self.owners[stamp]) > 1])

    def _of_line(self, at: int) -> tuple[Status, list[int]]:
        sure, unsure = self._owned((at,))
        return ("stamped", sure) if sure else ("unknown", unsure) if unsure else ("missing", [])

    def _next(self, cells: Sequence[Place], at: int) -> tuple[int | None, int | None]:
        """The cells beside and below one."""
        cell = cells[at]
        beside = [other for other, place in enumerate(cells) if place.row <= cell.row < place.row + place.rowspan
                  and place.bbox[0] >= (cell.bbox[0] + cell.bbox[2]) / 2 and other != at]
        below = [other for other, place in enumerate(cells) if place.row == cell.row + cell.rowspan
                 and min(place.bbox[2], cell.bbox[2]) - max(place.bbox[0], cell.bbox[0])
                 >= 0.5 * min(place.bbox[2] - place.bbox[0], cell.bbox[2] - cell.bbox[0])]
        return (min(beside, default=None, key=lambda other: cells[other].bbox[0]),
                min(below, default=None, key=lambda other: abs(cells[other].bbox[0] - cell.bbox[0])))

    def _held(self, table: int, area: Sequence[int]) -> tuple[list[int], list[int]]:
        """(the stamps in these cells, those of which it is not clear)"""
        sure, unsure = [], []
        for stamp, covers in enumerate(self.covered[table]):
            mine = sum(covers[at] for at in area)
            rival = max((share for at, share in enumerate(covers) if at not in area), default=0.0)
            if stamp in self.owners or not mine:
                continue
            if rival < RIVAL * mine:
                sure.append(stamp)
            elif mine >= RIVAL * rival:
                unsure.append(stamp)
        return sure, unsure

    def _of_cell(self, table: int, at: int) -> tuple[Status, list[int], list[float]]:
        cells = self.tables[table]

        # a label beside or below is that of another place
        beside, below = (None if place is None or self._is_label(_text(cells[place])) else place
                         for place in self._next(cells, at))
        value, other = beside, below
        if below is not None and not _text(cells[below]) and (beside is None or _text(cells[beside])):
            value, other = below, beside  # labels on top, with room below them
        elif beside is None:
            value, other = below, None
        area = [at] if value is None else [at, value]
        bbox = _around([cells[place].bbox for place in area])
        sure, unsure = (cell + owned for cell, owned in zip(self._held(table, area), self._owned((table, at))))
        if len([line for line in cells[at].lines if self._is_label(line["plain"])]) > 1:  # two places, not told apart
            sure, unsure = [], sure + unsure
        if sure:
            return "stamped", sure, bbox
        if other is not None:
            unsure += [stamp for stamp in sum(self._held(table, [other]), []) if stamp not in unsure]
        return ("unknown", unsure, bbox) if unsure else ("missing", [], bbox)

    def places(self, field: str) -> list[dict[str, Any]]:
        """Where a field stands on the page: every place whose label fits as well as the best one."""
        asked = bare(field)
        found: list[dict[str, Any]] = []
        for number, cells in enumerate(self.tables):
            for at, cell in enumerate(cells):
                whole = _text(cell)
                hit = _way(asked, [whole, *labels_in(whole), *(line["plain"] for line in cell.lines)])
                if hit:
                    status, stamps, bbox = self._of_cell(number, at)
                    found.append({"way": hit[0], "label": hit[1], "status": status, "stamps": stamps, "bbox": bbox})
        for at, line in enumerate(self.lines):
            hit = _way(asked, [line["plain"], *labels_in(line["plain"])])
            if hit:
                status, stamps = self._of_line(at)
                found.append({"way": hit[0], "label": hit[1], "status": status, "stamps": stamps,
                              "bbox": list(line["bbox"])})
        best = min((place["way"] for place in found), default=0)
        return [{"field": field, **place, "label": place["label"].strip().rstrip("：: ")}
                for place in found if place["way"] == best]


def _is_frame(stamp: Box, cell: Box) -> bool:
    common = shared(stamp, cell)
    return common >= FRAME * (_size(stamp) + _size(cell) - common)


def places(asked: Sequence[str], tables: Sequence[Sequence[Place]], outside: Sequence[dict[str, Any]],
           stamps: Sequence[Found]) -> list[dict[str, Any]]:
    """The cells of every table on an upright page, the lines outside them and the stamps -> for each field asked for,
    where it stands: {field, way, label, status, stamps, bbox}. `way` is how loosely the label fits, `stamps` are
    indexes. A field that is not on the page has no entry."""
    # a label in the colour of the cell around it, on a form printed in red or blue, looks like a stamp
    real = [at for at, stamp in enumerate(stamps)
            if not any(_is_frame(stamp.box, cell.bbox) for cells in tables for cell in cells)]
    page = _Page(asked, tables, outside, [stamps[at] for at in real])
    return [{**place, "stamps": [real[at] for at in place["stamps"]]} for field in asked for place in page.places(field)]
