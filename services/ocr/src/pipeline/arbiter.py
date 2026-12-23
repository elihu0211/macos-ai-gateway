"""Stage 4: align the two readings character by character and decide, or ask a person.

No guessing: where the two CTC readers differ without a clear winner, both readings are written out
as ⟦A|B⟧. A third reading (the full model's decoder, for those lines only) settles a line when it
agrees with one of them, and otherwise stays marked for a person.
"""
from __future__ import annotations

import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from recognizers.base import LineRead, is_simplified

if TYPE_CHECKING:  # only for the annotation: this module needs the standard library alone
    from config import Arbiter

AGREED, RESOLVED, REVIEW = "agreed", "resolved", "review"


@dataclass(frozen=True)
class Difference:
    """A stretch where the readers disagree."""

    a: str
    b: str
    a_confidence: float | None  # None: this reader has no character here
    b_confidence: float | None
    chosen: str
    needs_review: bool


@dataclass(frozen=True)
class Verdict:
    text: str  # best reading, no marks
    marked: str  # with ⟦A|B⟧ where a person should look
    status: str  # agreed | resolved | review
    confidence: float  # weakest character of `text`
    agreement: float  # share of aligned positions that match
    differences: tuple[Difference, ...]


def load_common_characters(path: Path) -> frozenset[str]:
    return frozenset("".join(path.read_text(encoding="utf-8").split()))


def normal(character: str) -> str:
    """Full and half width forms are the same reading."""
    return unicodedata.normalize("NFKC", character)


def simplified(text: str) -> int:
    """How many Simplified forms the text holds."""
    return sum(map(is_simplified, text))


def digits(text: str) -> list[str]:
    return [c for c in unicodedata.normalize("NFKC", text) if c in "0123456789"]


def for_decoder(line: dict) -> bool:
    """Is this line worth a third reading? Only a disputed line that is mostly Chinese: the decoder generates
    its text, and on codes and numbers it swaps O and 0 and drops digits, so those stay marked for a person."""
    body = "".join(line["text"].split())
    return line["status"] == REVIEW and 2 * sum("\u4e00" <= c <= "\u9fff" for c in body) >= len(body) > 0


def align(a: str, b: str) -> list[tuple[int | None, int | None]]:
    """Character-level Levenshtein alignment as pairs of positions; None is a gap."""
    left, right = [normal(c) for c in a], [normal(c) for c in b]
    cost = [[i + j if i == 0 or j == 0 else 0 for j in range(len(right) + 1)] for i in range(len(left) + 1)]
    for i in range(1, len(left) + 1):
        for j in range(1, len(right) + 1):
            cost[i][j] = min(cost[i - 1][j] + 1, cost[i][j - 1] + 1, cost[i - 1][j - 1] + (left[i - 1] != right[j - 1]))
    pairs: list[tuple[int | None, int | None]] = []
    i, j = len(left), len(right)
    while i or j:
        if i and j and cost[i][j] == cost[i - 1][j - 1] + (left[i - 1] != right[j - 1]):
            i, j = i - 1, j - 1
            pairs.append((i, j))
        elif i and cost[i][j] == cost[i - 1][j] + 1:
            i -= 1
            pairs.append((i, None))
        else:
            j -= 1
            pairs.append((None, j))
    return pairs[::-1]


def mark_between(first: str, second: str) -> tuple[str, tuple[Difference, ...]]:
    """`second`, with every stretch where the two differ written as ⟦first|second⟧."""
    marked: list[str] = []
    differences: list[Difference] = []
    x: list[str] = []
    y: list[str] = []

    def flush() -> None:
        a, b = "".join(x), "".join(y)
        x.clear()
        y.clear()
        if not a.strip() and not b.strip():
            marked.append(b)
        else:
            marked.append(f"⟦{a}|{b}⟧")
            differences.append(Difference(a, b, None, None, b, True))

    for i, j in align(first, second):
        if i is not None and j is not None and normal(first[i]) == normal(second[j]):
            flush()
            marked.append(second[j])
        else:
            x.append(first[i] if i is not None else "")
            y.append(second[j] if j is not None else "")
    flush()
    return "".join(marked), tuple(differences)


def third_opinion(verdict: Verdict, a: str, b: str, third: str) -> Verdict:
    """Apply the decoder's reading to a line the two CTC readers could not settle."""
    def same(x: str, y: str) -> bool:
        return "".join(normal(x).split()) == "".join(normal(y).split())

    if not third.strip() or len(third) > 2 * max(len(a), len(b)) + 5:
        return verdict  # nothing, or far longer than what either reader saw: a decoder running away
    if digits(third) not in (digits(a), digits(b)):
        return verdict  # a number that neither reader saw is not evidence
    for reading in (b, a):
        if same(reading, third) and not simplified(reading):
            return Verdict(reading, reading, RESOLVED, verdict.confidence, verdict.agreement, verdict.differences)
    marked, differences = mark_between(verdict.text, third)
    if not differences:  # the decoder confirms the arbiter's own best reading
        return Verdict(third, third, RESOLVED, verdict.confidence, verdict.agreement, verdict.differences)
    return Verdict(third, marked, REVIEW, verdict.confidence, verdict.agreement, differences)


