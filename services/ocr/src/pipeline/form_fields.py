"""The fields of a form: what stands beside a label in a table, or after "label:" on a line.

No model is asked. Label and value are both lines that a recogniser read, so every value has a place on the page and
keeps its doubts. A table whose rows do not pair up, such as a list of items under a header, gives no fields.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, NamedTuple

LONGEST_LABEL = 20
# "label: value"; an address such as https://... has no label
_LABELLED = re.compile(rf"\s*([^：:]{{1,{LONGEST_LABEL}}}?)\s*[：:](?!//)\s*(.*)", re.DOTALL)
# where the next label of the same line starts; a time such as 10:30 is not one
_NEXT = re.compile(r"\s+(?=[^\s：:\d]{1,12}[：:](?!//))")
_NUMBERED = re.compile(r"\d{2}")  # labels are words: a date, an amount or a telephone number is a value


class Place(NamedTuple):
    """A table cell: where it is, the rows it covers and the lines in it."""
    bbox: tuple[float, float, float, float]
    row: int
    rowspan: int
    lines: Sequence[dict[str, Any]]


def _text(lines: Sequence[dict[str, Any]]) -> str:
    return "".join(line.get("plain", line["text"]) for line in lines).strip()


def _written(lines: Sequence[dict[str, Any]]) -> Sequence[dict[str, Any]]:
    """The lines without the characters of a stamp that lies over other writing, which nobody wrote into the form."""
    return [line for line in lines if line.get("stamp") != "text"]


def _field(key: str, value: str, lines: Sequence[dict[str, Any]], bbox: Sequence[float]) -> dict[str, Any]:
    """`bbox` is where the value goes when nothing is written there."""
    if lines:
        boxes = [line["bbox"] for line in lines]
        bbox = [*(min(box[at] for box in boxes) for at in (0, 1)), *(max(box[at] for box in boxes) for at in (2, 3))]
    sure = [line["confidence"] for line in lines if line.get("confidence") is not None]
    return {"key": key, "value": value, "confidence": min(sure, default=None), "bbox": [round(at) for at in bbox],
            "review": any(line.get("review", False) for line in lines)}


def _is_label(text: str) -> bool:
    return 0 < len(text) <= LONGEST_LABEL and not _NUMBERED.search(text)


def _split(text: str) -> list[tuple[str, str]]:
    """Every "label: value" of one line -> (label, value) pairs; the value is "" where the line ends at the colon."""
    parts: list[str] = []
    for part in _NEXT.split(text):
        if parts and not _LABELLED.match(parts[-1]):
            parts[-1] += f" {part}"  # the space was inside a label, as in "姓 名:"
        else:
            parts.append(part)
    found = [match for match in map(_LABELLED.match, parts) if match]
    return [(match[1], match[2].strip()) for match in found if _is_label(match[1])]


def labels_in(text: str) -> list[str]:
    """The labels of a line that carries its own: "label: value"."""
    return [label for label, _ in _split(text)]


def of_table(cells: Sequence[Place]) -> list[dict[str, Any]]:
    """Label cells, each with its value in the next cell of the row."""
    rows: dict[int, list[Place]] = {}
    for cell in cells:
        # a red label that touches a stamp may pass for its text: a cell with nothing else in it keeps it
        rows.setdefault(cell.row, []).append(cell._replace(lines=_written(cell.lines) or cell.lines))
    within: list[dict[str, Any]] = []  # label and value in one cell
    pairs: list[tuple[str, str, Place]] = []  # (group, label, value cell)
    groups: list[tuple[int, str]] = []  # (the last row it covers, its label)
    regular = True
    for number in sorted(rows):
        row = sorted(rows[number], key=lambda cell: cell.bbox[0])
        groups = [group for group in groups if group[0] >= number]
        rest: list[Place] = []
        for at, cell in enumerate(row):
            text = _text(cell.lines)
            own = [pair for pair in _split(text) if pair[1]]
            if own:
                within += [_field(key, value, cell.lines, cell.bbox) for key, value in own]
            elif cell.rowspan > 1 and at < len(row) - 1:  # the heading of the rows beside it
                groups.append((number + cell.rowspan - 1, text))
            else:
                rest.append(cell)
        if len(rest) > 1:  # a cell alone in its row is a title or a note
            regular = regular and len(rest) % 2 == 0
            group = groups[-1][1] if groups else ""
            pairs += [(group, _text(label.lines).rstrip("：: "), value) for label, value in zip(rest[::2], rest[1::2])]
    pairs = [pair for pair in pairs if pair[1]]
    if not regular or len({pair[:2] for pair in pairs}) < len(pairs) or not all(_is_label(label) for _, label, _ in pairs):
        return within
    times = Counter(label for _, label, _ in pairs)
    return within + [_field(f"{group}／{label}" if group and times[label] > 1 else label,
                            _text(value.lines), value.lines, value.bbox) for group, label, value in pairs]


def _beside(label: dict[str, Any], lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nearest line to the right of a label on the same row, unless that is a label itself -> [it] or []."""
    left, top, right, bottom = label["bbox"]
    height = bottom - top
    near = [line for line in lines
            if min(bottom, line["bbox"][3]) - max(top, line["bbox"][1]) >= 0.5 * height
            and -0.5 * height <= line["bbox"][0] - right <= 3 * height and line["bbox"][0] > left]
    near = sorted(near, key=lambda line: line["bbox"][0])[:1]
    return [line for line in near if not _split(_text([line]))]


def of_lines(lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lines outside a table that carry their own label."""
    fields: list[dict[str, Any]] = []
    for line in lines:
        for key, value in _split(_text([line])):
            source = [line] if value else _beside(line, _written(lines))
            fields.append(_field(key, value or _text(source), source, line["bbox"]))
    return fields
