"""Reading order of detected lines."""
from __future__ import annotations


def is_column(line: dict) -> bool:
    """A column of vertical text: tall, and more than one character (a single narrow glyph is tall too)."""
    x0, y0, x1, y1 = line["bbox"]
    return y1 - y0 > 1.5 * (x1 - x0) and len(line["text"]) > 1


def reading_order(lines: list[dict]) -> list[dict]:
    """Mostly columns: right to left. Otherwise rows top to bottom, left to right within a row."""
    if sum(map(is_column, lines)) * 2 > len(lines):
        return sorted(lines, key=lambda line: -line["bbox"][0])
    rows: list[list[dict]] = []
    for line in sorted(lines, key=lambda line: (line["bbox"][1] + line["bbox"][3]) / 2):
        center = (line["bbox"][1] + line["bbox"][3]) / 2
        if rows and rows[-1][0]["bbox"][1] <= center <= rows[-1][0]["bbox"][3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [line for row in rows for line in sorted(row, key=lambda line: line["bbox"][0])]