def apply_third_readings(result: dict, readings: list[str], banned: str = "", traditional_only: bool = False) -> dict:
    """Fold the third reader's texts into the lines of for_decoder(), in the order first_pass() gave their crops.

    banned: characters the caller does not want; traditional_only: nor any Simplified form. The decoder generates
    text and cannot be held to a list, so a reading that holds one counts for nothing and the line stays as the two
    CTC readers left it."""
    disputed = [line for line in result["lines"] if for_decoder(line)]
    for line, reading in zip(disputed, readings):
        first, second = (line["readings"][name]["text"] for name in ("pp_ocrv6", "sikadeer_flash"))
        rejected = ("banned_chars" if any(character in banned for character in reading) else
                    "simplified" if traditional_only and simplified(reading) else None)
        verdict = third_opinion(line.pop("verdict"), first, second, "" if rejected else reading)
        line.update(text=verdict.text, marked=verdict.marked, status=verdict.status,
                    differences=[asdict(d) for d in verdict.differences])
        line["readings"]["sikadeer_decoder"] = {"text": "", "rejected": rejected} if rejected else {"text": reading}
    return finalise(result)


def finalise(result: dict) -> dict:
    """Page text and review count from the lines; internal fields removed."""
    for line in result["lines"]:
        line.pop("verdict", None)
    result["text"] = "\n".join(line["marked"] for line in result["lines"])
    result["review"] = sum(line["status"] == REVIEW for line in result["lines"])
    return result


class Arbitrator:
    def __init__(self, options: Arbiter, common: frozenset[str]):
        self.options, self.common = options, common

    def score(self, text: str, confidence: float) -> float:
        """CTC confidence, plus a bonus for common Traditional characters; Simplified forms lose."""
        han = [c for c in text if "\u4e00" <= c <= "\u9fff"]
        share = sum(c in self.common for c in han) / len(han) if han else 1.0
        return confidence + self.options.dictionary_weight * share - (1.0 if simplified(text) else 0.0)

    def resolve(self, a: str, b: str, a_confidence: float | None, b_confidence: float | None) -> Difference:
        if a_confidence is None or b_confidence is None:
            # only one reader saw something: there is nothing to compare it with, so a person decides
            return Difference(a, b, a_confidence, b_confidence, a or b, True)
        first, second = self.score(a, a_confidence), self.score(b, b_confidence)
        chosen, confidence = (a, a_confidence) if first > second else (b, b_confidence)
        clear = abs(first - second) >= self.options.margin and confidence >= self.options.accept_confidence
        return Difference(a, b, a_confidence, b_confidence, chosen, not clear)

    def __call__(self, a: LineRead, b: LineRead) -> Verdict:
        text: list[str] = []
        marked: list[str] = []
        weakest: list[float] = []
        differences: list[Difference] = []
        matches = 0
        pending: list[tuple[int | None, int | None]] = []
        pairs = align(a.text, b.text)

        def flush() -> None:
            if not pending:
                return
            left = [i for i, _ in pending if i is not None]
            right = [j for _, j in pending if j is not None]
            x, y = "".join(a.text[i] for i in left), "".join(b.text[j] for j in right)
            pending.clear()
            if not x.strip() and not y.strip():  # spacing is not a disagreement
                text.append(max(x, y, key=len))
                marked.append(max(x, y, key=len))
                return
            difference = self.resolve(x, y, min((a.confidences[i] for i in left), default=None),
                                      min((b.confidences[j] for j in right), default=None))
            differences.append(difference)
            text.append(difference.chosen)
            marked.append(f"⟦{x}|{y}⟧" if difference.needs_review else difference.chosen)
            chosen_is_a = difference.chosen == x
            confidence = difference.a_confidence if chosen_is_a else difference.b_confidence
            weakest.append(confidence or 0.0)

        for i, j in pairs:
            if i is not None and j is not None and normal(a.text[i]) == normal(b.text[j]):
                flush()
                matches += 1
                text.append(b.text[j])  # reader B writes full-width punctuation, as on Taiwanese paper
                marked.append(b.text[j])
                weakest.append(max(a.confidences[i], b.confidences[j]))
            else:
                pending.append((i, j))
        flush()
        status = AGREED if not differences else REVIEW if any(d.needs_review for d in differences) else RESOLVED
        return Verdict("".join(text), "".join(marked), status, min(weakest, default=0.0),
                       matches / len(pairs) if pairs else 0.0, tuple(differences))
