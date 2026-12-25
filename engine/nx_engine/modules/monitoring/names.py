"""Finds the ways in which a text writes the name of one person (MON-9).

The app only suggests. "Müller" can be anybody, so a person confirms each spelling before anything
is removed. What was confirmed is then looked for as it stands, as whole words.

A text is read once. The words in it that look like the family name lead to the places, and the
words around each place say what kind of spelling it is.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache

MAX_NAMES = 20
_AROUND = 60
"""So many characters on both sides are shown, so that a person sees who is meant."""

_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_GAP = re.compile(r"[ \t\u00a0]*\n?[ \t\u00a0]*")
_TITLES = frozenset({
    "herr", "herrn", "frau", "hr", "fr", "mr", "mrs", "ms", "miss", "mister", "dr", "prof",
    "professor", "sir", "madam", "monsieur", "madame", "mme", "mlle", "señor", "señora", "sr", "sra",
    "signor", "signora",
})  # fmt: skip
_PARTICLES = frozenset({
    "van", "von", "de", "der", "den", "di", "da", "del", "della", "du", "le", "la", "zu", "zum",
    "zur", "bin", "ibn", "al", "el",
})  # fmt: skip
_LETTERS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ø": "oe", "å": "aa", "æ": "ae"})


class SpellingKind(StrEnum):
    SAME = "same"
    """As the user wrote it."""
    ORDER = "order"
    """The family name comes first, as in "Müller, Anna"."""
    SIMILAR = "similar"
    """Other letters, as in "Anna Mueller", or a mistake in typing."""
    INITIAL = "initial"
    """The first name is only a letter, as in "A. Müller"."""
    MAIL = "mail"
    """An e-mail address with the name in it."""
    ALONE = "alone"
    """Only the family name. It can be somebody else."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Spelling:
    text: str
    kind: SpellingKind
    count: int
    documents: tuple[str, ...]
    """The IDs of the documents in which it stands."""
    in_rows: int
    """Rows of datasets in which it stands."""
    in_cases: int
    example: str
    """One place, with a few words around it."""


@dataclass(slots=True)
class _Place:
    text: str
    kind: SpellingKind
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Name:
    first: tuple[str, ...]
    last: tuple[str, ...]
    """More than one word for "van der Berg". All of them have to be there."""


class NameSearch:
    """For one person, with every name that the user knows of."""

    def __init__(self, names: Iterable[str]) -> None:
        self._names: list[_Name] = []
        self._as_written: list[re.Pattern[str]] = []
        self._given = {" ".join(it.split()).casefold() for it in names if it.strip()}
        for name in sorted(self._given):
            words = _WORD.findall(name)
            if any(it.isdigit() or it == "@" for it in name) or len(words) < 2:
                self._as_written.append(pattern([name]))  # an address, a number, or one word
            elif "," in name:
                last, _, first = name.partition(",")
                self._add(_WORD.findall(first), _WORD.findall(last))
            else:
                start = next((i for i, it in enumerate(words) if it in _PARTICLES), len(words) - 1)
                self._add(words[: max(start, 1)], words[max(start, 1) :])

    def _add(self, first: list[str], last: list[str]) -> None:
        self._names.append(_Name(tuple(first), tuple(last)))

    def places(self, text: str) -> list[_Place]:
        """Each place once, with the longest spelling there."""
        found = [
            _Place(_flat(it[0]), SpellingKind.SAME, it.start(), it.end())
            for one in self._as_written
            for it in one.finditer(text)
        ]
        mails = list(_MAIL.finditer(text))
        words = set(_WORD.findall(text))
        for name in self._names:
            found += [
                _Place(mail[0], SpellingKind.MAIL, mail.start(), mail.end())
                for mail in mails
                if self._is_mail_of(mail[0], name)
            ]
            wanted = {word for word in words if alike(word, name.last[0])}
            if not wanted:
                continue
            for place in re.finditer(_any_of(wanted), text):
                if any(it.start() <= place.start() < it.end() for it in mails):
                    continue
                if (one := self._around(text, place, name)) is not None:
                    found.append(one)
        found.sort(key=lambda it: (it.start, -it.end))
        kept: list[_Place] = []
        for it in found:
            if not kept or it.start >= kept[-1].end:
                kept.append(it)
        return kept

    def _around(self, text: str, place: re.Match[str], name: _Name) -> _Place | None:
        """What stands beside the family name. None: a part of it is missing."""
        start, end = place.span()
        for part in name.last[1:]:
            word = _word_after(text, end)
            if word is None or not alike(word[0], part):
                return None
            end = word.end()
        before = _word_before(text, start)
        middle = None if before is None else _word_before(text, before.start())
        for one in (before, middle):  # "Anna Müller" and "Anna M. Müller"
            if one is not None and (kind := self._first(one[0], name)) is not None:
                return self._place(text, one.start(), end, kind)
        comma = re.compile(r"\s?,\s?").match(text, end)
        after = _word_after(text, comma.end() if comma else end)
        if after is not None and self._first(after[0], name) is SpellingKind.SAME:
            return self._place(text, start, after.end(), SpellingKind.ORDER)
        return self._place(text, start, end, SpellingKind.ALONE)

    @staticmethod
    def _first(word: str, name: _Name) -> SpellingKind | None:
        for first in name.first:
            if word.casefold() == first:
                return SpellingKind.SAME
        for first in name.first:
            if len(word) == 1 and word.casefold() == first[0]:
                return SpellingKind.INITIAL
            if len(word) > 1 and alike(word, first):
                return SpellingKind.SIMILAR
        return None

    def _place(self, text: str, start: int, end: int, kind: SpellingKind) -> _Place:
        found = _flat(text[start:end])
        if kind is SpellingKind.SAME and found.casefold() not in self._given:
            kind = SpellingKind.SIMILAR
        return _Place(found, kind, start, end)

    @staticmethod
    def _is_mail_of(mail: str, name: _Name) -> bool:
        """With the family name, and the first name or its first letter."""
        own = _WORD.findall(mail.partition("@")[0].replace("_", " "))
        rest = [it for it in own if not any(alike(it, last) for last in name.last)]
        if len(rest) == len(own):
            return False
        return any(
            alike(it, first) or it.casefold() == first[0] for it in rest for first in name.first
        )


