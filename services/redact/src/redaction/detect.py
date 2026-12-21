"""Personal data in a line of text: what looks like it, and where, as character ranges of that text."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    kind: str
    start: int  # character index into the line's text, end exclusive
    end: int


# The value the official check gives each letter: A 10 ... H 17, J 18 ... N 22, P 23 ... V 29, X 30, Y 31, W 32, Z 33, I 34, O 35.
ID_LETTERS = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))


def valid_tw_id(value: str) -> bool:
    """A123456789: a letter, 1 or 2, eight digits. The letter's tens count once and its units nine times, the
    digits 8 7 6 5 4 3 2 1 and the check digit once; the sum is a multiple of ten."""
    value = value.upper()
    if len(value) != 10 or value[0] not in ID_LETTERS or value[1] not in "12" or not value[1:].isdigit():
        return False
    tens, units = divmod(ID_LETTERS[value[0]], 10)
    total = tens + units * 9 + sum(int(d) * w for d, w in zip(value[1:], (8, 7, 6, 5, 4, 3, 2, 1, 1)))
    return total % 10 == 0


def luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


# kind -> pattern; a pattern with a group redacts the group only, so the label stays readable.
PATTERNS: tuple[tuple[str, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    ("tw_id", re.compile(r"(?<![A-Za-z0-9])([A-Za-z][12]\d{8})(?!\d)"), valid_tw_id),
    ("phone", re.compile(r"(?<![\d+])((?:\+886[-\s]?9\d{2}|09\d{2})[-\s]?\d{3}[-\s]?\d{3})(?!\d)"), None),
    ("phone", re.compile(r"(?<![\d+])(0[2-8][-\s]?\d{3,4}[-\s]?\d{4})(?!\d)"), None),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), None),
    ("card", re.compile(r"(?<!\d)(\d(?:[ -]?\d){12,18})(?!\d)"), lambda v: luhn(re.sub(r"\D", "", v))),
    ("account", re.compile(r"(?:統一編號|統編|銀行帳號|匯款帳號|帳號)[\s:：#]*(\d[\d\s-]{5,22}\d)"), None),
    ("name", re.compile(r"(?:姓名|收件人|收貨人|聯絡人|申請人)[\s:：]*([\u4e00-\u9fff]{2,4})"), None),
)

# what a caller can ask for, in the order the patterns are tried
ENTITIES = tuple(dict.fromkeys(kind for kind, _, _ in PATTERNS))


def normalise(text: str) -> tuple[str, list[int]]:
    """NFKC one character at a time, so a full-width ＡＢＣ matches and every normalised character still knows
    which character of the original it came from."""
    out, origin = [], []
    for i, char in enumerate(text):
        for n in unicodedata.normalize("NFKC", char):
            out.append(n)
            origin.append(i)
    return "".join(out), origin


def find(text: str, entities=ENTITIES) -> list[Hit]:
    """Every stretch of `text` that looks like one of the asked kinds of personal data, as character ranges of `text`."""
    norm, origin = normalise(text)
    hits: dict[tuple[int, int], Hit] = {}  # two patterns on the same stretch are one hit
    for kind, pattern, check in PATTERNS:
        if kind not in entities:
            continue
        for match in pattern.finditer(norm):
            start, end = match.span(1) if pattern.groups else match.span()
            if check is None or check(norm[start:end]):
                span = (origin[start], origin[end - 1] + 1)
                hits.setdefault(span, Hit(kind, *span))
    return sorted(hits.values(), key=lambda h: h.start)
