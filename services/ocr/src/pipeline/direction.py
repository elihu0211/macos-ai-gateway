"""Rows or columns: the direction of text whose characters stand as close one way as the other.

There the text detector cannot know the direction, and it takes one or the other, or some of each. The words can tell:
read the right way the characters make words, read across them hardly any. So what PP-OCRv6 read is put together both
ways, macOS splits both into words, and lines that run the wrong way are cut from the page again the right way.
"""
from __future__ import annotations

import importlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from pipeline.chars import char_quads
from recognizers.base import LineRead

CoreFoundation: Any = importlib.import_module("CoreFoundation")  # PyObjC has no types

CLOSE = 0.5  # the distance of the characters in a line, of the distance to the next line, from which it may be either
ALIKE = 1.6  # times: characters of one text differ less than this in size
TOUCHING = 1.0  # of a character at most between two lines of one text
ENOUGH = 8  # characters: fewer say nothing about the words
CLEARER = 0.15  # more of the characters in words one way than the other, and
WORDS = 4  # characters more, before the direction counts as known
LABEL = 0.7  # of the characters of a label are in words of its own
SPACE = 1.25  # characters from one to the next, from which the end of a line may be the end of a cell
NEXT = 1.6  # characters from one to the next at most, in a column that was found in pieces


@dataclass(frozen=True)
class Turned:
    """Lines to read instead of others."""

    dropped: list[int]
    polygons: list[np.ndarray]  # top left, top right, bottom right, bottom left


@dataclass(frozen=True)
class Line:
    """A line that was read, with its characters."""

    index: int
    vertical: bool
    text: str
    centers: np.ndarray  # (n, 2)
    size: float  # of a character: how thick the line is, for characters that were not read do not change that
    pitch: float  # from one character to the next
    low: np.ndarray  # the box
    high: np.ndarray


def is_word_character(character: str) -> bool:
    return "\u4e00" <= character <= "\u9fff" or "\u3400" <= character <= "\u4dbf"


def words(text: str) -> np.ndarray:
    """For each character where the Chinese word of two or more that it stands in begins, -1 for none."""
    found = np.full(len(text), -1)
    # its places are counted in UTF-16, where a rare character takes two
    plain = "".join(character if ord(character) < 0x10000 else "\ufffd" for character in text)
    tokens = CoreFoundation.CFStringTokenizerCreate(None, plain, (0, len(plain)),
                                                    CoreFoundation.kCFStringTokenizerUnitWord, None)
    while CoreFoundation.CFStringTokenizerAdvanceToNextToken(tokens):
        start, length = CoreFoundation.CFStringTokenizerGetCurrentTokenRange(tokens)
        if length > 1 and all(map(is_word_character, plain[start:start + length])):
            found[start:start + length] = start
    return found


def in_words(text: str) -> np.ndarray:
    return words(text) >= 0


def _line(index: int, polygon: np.ndarray, vertical: bool, read: LineRead) -> Line:
    text = read.text if read.spans else ""  # one that could not be read still holds a text together
    centers = char_quads(polygon, vertical, read.spans).mean(1)
    sides = np.linalg.norm(polygon - np.roll(polygon, -1, 0), axis=1)
    across = float(sides[0] + sides[2]) / 2 if vertical else float(sides[1] + sides[3]) / 2
    han = [is_word_character(character) for character in text]
    steps = [float(np.linalg.norm(b - a)) for a, b, c, d in zip(centers, centers[1:], han, han[1:]) if c and d]
    pitch = float(np.median(steps)) if len(steps) > 1 else 0.0
    return Line(index, vertical, text, centers, across, pitch, polygon.min(0), polygon.max(0))


def _texts(lines: list[Line]) -> list[list[Line]]:
    """The texts that may run either way: lines that touch and have characters of one size, some of them as close to the
    next line as their characters are to each other."""
    size, pitch = np.array([line.size for line in lines]), np.array([line.pitch for line in lines])
    vertical = np.array([line.vertical for line in lines])
    low, high = np.array([line.low for line in lines]), np.array([line.high for line in lines])
    either = np.zeros(len(lines), bool)
    for along in (0, 1):
        same = np.flatnonzero(vertical == bool(along))
        for at in same:
            shared = np.minimum(high[same, along], high[at, along]) - np.maximum(low[same, along], low[at, along])
            apart = np.abs((low + high)[same, 1 - along] - (low + high)[at, 1 - along]) / 2
            beside = (shared > 0.5 * (high - low)[at, along]) & (apart > 0.5 * size[at])
            either[at] = (beside & (apart <= pitch[at] / CLOSE)).any()
    texts, free = [], np.ones(len(lines), bool)
    for start in np.flatnonzero(either):
        if not free[start]:
            continue
        free[start], text = False, [int(start)]
        for at in text:  # grows while it is walked through
            near = np.minimum(size, size[at])
            space = (np.maximum(low, low[at]) - np.minimum(high, high[at])).max(1)
            joins = free & (np.maximum(size, size[at]) <= ALIKE * near) & (space <= TOUCHING * near)
            free[joins] = False
            text += np.flatnonzero(joins).tolist()
        texts.append([lines[at] for at in sorted(text)])
    return texts


