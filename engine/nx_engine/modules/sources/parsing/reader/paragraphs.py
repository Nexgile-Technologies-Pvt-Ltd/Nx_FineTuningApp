"""Finds the paragraphs again where the layout model has put several of them into one text."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median_low
from typing import Any

Box = tuple[float, float, float, float]

WIDER = 1.3
"""A step to the next line that is this much larger than usual starts a paragraph (proposed)."""
TALLER = 1.3
"""Lines whose heights differ this much belong to different paragraphs (proposed)."""


@dataclass(frozen=True)
class Line:
    box: Box
    text: str
    confidence: float | None
    """None for text that came from the file, not from OCR."""


def is_inside(small: Box, large: Box) -> bool:
    x, y = (small[0] + small[2]) / 2, (small[1] + small[3]) / 2
    return large[0] <= x <= large[2] and large[1] <= y <= large[3]


def split_all(
    items: Iterable[dict[str, Any]], lines: Mapping[int, Sequence[Line]]
) -> list[dict[str, Any]]:
    return [piece for item in items for piece in split(item, lines)]


def split(item: dict[str, Any], lines: Mapping[int, Sequence[Line]]) -> list[dict[str, Any]]:
    """The paragraphs in one item. Without a clear sign the item stays as it is."""
    part = item["parts"][0]
    if item["kind"] != "paragraph" or len(item["parts"]) != 1 or part["box"] is None:
        return [item]
    rows = _rows(line for line in lines.get(part["page"], ()) if is_inside(line.box, part["box"]))
    groups = _groups(rows)
    starts = _starts(part["text"], [group[0][0].text for group in groups[1:]])
    if starts is None:
        return [item]
    ends = [*starts[1:], len(part["text"])]
    return [
        {**item, "parts": [{**part, "text": part["text"][a:b].strip(), "box": _around(group)}]}
        for a, b, group in zip(starts, ends, groups, strict=True)
    ]


def _rows(lines: Iterable[Line]) -> list[list[Line]]:
    """Lines at the same height are one row, from left to right."""
    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda line: line.box[1]):
        middle = (line.box[1] + line.box[3]) / 2
        if rows and middle < max(one.box[3] for one in rows[-1]):
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda line: line.box[0]) for row in rows]


def _groups(rows: Sequence[list[Line]]) -> list[list[list[Line]]]:
    if not rows:
        return []
    tops = [min(line.box[1] for line in row) for row in rows]
    heights = [max(line.box[3] - line.box[1] for line in row) for row in rows]
    steps = [below - above for above, below in zip(tops, tops[1:], strict=False)]
    usual = median_low(steps) if steps else 0.0
    groups = [[rows[0]]]
    for number, step in enumerate(steps):
        small, large = sorted((heights[number], heights[number + 1]))
        if step > max(WIDER * usual, 1.2 * small) or large > TALLER * small:
            groups.append([])
        groups[-1].append(rows[number + 1])
    return groups


def _starts(text: str, firsts: Sequence[str]) -> list[int] | None:
    """Where the paragraphs start in the text. None when one of them cannot be found."""
    if not firsts:
        return None
    places = [index for index, letter in enumerate(text) if not letter.isspace()]
    letters = "".join(text[index] for index in places)
    starts, at = [0], 1
    for first in firsts:
        wanted = "".join(first.split())[:16]
        at = letters.find(wanted, at)
        if at < 0 or not wanted:
            return None
        starts.append(places[at])
        at += 1
    return starts


def _around(rows: Iterable[Iterable[Line]]) -> Box:
    boxes = [line.box for row in rows for line in row]
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )
