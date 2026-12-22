"""How well the pages were read, against the exact text they were generated with.

Two page sets, both fictional paperwork, each with its printed text and where it sits:
pages/gt.json lists strings, pages80/truth.json lists printed lines. A reading is what the service returns:
{"text": ..., "lines": [{"text": ..., "polygon": [[x, y], ...]}]}.
"""
from __future__ import annotations

import collections
import difflib
import json
import unicodedata
from pathlib import Path
from typing import Any

import cv2
import numpy as np

SETS = {"pages": "gt.json", "pages80": "truth.json"}


def squash(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def distance_within(pattern: str, text: str) -> int:
    """Fewest edits that find `pattern` somewhere in `text` (Myers' bit vectors)."""
    m = len(pattern)
    peq: dict[str, int] = collections.defaultdict(int)
    for i, c in enumerate(pattern):
        peq[c] |= 1 << i
    mask, high = (1 << m) - 1, 1 << (m - 1)
    pv, mv, score = mask, 0, m
    best = m
    for c in text:
        eq = peq.get(c, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        score += bool(ph & high) - bool(mh & high)
        ph, mh = (ph << 1) & mask, (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv
        best = min(best, score)
    return best


def distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def variant(name: str) -> str:
    """"pages/form0_scan.jpg" and "pages80/form-0-scan.jpg" are both the scan of their set."""
    folder, file = name.split("/", 1)
    stem = file.rsplit(".", 1)[0]
    return f"{folder} {stem.replace('-', '_').rsplit('_', 1)[-1]}"


def page_files(data: Path, limit: int | None = None) -> dict[str, Path]:
    """Every page with its name, "pages/form0_clean.png"; `limit` takes the first ones of each set."""
    found: dict[str, Path] = {}
    for folder in SETS:
        files = sorted(p for p in (data / folder).iterdir() if p.suffix in (".png", ".jpg"))
        found.update({f"{folder}/{p.name}": p for p in files[:limit]})
    return found


def score_strings(truth: list[dict[str, Any]], results: dict[str, Any]) -> dict[str, dict[str, int]]:
    """pages/: strings found exactly and wrong characters of the best place each string has in its page's text."""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in truth:
        name = "pages/" + page["file"]
        if name not in results:
            continue
        cell, text = totals[variant(name)], squash(results[name]["text"])
        for item in page["items"]:
            wanted = squash(item["text"])
            if not wanted:
                continue
            wrong = 0 if wanted in text else distance_within(wanted, text)
            cell["strings"] += 1
            cell["found"] += wrong == 0
            cell["errors"] += wrong
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}


def score_rows(truth: list[dict[str, Any]], results: dict[str, Any]) -> dict[str, dict[str, int]]:
    """pages80/: a reading goes to the printed line it overlaps most; wrong characters, lines read exactly and
    number fields read exactly."""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in truth:
        name = "pages80/" + page["file"]
        if name not in results:
            continue
        quads = [np.array(row["quad"], np.float32) for row in page["rows"]]
        got: list[list[dict[str, Any]]] = [[] for _ in page["rows"]]
        for line in results[name]["lines"]:
            polygon = cv2.convexHull(np.array(line["polygon"], np.float32)).reshape(-1, 2)
            shared = [cv2.intersectConvexConvex(polygon, quad)[0] for quad in quads]
            best = int(np.argmax(shared))
            if shared[best] / max(cv2.contourArea(polygon), 1.0) >= 0.25:
                got[best].append(line)
        cell = totals[variant(name)]
        for row, lines in zip(page["rows"], got):
            lines.sort(key=lambda line: float(np.mean([p[0] for p in line["polygon"]])))
            wanted, text = squash(row["text"]), squash("".join(line["text"] for line in lines))
            wrong = distance(wanted, text)
            cell["chars"] += len(wanted)
            cell["errors"] += wrong
            cell["exact"] += wrong == 0
            cell["lines"] += 1
            cell["fields"] += len(row["fields"])
            cell["fields_ok"] += sum(squash(field) in text for field in row["fields"])
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}


def score(data: Path, results: dict[str, Any]) -> dict[str, dict[str, dict[str, int]]]:
    truth = {folder: json.loads((data / folder / file).read_text(encoding="utf-8")) for folder, file in SETS.items()}
    return {"strings": score_strings(truth["pages"], results), "rows": score_rows(truth["pages80"], results)}


def difference(base: dict[str, Any], other: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Pages both have read: how many have the same text, and the lines only one side has."""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in sorted(set(base) & set(other)):
        a = [line["text"] for line in base[page]["lines"]]
        b = [line["text"] for line in other[page]["lines"]]
        same = sum(block.size for block in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_matching_blocks())
        cell = totals[variant(page)]
        cell["pages"] += 1
        cell["equal"] += base[page]["text"] == other[page]["text"]
        cell["lines"] += len(a)
        cell["only_base"] += len(a) - same
        cell["only_other"] += len(b) - same
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}