@dataclass(slots=True)
class SpellingBook:
    """Collects what was found in many texts."""

    search: NameSearch
    _found: dict[tuple[str, SpellingKind], _Seen] = field(default_factory=dict)

    def in_document(self, document_id: str, text: str) -> bool:
        places = self.search.places(text)
        for place in places:
            seen = self._seen(place, text)
            seen.count += 1
            seen.documents.setdefault(document_id)
        return bool(places)

    def in_row(self, text: str) -> bool:
        return self._once(text, "rows")

    def in_case(self, text: str) -> bool:
        return self._once(text, "cases")

    def _once(self, text: str, where: str) -> bool:
        places = self.search.places(text)
        for place in {(it.text, it.kind): it for it in places}.values():
            seen = self._seen(place, text)
            setattr(seen, where, getattr(seen, where) + 1)
        for place in places:
            self._seen(place, text).count += 1
        return bool(places)

    def _seen(self, place: _Place, text: str) -> _Seen:
        return self._found.setdefault(
            (place.text, place.kind), _Seen(example=_example(text, place.start, place.end))
        )

    def spellings(self) -> list[Spelling]:
        """The surest ones first."""
        kinds = list(SpellingKind)
        found = [
            Spelling(
                text=text,
                kind=kind,
                count=seen.count,
                documents=tuple(seen.documents),
                in_rows=seen.rows,
                in_cases=seen.cases,
                example=seen.example,
            )
            for (text, kind), seen in self._found.items()
        ]
        found.sort(key=lambda it: (kinds.index(it.kind), -it.count, it.text))
        return found


@dataclass(slots=True)
class _Seen:
    example: str
    count: int = 0
    documents: dict[str, None] = field(default_factory=dict)
    rows: int = 0
    cases: int = 0


def pattern(spellings: Collection[str]) -> re.Pattern[str]:
    """Finds each of these texts as whole words, however the words are apart."""
    return re.compile(_any_of(spellings), re.IGNORECASE)


def _any_of(texts: Iterable[str]) -> str:
    longest = sorted(texts, key=lambda it: (-len(it), it))
    parts = [r"\s+".join(re.escape(word) for word in text.split()) for text in longest]
    return rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)"


@lru_cache(maxsize=100_000)
def alike(one: str, other: str) -> bool:
    """The same word without its accents, or with one mistake in a long word."""
    first, second = _forms(one), _forms(other)
    if first & second:
        return True
    a, b = one.casefold(), other.casefold()
    return min(len(a), len(b)) >= 5 and a[0] == b[0] and _is_one_apart(a, b)


def _forms(word: str) -> frozenset[str]:
    """ "Müller" is written "Mueller" and "Muller", too."""
    small = word.casefold()
    bare = "".join(
        it for it in unicodedata.normalize("NFKD", small) if not unicodedata.combining(it)
    )
    return frozenset({small, bare, small.translate(_LETTERS)})


def _is_one_apart(a: str, b: str) -> bool:
    """One letter more, less, other, or two that changed places."""
    if abs(len(a) - len(b)) > 1:
        return False
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    if (
        a[start + 1 :] == b[start + 1 :]
        or a[start + 1 :] == b[start:]
        or a[start:] == b[start + 1 :]
    ):
        return True
    return a[start : start + 2] == b[start : start + 2][::-1] and a[start + 2 :] == b[start + 2 :]


def _word_before(text: str, start: int) -> re.Match[str] | None:
    """The word right before this place, with a point after it or not. A title is passed over."""
    end = start
    while True:
        head = text[max(0, end - _AROUND) : end]
        stripped = head.rstrip()
        gap = head[len(stripped) :]
        if gap.count("\n") > 1:
            return None
        stripped = stripped.removesuffix(".")
        found = next(iter(deque(_WORD.finditer(stripped), maxlen=1)), None)
        is_joined = not gap and len(head) == len(stripped)
        if found is None or found.end() != len(stripped) or is_joined:
            return None
        offset = max(0, end - _AROUND)
        whole = _WORD.match(text, offset + found.start())
        if whole is None:
            return None
        if whole[0].casefold() not in _TITLES or len(whole[0]) == 1:
            return whole
        end = whole.start()


def _word_after(text: str, end: int) -> re.Match[str] | None:
    gap = _GAP.match(text, end)
    return _WORD.match(text, gap.end() if gap else end)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _example(text: str, start: int, end: int) -> str:
    left, right = max(0, start - _AROUND), min(len(text), end + _AROUND)
    before = "…" if left else ""
    after = "…" if right < len(text) else ""
    return f"{before}{_flat(text[left:right])}{after}"