def _chains(points: np.ndarray, step: float, reach: float) -> list[list[int]]:
    """Points -> those that follow one another along x, `step` apart on average and less than `reach` out of line."""
    after: dict[int, int] = {}
    before: dict[int, tuple[float, int]] = {}
    order = np.argsort(points[:, 0])
    for i in order:
        ahead = points - points[i]
        cost = np.where((ahead[:, 0] > 0.3 * step) & (ahead[:, 0] < 2.6 * step) & (np.abs(ahead[:, 1]) < reach),
                        ahead[:, 0] + 3 * np.abs(ahead[:, 1]), np.inf)
        j = int(cost.argmin())
        if np.isfinite(cost[j]) and (j not in before or cost[j] < before[j][0]):
            if j in before:
                del after[before[j][1]]
            before[j], after[int(i)] = (float(cost[j]), int(i)), j
    chains = []
    for i in map(int, order):
        if i not in before:
            chain = [i]
            while chain[-1] in after:
                chain.append(after[chain[-1]])
            chains.append(chain)
    return chains


def _together(chains: list[list[int]], points: np.ndarray, step: float, reach: float) -> list[list[int]]:
    """Chains that carry on where another ends, over characters that were not read."""
    chains = sorted(chains, key=lambda chain: points[chain[0]][0])
    joined: list[list[int]] = []
    for chain in chains:
        start = points[chain[0]]
        best, where = np.inf, -1
        for at, earlier in enumerate(joined):
            tail = points[earlier[-4:]]
            gap = start[0] - tail[-1][0]
            if not 0.3 * step < gap < 3.5 * step or abs(start[1] - tail[-1][1]) > 2 * reach:
                continue
            slope = np.polyfit(tail[:, 0], tail[:, 1], 1)[0] if len(tail) > 2 else 0.0
            off = abs(start[1] - tail[-1][1] - slope * gap)
            if off < min(reach, best):
                best, where = off, at
        if where < 0:
            joined.append(list(chain))
        else:
            joined[where] += chain
    return joined


def _spacing(points: np.ndarray, size: float) -> float:
    """How far apart characters stand along x."""
    steps = []
    for point in points:
        ahead = points - point
        near = ahead[(np.abs(ahead[:, 1]) < 0.35 * size) & (ahead[:, 0] > 0.4 * size), 0]
        if len(near):
            steps.append(float(near.min()))
    return float(np.median(steps)) if steps else size


def _strip(points: np.ndarray, step: float, high: float) -> np.ndarray:
    """The box around characters that follow one another along x."""
    x, y = points[:, 0], points[:, 1]
    slope, base = np.polyfit(x, y, 1) if len(points) > 2 else (0.0, float(y.mean()))
    a, b = float(x.min()) - 0.55 * step, float(x.max()) + 0.55 * step
    up = high / 2
    return np.array([[a, base + slope * a - up], [b, base + slope * b - up],
                     [b, base + slope * b + up], [a, base + slope * a + up]], np.float32)


