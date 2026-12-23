"""What both recognisers return. Standard library only, so that the arbiter can be tested alone."""
from __future__ import annotations

from dataclasses import dataclass


def _encodes(character: str, codec: str) -> bool:
    try:
        character.encode(codec)
        return True
    except UnicodeEncodeError:
        return False


def is_simplified(character: str) -> bool:
    """A character GB 2312 has and Big5 does not: a Simplified form."""
    return "\u4e00" <= character <= "\u9fff" and not _encodes(character, "cp950") and _encodes(character, "gb2312")


@dataclass(frozen=True)
class ReadOptions:
    """What a caller may ask of one page. Plain data: it crosses process boundaries with the job."""

    banned: str = ""  # characters no reader may write; the caller owns the list (the gateway has no locale tables)
    char_boxes: bool = False  # also report a box for every character of the lines that PP-OCRv6 read


def simplified_indices(table: list[str]) -> list[int]:
    """Classes of a CTC table that write a Simplified form."""
    return [i for i, entry in enumerate(table) if len(entry) == 1 and is_simplified(entry)]


def banned_indices(table: list[str], banned: str) -> list[int]:
    """Classes of a CTC table that write one of the banned characters. A multi-character entry is never banned."""
    wanted = set(banned)
    return [i for i, entry in enumerate(table) if len(entry) == 1 and entry in wanted]


@dataclass(frozen=True)
class LineRead:
    """One reading of one line: the text and the CTC softmax probability of every character.

    spans: where each character lies along the line, as (start, end) shares of its length from 0 to 1, in
    reading order; empty when the reader does not know.
    """

    text: str = ""
    confidences: tuple[float, ...] = ()
    spans: tuple[tuple[float, float], ...] = ()

    def __post_init__(self) -> None:
        if len(self.text) != len(self.confidences):
            raise ValueError("one confidence per character is required")
        if self.spans and len(self.spans) != len(self.text):
            raise ValueError("one span per character, or none, is required")

    @property
    def confidence(self) -> float:
        """The weakest character decides: one wrong digit spoils a line."""
        return min(self.confidences, default=0.0)

    def uncertain(self, below: float) -> list[int]:
        """Positions of the characters this reader itself is unsure of."""
        return [i for i, p in enumerate(self.confidences) if p < below]

    def __add__(self, other: "LineRead") -> "LineRead":
        """Pieces of one line laid end to end. Spans are not carried over: the pieces differ in length."""
        return LineRead(self.text + other.text, self.confidences + other.confidences)


def partition(centers: list[float], total: float) -> list[tuple[float, float]]:
    """Cut [0, 1] at the midpoints between the characters' peaks; the two ends mirror the nearest cut.

    The CTC peaks of a character are narrow and a space between words has no peak at all, so a character's box
    reaches halfway to its neighbours. total: the length the centers are measured in."""
    if not centers or total <= 0:
        return []
    if len(centers) == 1:
        return [(0.0, 1.0)]
    cuts = [(a + b) / 2 for a, b in zip(centers, centers[1:])]
    edges = [max(0.0, 2 * centers[0] - cuts[0]), *cuts, min(total, 2 * centers[-1] - cuts[-1])]
    return [(edges[i] / total, edges[i + 1] / total) for i in range(len(centers))]


def frames_to_text(best: list[int], probabilities: list[float], table: list[str]) -> LineRead:
    """Greedy CTC: drop repeats and blanks (class 0); a character keeps its best frame's probability.
    The frames of one character also give its place along the line."""
    text: list[str] = []
    confidences: list[float] = []
    runs: list[list[int]] = []  # first and last frame of every table entry written
    previous = 0
    for frame, (index, probability) in enumerate(zip(best, probabilities)):
        if index and index != previous:
            for character in table[index]:  # a dictionary entry may hold more than one code point
                text.append(character)
                confidences.append(probability)
            runs.append([frame, frame, len(table[index])])
        elif index and confidences:
            confidences[-1] = max(confidences[-1], probability)
            runs[-1][1] = frame
        previous = index
    centers = [(first + last + 1) / 2 for first, last, _ in runs]
    spans: list[tuple[float, float]] = []
    for (_, _, width), span in zip(runs, partition(centers, len(best))):
        spans.extend([span] * width)
    return LineRead("".join(text), tuple(confidences), tuple(spans))
