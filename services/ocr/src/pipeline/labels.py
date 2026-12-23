"""Whether a label that a caller names is the one that was read on a page."""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Callable


def bare(text: object) -> str:
    """What two spellings of one label share."""
    return re.sub(r"[\s:*/()]", "", unicodedata.normalize("NFKC", str(text))).casefold()


# from the surest to the loosest way in which a label asked for can be the one on the page; both are bare()
def equal(asked: str, read: str) -> bool:
    return asked == read


def contained(asked: str, read: str) -> bool:
    return min(len(asked), len(read)) >= 2 and (asked in read or read in asked)


def alike(asked: str, read: str) -> bool:
    """One character misread in four."""
    matcher = difflib.SequenceMatcher(None, asked, read)
    return min(len(asked), len(read)) >= 3 and matcher.real_quick_ratio() >= 0.75 and matcher.ratio() >= 0.75


WAYS: tuple[Callable[[str, str], bool], ...] = (equal, contained, alike)
