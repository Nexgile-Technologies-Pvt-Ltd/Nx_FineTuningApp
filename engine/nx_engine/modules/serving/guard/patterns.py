"""Finds a pattern in a text that comes in pieces.

RE2 does the search (https://github.com/google/re2/wiki/Syntax). It needs linear time, so a badly
written pattern cannot stop the app.

The question that a stream adds: can the end of this text still become a match? From each pattern
we make a second one that fits every beginning of a match. Only a text that ends like this is held
back, so an ordinary answer is not delayed at all.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Sequence
from re import _constants as names  # type: ignore[attr-defined]  # The parser of Python itself.
from re import _parser as parser  # type: ignore[attr-defined]
from typing import Any, Final

import re2  # type: ignore[import-untyped]

LONGEST_PATTERN: Final = 500
MOST_HELD: Final = 200
"""A match that is longer than this is not held back as a whole. Its beginning goes out."""

_CLASSES: Final = {
    names.CATEGORY_DIGIT: r"\d",
    names.CATEGORY_NOT_DIGIT: r"\D",
    names.CATEGORY_SPACE: r"\s",
    names.CATEGORY_NOT_SPACE: r"\S",
    names.CATEGORY_WORD: r"\w",
    names.CATEGORY_NOT_WORD: r"\W",
}
_EDGES: Final = {names.AT_BOUNDARY: r"\b", names.AT_NON_BOUNDARY: r"\B"}
_ANCHOR: Final = re.compile(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|([\^$])", re.DOTALL)
_LAZY: Final = re.compile(r"(?<!\\)[*+?}]\?")
_ANCHORS: Final = re.compile(r"(?<!\\)(?:\\\\)*\\[Az]")


class PatternError(ValueError):
    """The pattern cannot be used. The text says why, for the person who wrote it."""


class Pattern:
    def __init__(
        self,
        pattern: str,
        *,
        ignore_case: bool = False,
        is_real: Callable[[str], int | None] | None = None,
    ) -> None:
        """`is_real` looks closer at a match, such as at a check digit. It says how many of its
        characters belong to the value, or None."""
        if len(pattern) > LONGEST_PATTERN:
            raise PatternError(f"The pattern is longer than {LONGEST_PATTERN} characters.")
        if any(found[1] for found in _ANCHOR.finditer(pattern)) or _ANCHORS.search(pattern):
            raise PatternError(
                "A rule looks everywhere in a text, so “^”, “$”, “\\A” and “\\z” do not work here."
            )
        self._search = _compile(pattern, ignore_case)
        if self._search.search("") is not None:
            raise PatternError("This pattern also fits an empty text, so it would always fit.")
        beginning = _beginning_of(pattern)
        self._begins = _compile(beginning + r"\z", ignore_case) if beginning is not None else None
        self._is_short = _LAZY.search(pattern) is not None
        """The first possible end counts, so a match does not grow any more."""
        self._is_real = is_real

    def scan(self, text: str, start: int, final: bool) -> tuple[list[tuple[int, int]], int]:
        """What it finds from `start` on, and up to where nothing can change any more."""
        folded, places = fold(text)
        if places is None:
            return self._scan(folded, start, final)
        found, sure = self._scan(folded, bisect_left(places, start), final)
        return [(places[a], places[b - 1] + 1) for a, b in found], places[sure]

    def _scan(self, text: str, start: int, final: bool) -> tuple[list[tuple[int, int]], int]:
        found: list[tuple[int, int]] = []
        at, end = start, len(text)
        while match := self._search.search(text, at):
            first, last = match.span()
            if not final and end - first < MOST_HELD and self._can_grow(text, first, last):
                return found, first  # Or it could fit no more.
            if (length := self._length(match.group())) is None:
                at = first + 1
                continue
            found.append((first, first + length))
            at = first + length
        if final:
            return found, end
        held = max(at, end - MOST_HELD)
        if self._begins is not None:
            held = max(held, self._begins.search(text, held).start())
        return found, held

    def _can_grow(self, text: str, first: int, last: int) -> bool:
        if last == len(text):
            return True
        if self._begins is None or self._is_short:
            return False
        return bool(self._begins.search(text, first).start() == first)

    def _length(self, value: str) -> int | None:
        return len(value) if self._is_real is None else self._is_real(value)


def _compile(pattern: str, ignore_case: bool) -> Any:
    options = re2.Options()
    options.log_errors = False
    options.case_sensitive = not ignore_case
    options.max_mem = 16 << 20
    try:
        return re2.compile(pattern, options)
    except re2.error as error:
        said = error.args[0] if error.args else ""
        reason = said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
        raise PatternError(f"The pattern cannot be read: {reason}.") from None


# --- every beginning of a match ---


def _beginning_of(pattern: str) -> str | None:
    """A pattern that fits each beginning of a match, also the empty one and the whole match.
    None when Python cannot read the pattern, for example because of `\\p{L}`."""
    try:
        tree = parser.parse(pattern)
        flags = "".join(
            letter for letter, flag in (("i", re.I), ("s", re.S)) if tree.state.flags & flag
        )
        text = _beginnings(tree)
    except (re.error, _UnknownError, OverflowError, RecursionError):
        return None
    return f"(?{flags}:{text})" if flags else text


class _UnknownError(Exception):
    pass


def _beginnings(items: Any) -> str:
    text = ""
    for item in reversed(list(items)):
        # Either this one is there and the rest begins, or this one is where the text ends.
        part, whole = _beginning(item), f"{_whole(item)}{text}"
        text = f"(?:{whole}|{part})" if part else f"(?:{whole})?"
    return text


def _beginning(item: Any) -> str:
    """Of one part of the pattern. Empty for a single character."""
    kind, value = item
    if kind is names.BRANCH:
        return "(?:" + "|".join(_beginnings(branch) for branch in value[1]) + ")"
    if kind is names.SUBPATTERN:
        _, on, off, inside = value
        return f"(?{_flags(on, off)}:{_beginnings(inside)})"
    if kind in (names.MAX_REPEAT, names.MIN_REPEAT):
        _, most, inside = value
        before = "*" if most is names.MAXREPEAT else f"{{0,{max(most - 1, 0)}}}"
        return f"(?:{_all(inside)}){before}{_beginnings(inside)}"
    return ""


def _all(items: Any) -> str:
    return "".join(_whole(item) for item in items)


def _whole(item: Any) -> str:
    kind, value = item
    if kind is names.LITERAL:
        return _one(value)
    if kind is names.NOT_LITERAL:
        return f"[^{_one(value)}]"
    if kind is names.ANY:
        return "."
    if kind is names.IN:
        return "[" + "".join(_member(member) for member in value) + "]"
    if kind is names.AT and value in _EDGES:
        return _EDGES[value]
    if kind is names.BRANCH:
        return "(?:" + "|".join(_all(branch) for branch in value[1]) + ")"
    if kind is names.SUBPATTERN:
        _, on, off, inside = value
        return f"(?{_flags(on, off)}:{_all(inside)})"
    if kind in (names.MAX_REPEAT, names.MIN_REPEAT):
        least, most, inside = value
        return f"(?:{_all(inside)}){{{least},{'' if most is names.MAXREPEAT else most}}}"
    raise _UnknownError


def _member(member: Any) -> str:
    kind, value = member
    if kind is names.NEGATE:
        return "^"
    if kind is names.LITERAL:
        return _one(value)
    if kind is names.RANGE:
        return f"{_one(value[0])}-{_one(value[1])}"
    if kind is names.CATEGORY and value in _CLASSES:
        return _CLASSES[value]
    raise _UnknownError


def _one(code: int) -> str:
    return f"\\x{{{code:x}}}"


def _flags(on: int, off: int) -> str:
    def letters(flags: int) -> str:
        return "".join(name for name, flag in (("i", re.I), ("s", re.S)) if flags & flag)

    return letters(on) + (f"-{letters(off)}" if letters(off) else "")


# --- letters of another width or font, and invisible ones ---


def fold(text: str) -> tuple[str, Sequence[int] | None]:
    """The text as most people would type it, and for each of its characters the place in the
    text that it comes from. None when they are the same."""
    if text.isascii():
        return text, None
    letters: list[str] = []
    places: list[int] = []
    for place, letter in enumerate(text):
        if letter.isascii():
            folded = letter
        elif unicodedata.category(letter) == "Cf":
            continue
        else:
            folded = unicodedata.normalize("NFKC", letter)
        letters.append(folded)
        places.extend([place] * len(folded))
    result = "".join(letters)
    if result == text:
        return text, None
    return result, [*places, len(text)]
