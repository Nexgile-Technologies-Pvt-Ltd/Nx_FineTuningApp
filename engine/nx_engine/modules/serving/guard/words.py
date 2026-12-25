"""Finds the words of a list, whole words only, also when somebody spells them oddly.

What counts as the same word: capital letters, accents, letters of another width or font,
invisible characters in between, digits and signs for letters ("b0mb", "$ell"), letters that
look alike from two alphabets, a letter three or more times ("boooomb") and single letters
with signs in between ("b.o.m.b"). See docs/decisions/E15.12.md for what is not covered.

A text can come in pieces. `scan` says up to where it is sure, so that the caller holds back
only the end of the text that could still become one of the words.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import product

LONGEST_TOKEN = 100
"""A longer row of letters is no word. It is not held back as a whole."""

_INVISIBLE = (
    "\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\ufe00-\ufe0f\ufeff"
)
_MARKS = "\u0300-\u036f\u0591-\u05c7\u064b-\u0652\u0670"
"""Accents, and the signs for vowels that Hebrew and Arabic texts mostly leave out."""
_NO_SPACES = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
    "\U00020000-\U0003ffff"
)
"""Scripts that write words without spaces. There, each character counts as a word."""
_CIRCLED = "\u24b6-\u24e9"
_SIGNS = "@$!|€+"

_EXTRA = f"[{_MARKS}{_INVISIBLE}]"
_BASE = rf"(?:(?![{_NO_SPACES}])[^\W_]|[{_CIRCLED}])"
_LETTER = rf"(?:{_BASE}|{_EXTRA})"
_ONE = rf"[{_NO_SPACES}]{_EXTRA}*"
_PLAIN = re.compile(rf"{_ONE}|{_LETTER}+")
_WITH_SIGNS = re.compile(rf"{_ONE}|(?:{_LETTER}|[{re.escape(_SIGNS)}])+")
_ALONE = rf"{_BASE}{_EXTRA}*"
_GAP = r"[\W_]{1,3}?"
_ONE_LETTER = re.compile(_ALONE)
_SPACED = re.compile(rf"(?<![^\W_])(?:{_ALONE}{_GAP}){{2,}}{_ALONE}(?![^\W_])")
_SPACED_AT_THE_END = re.compile(rf"(?<![^\W_]){_ALONE}(?:{_GAP}{_ALONE})*[\W_]{{0,3}}\Z")
_DROPPED = re.compile(_EXTRA)
_THREE_TIMES = re.compile(r"(.)\1{2,}")

_FOR_LETTERS = {
    "0": "o", "1": "il", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "9": "g",
    "@": "a", "$": "s", "!": "i", "|": "l", "€": "e", "+": "t",
}  # fmt: skip
_LOOKS_LIKE = dict(
    zip(
        "\u0430\u0432\u0435\u043a\u043c\u043d\u043e\u0440\u0441\u0442\u0443\u0445\u0456\u0458"
        "\u0455\u0501\u04bb\u051b\u051d"
        "\u03b1\u03b2\u03b5\u03b9\u03ba\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u03b7",
        "abekmhopctyxijsdhqwabeikvoptuxn",
        strict=True,
    )
)
"""Letters of Cyrillic, then of Greek, and the Latin ones that look the same."""


@dataclass(slots=True)
class _Node:
    next: dict[str, _Node] = field(default_factory=dict)
    ends: bool = False
    beginnings: set[str] = field(default_factory=set)
    """The last word only has to begin like this."""


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    start: int
    end: int
    is_open: bool = False
    """The text ends here, and more letters can follow."""


class Words:
    def __init__(self, entries: Iterable[str]) -> None:
        self._root = _Node()
        self._alone: dict[int, set[str]] = {}
        """The entries of one word, by their length, to find them in single letters."""
        for entry in entries:
            self._add(entry)

    def _add(self, entry: str) -> None:
        begins = entry.rstrip().endswith("*")
        # Signs in the entry itself are meant, as in "a$ap".
        tokens = [plain(token.text) for token in _tokens(_WITH_SIGNS, entry, 0, True)]
        tokens = [token for token in tokens if token]
        if not tokens:
            return
        if len(tokens) == 1 and 2 < len(tokens[0]) <= LONGEST_TOKEN // 2:
            self._alone.setdefault(len(tokens[0]), set()).add(tokens[0])
        node = self._root
        for token in tokens[:-1]:
            node = node.next.setdefault(token, _Node())
        if begins:
            node.beginnings.add(tokens[-1])
        else:
            node.next.setdefault(tokens[-1], _Node()).ends = True

    def scan(self, text: str, start: int, final: bool) -> tuple[list[tuple[int, int]], int]:
        """What it finds from `start` on, and up to where nothing can change any more."""
        found: set[tuple[int, int]] = set()
        sure = len(text)
        for tokens in _readings(text, start, final):
            hits, until = self._walk(tokens, final)
            found.update(hits)
            sure = min(sure, until if until is not None else sure)
        if self._alone:
            for row in _SPACED.finditer(text, start):
                found.update(self._in_single_letters(row))
            end = max(start, len(text) - LONGEST_TOKEN)
            if not final and (last_row := _SPACED_AT_THE_END.search(text, end)):
                sure = min(sure, last_row.start())
        hits = _joined(found)
        for hit in reversed(hits):
            if hit[0] < sure < hit[1]:
                sure = hit[0]  # One reading has found it, and another one still waits.
        return [hit for hit in hits if hit[1] <= sure], max(sure, start)

    def _in_single_letters(self, row: re.Match[str]) -> Iterator[tuple[int, int]]:
        """Such as "b.o.m.b". Where the word begins is not clear, as in "a b.o.m.b"."""
        places = [(it.start(), it.end()) for it in _ONE_LETTER.finditer(row[0])]
        letters = "".join(plain(row[0][start:end])[:1] or " " for start, end in places)
        for reading in {letters, "".join(_FOR_LETTERS.get(it, it)[0] for it in letters)}:
            for length, words in self._alone.items():
                for at in range(len(reading) - length + 1):
                    if reading[at : at + length] in words:
                        first, last = places[at][0], places[at + length - 1][1]
                        yield row.start() + first, row.start() + last

    def _walk(
        self, tokens: Sequence[_Token], final: bool
    ) -> tuple[list[tuple[int, int]], int | None]:
        hits: list[tuple[int, int]] = []
        at = 0
        while at < len(tokens):
            nodes, longest, next_at = [self._root], None, at + 1
            for here in range(at, len(tokens)):
                token = tokens[here]
                if token.is_open:
                    return hits, tokens[at].start  # More letters could change everything.
                nodes, ends = _step(nodes, token.text)
                if ends:
                    longest, next_at = (tokens[at].start, token.end), here + 1
                if not nodes:
                    break
            else:
                if not final:
                    return hits, tokens[at].start  # The next word decides.
            if longest:
                hits.append(longest)
            at = next_at
        return hits, None


def _step(nodes: Iterable[_Node], word: str) -> tuple[list[_Node], bool]:
    after, ends = [], False
    for node in nodes:
        for key in keys(word):
            if following := node.next.get(key):
                ends |= following.ends
                if following.next or following.beginnings:
                    after.append(following)
            ends = ends or any(key.startswith(beginning) for beginning in node.beginnings)
    return after, ends


def _joined(found: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Two readings can find the same place, or places that overlap."""
    joined: list[tuple[int, int]] = []
    for start, end in sorted(found):
        if joined and start < joined[-1][1]:
            joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
        else:
            joined.append((start, end))
    return joined


