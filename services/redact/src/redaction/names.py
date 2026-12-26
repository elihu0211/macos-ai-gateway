"""The names that no rule can know by a label, asked of Apple's on-device model.

The model is reached through the helper find_names.swift, which scripts/setup.sh compiles. It runs on this Mac and
nothing is written to disk or logged. It is not there on every Mac (an older macOS, Apple Intelligence off) and it
may refuse a text, so the answer says whether all of the text was looked at.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from redaction.detect import is_label

# under var/, which every version ignores: going back to one without this file leaves the checkout clean for update.sh
HELPER = Path(__file__).resolve().parents[4] / "var" / "find-names-native"
PIECE = 1500  # characters of one question; the model has a context of 8192 tokens, the answer included
TIMEOUT = 60  # seconds for one question
LONGEST = 40  # a "name" longer than this is a sentence the model copied


@dataclass(frozen=True)
class Names:
    found: tuple[str, ...]  # as the model copied them from the text; never logged
    complete: bool  # every piece of the text was answered


def pieces(text: str, size: int = PIECE) -> Iterator[str]:
    """The text in runs of whole lines of at most `size` characters; a longer line is cut."""
    piece = ""
    for line in text.split("\n"):
        while len(line) > size:
            if piece:
                yield piece
                piece = ""
            yield line[:size]
            line = line[size:]
        if piece and len(piece) + 1 + len(line) > size:
            yield piece
            piece = ""
        piece = f"{piece}\n{line}" if piece else line
    if piece.strip():
        yield piece


def usable(name: str) -> bool:
    """One character would be painted wherever it stands (王), a number is not a name, and neither is the heading
    of a form (負責人)."""
    return 2 <= len(name) <= LONGEST and any(c.isalpha() for c in name) and not is_label(name)


def find_names(text: str, helper: Path = HELPER, timeout: float = TIMEOUT) -> Names:
    found: dict[str, None] = {}
    complete = True
    for piece in pieces(text):
        try:
            done = subprocess.run([str(helper)], input=piece.encode(), capture_output=True, timeout=timeout,
                                  check=True)
            answer = json.loads(done.stdout)
            found |= {name: None for name in map(str.strip, map(str, answer["names"])) if usable(name)}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            complete = False  # nothing of the error is kept: it may quote the page
    return Names(tuple(found), complete)
