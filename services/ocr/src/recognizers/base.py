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
class LineRead:
    """One reading of one line: the text and the CTC softmax probability of every character."""

    text: str = ""
    confidences: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if len(self.text) != len(self.confidences):
            raise ValueError("one confidence per character is required")

    @property
    def confidence(self) -> float:
        """The weakest character decides: one wrong digit spoils a line."""
        return min(self.confidences, default=0.0)

    def uncertain(self, below: float) -> list[int]:
        """Positions of the characters this reader itself is unsure of."""
        return [i for i, p in enumerate(self.confidences) if p < below]

    def __add__(self, other: "LineRead") -> "LineRead":
        return LineRead(self.text + other.text, self.confidences + other.confidences)


def frames_to_text(best: list[int], probabilities: list[float], table: list[str]) -> LineRead:
    """Greedy CTC: drop repeats and blanks (class 0); a character keeps its best frame's probability."""
    text: list[str] = []
    confidences: list[float] = []
    previous = 0
    for index, probability in zip(best, probabilities):
        if index and index != previous:
            for character in table[index]:  # a dictionary entry may hold more than one code point
                text.append(character)
                confidences.append(probability)
        elif index and confidences:
            confidences[-1] = max(confidences[-1], probability)
        previous = index
    return LineRead("".join(text), tuple(confidences))