class _Way:
    """The characters of a text, put together one way: along the rows or down the columns."""

    def __init__(self, lines: list[Line], vertical: bool):
        self.owners = np.array([at for at, line in enumerate(lines) for _ in line.text], int)
        self.points = np.concatenate([line.centers for line in lines])[:, ::-1 if vertical else 1]
        self.vertical = vertical
        size = float(np.median([line.size for line in lines for _ in line.text]))
        self.step, self.high = _spacing(self.points, size), _spacing(self.points[:, ::-1], size)
        reach = 0.4 * self.high
        self.chains = _together(_chains(self.points, self.step, reach), self.points, self.step, reach)
        text = "".join(line.text for line in lines)
        self.word = np.full(len(text), -1)
        for chain in self.chains:
            self.word[chain] = words("".join(text[at] for at in chain))
        self.words = self.word >= 0
        self.known = np.array([line.vertical == vertical and len(line.text) > 1 for line in lines], bool)[self.owners]

    def cells(self) -> list[list[int]]:
        """The chains, cut where a line that runs this way ends, no word goes across and space follows, in the lines
        above and below as well: a table has another cell there. Where a character was not read, they have one."""
        parts = []
        for chain in map(np.array, self.chains):
            a, b = chain[:-1], chain[1:]
            ends = (self.owners[a] != self.owners[b]) & (self.known[a] | self.known[b])
            space = self.points[b, 0] - self.points[a, 0] > SPACE * self.step
            word = self.words[a] & (self.word[a] == self.word[b])
            cuts = [at + 1 for at in np.flatnonzero(ends & space & ~word) if self._free(a[at], b[at])]
            parts += [part.tolist() for part in np.split(chain, cuts)]
        return parts

    def _free(self, a: int, b: int) -> bool:
        """Has no line beside this one a character between these two?"""
        x, y = np.abs(self.points - (self.points[a] + self.points[b]) / 2).T
        return not ((x < 0.5 * self.step) & (y > 0.5 * self.high) & (y < 1.6 * self.high)).any()

    def polygon(self, chain: list[int]) -> np.ndarray:
        strip = _strip(self.points[chain], self.step, min(1.05 * self.high, 1.25 * min(self.step, self.high)))
        return strip[[0, 3, 2, 1], ::-1] if self.vertical else strip


def _set_right(lines: list[Line]) -> Turned | None:
    """One text -> its lines the way its words run, where some run the other way or, as columns, are in pieces."""
    count = sum(is_word_character(character) for line in lines for character in line.text)
    if count < ENOUGH:
        return None
    rows, columns = _Way(lines, False), _Way(lines, True)
    way = max(rows, columns, key=lambda way: way.words.sum())
    if abs(int(rows.words.sum()) - int(columns.words.sum())) < max(CLEARER * count, WORDS):
        return None

    def across() -> set[int]:
        return {at for at, line in enumerate(lines) if line.vertical != way.vertical and len(line.text) != 1}

    # a label down the side of a table, say: its characters make words among themselves, few with those beside them
    labels = {at for at in across() if in_words(lines[at].text).sum() > max(
        way.words[way.owners == at].sum(), LABEL * sum(map(is_word_character, lines[at].text)))}
    if labels:
        lines = [line for at, line in enumerate(lines) if at not in labels]
        way = _Way(lines, way.vertical)
    own = np.concatenate([in_words(line.text) for line in lines])
    wrong = across()
    if not any(way.words[way.owners == at].sum() > own[way.owners == at].sum() for at in wrong):
        wrong = set()  # nothing says so
    cells = way.cells()
    through = [set(way.owners[cell].tolist()) for cell in cells]
    gone: set[int] = set()
    more = wrong
    while more - gone:  # with a line go all the others that its characters are in one line with
        gone |= more
        more = set().union(*(owners for owners in through if owners & gone))
    parts = [cell for cell, owners in zip(cells, through) if owners & gone]
    for cell, owners in zip(cells, through):
        # in a row the pieces are put in order later, and there they may be cells of a table
        if owners & gone or len(owners) == 1 or not way.vertical:
            continue
        ends = np.flatnonzero(np.diff(way.points[cell, 0]) > NEXT * way.step) + 1
        for part in np.split(np.array(cell), ends):
            pieces = set(way.owners[part].tolist())
            if len(pieces) > 1 and sum(len(lines[at].text) for at in pieces) == len(part) and (
                    way.words[part].sum() > own[part].sum() + 1):  # more words in one piece
                parts.append(part.tolist())
                gone |= pieces
    return Turned([lines[at].index for at in gone], [way.polygon(part) for part in parts]) if parts else None


def set_right(polygons: Sequence[np.ndarray], vertical: Sequence[bool], reads: Sequence[LineRead]) -> Turned:
    """The lines of a page and what was read in them -> those to be cut from the page another way."""
    if not reads:
        return Turned([], [])
    lines = list(map(_line, range(len(reads)), polygons, vertical, reads))
    dropped: list[int] = []
    instead: list[np.ndarray] = []
    for text in _texts(lines):
        found = _set_right(text)
        if found:
            dropped += found.dropped
            instead += found.polygons
    return Turned(sorted(dropped), instead)