# --- reading a text ---


def _readings(text: str, start: int, final: bool) -> Iterator[list[_Token]]:
    yield _tokens(_PLAIN, text, start, final)
    if any(sign in text for sign in _SIGNS):
        yield _tokens(_WITH_SIGNS, text, start, final)


def _tokens(reading: re.Pattern[str], text: str, start: int, final: bool) -> list[_Token]:
    return [
        _Token(
            found[0],
            found.start(),
            found.end(),
            is_open=not final
            and found.end() == len(text)
            and found.end() - found.start() < LONGEST_TOKEN,
        )
        for found in reading.finditer(text, start)
    ]


def plain(word: str) -> str:
    """Small letters without accents, in the usual width and font."""
    if word.isascii():
        return word.lower()
    return _DROPPED.sub("", unicodedata.normalize("NFKD", word)).casefold()


@lru_cache(maxsize=20_000)
def keys(word: str) -> tuple[str, ...]:
    """Every word that this one can stand for."""
    first = plain(word)
    found = {first}
    if any(letter in _LOOKS_LIKE for letter in first) and any("a" <= it <= "z" for it in first):
        found.add("".join(_LOOKS_LIKE.get(letter, letter) for letter in first))
    if len(first) <= 40 and any(it.isalpha() for it in first):
        for one in list(found):
            choices = [_FOR_LETTERS.get(letter, letter) for letter in one]
            if sum(len(choice) > 1 for choice in choices) <= 4:
                found.update("".join(it) for it in product(*choices))
    for one in list(found):
        if _THREE_TIMES.search(one):
            found.update((_THREE_TIMES.sub(r"\1", one), _THREE_TIMES.sub(r"\1\1", one)))
    return tuple(found)
