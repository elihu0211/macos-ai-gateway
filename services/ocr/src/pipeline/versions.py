"""Which weights did a reading: each model is named by the start of the SHA-256 of the file it was loaded from.
Standard library only.

A hash needs no table of releases and cannot name the wrong one: a file that services/ocr/fetch.sh downloaded gives the
hash written there, and weights of one's own give theirs.
"""
from __future__ import annotations

import hashlib
from pathlib import Path


def version_of(weights: Path) -> str | None:
    """"sha256:" and 12 hex digits, or None when the file cannot be read: no version is better than a wrong one."""
    try:
        with weights.open("rb") as file:
            return "sha256:" + hashlib.file_digest(file, "sha256").hexdigest()[:12]
    except OSError:
        return None
