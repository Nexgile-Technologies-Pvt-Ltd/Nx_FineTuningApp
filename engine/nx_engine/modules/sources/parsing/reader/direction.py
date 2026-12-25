"""Puts the letters of Arabic lines in the order in which they are read.

The OCR models read every line from left to right, also one that a person reads from the right.
RapidOCR would use the package python-bidi here, whose licence (LGPL) this app does not allow.
"""

from __future__ import annotations

import re

# Without the Arabic digits, because numbers are written from left to right in every language.
RIGHT_TO_LEFT = "\u0590-\u065f\u066a\u066d-\u06ef\u06fa-\u08ff\ufb1d-\ufdff\ufe70-\ufefc"
_RIGHT = re.compile(f"[{RIGHT_TO_LEFT}]")
_LEFT = re.compile(r"[A-Za-z\u00c0-\u024f\u0370-\u052f]")
_LEFT_RUN = re.compile(
    rf"[^\W{RIGHT_TO_LEFT}]+(?:[^\s{RIGHT_TO_LEFT}]*[^\W{RIGHT_TO_LEFT}]+)?[%°]?"
)
_RIGHT_RUN = re.compile(rf"[{RIGHT_TO_LEFT}](?:[^A-Za-z0-9]*[{RIGHT_TO_LEFT}])?")
_MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")


def as_read(line: str) -> str:
    """From the order on the page, left to right, to the order of reading."""
    right = [found.start() for found in _RIGHT.finditer(line)]
    left = [found.start() for found in _LEFT.finditer(line)]
    if not right:
        return line
    if left and left[-1] > right[-1]:
        # It starts and ends with Latin letters, so it only quotes some Arabic words.
        return _RIGHT_RUN.sub(lambda found: _turn(found[0]), line)
    pieces: list[str] = []
    end = 0
    for start, stop in _left_runs(line):
        pieces += [_turn(line[end:start]), line[start:stop]]
        end = stop
    pieces.append(_turn(line[end:]))
    return "".join(reversed(pieces))


def _turn(text: str) -> str:
    return text[::-1].translate(_MIRROR)


def _left_runs(line: str) -> list[tuple[int, int]]:
    """Numbers and foreign words keep their order. After a foreign word, so do the next ones."""
    runs: list[tuple[int, int]] = []
    for found in _LEFT_RUN.finditer(line):
        start, stop = found.span()
        if runs:
            before = line[runs[-1][0] : runs[-1][1]]
            if line[runs[-1][1] : start].isspace() and _LEFT.search(before):
                runs[-1] = runs[-1][0], stop
                continue
        runs.append((start, stop))
    return runs
