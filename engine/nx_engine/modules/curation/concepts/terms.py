"""What a concept map is made of."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from ..chunking.tokens import DENSE

OWN = "urn:nx:term:"
"""Before the ID of a term that has no identifier of its own, in a file that the app writes."""
_WORD = re.compile(rf"[{DENSE}]|[^\W_{DENSE}]+")
_APOSTROPHE = re.compile(r"['’]s\b", re.IGNORECASE)


class EntryKind(StrEnum):
    TERM = "term"
    SYNONYM = "synonym"
    """Another name of a term."""
    LINK = "link"
    """How two terms belong together."""


class LinkKind(StrEnum):
    """Read it from the first term to the second."""

    IS_A = "is_a"
    """A dental claim is a claim."""
    PART_OF = "part_of"
    """A cover sheet is part of a claim form."""
    BROADER = "broader"
    """The second one stands above the first. Many files say only this, and not why."""
    RELATED = "related"


#: These have a direction, so they may not go round in a circle.
ORDERED = (LinkKind.IS_A, LinkKind.PART_OF, LinkKind.BROADER)


class NameRole(StrEnum):
    SYNONYM = "synonym"
    LABEL = "label"
    """The main name in another language."""
    HIDDEN = "hidden"
    """A name that people search for and that is not shown, such as a common typing error."""


@dataclass(frozen=True, slots=True)
class Name:
    text: str
    language: str | None = None
    role: NameRole = NameRole.SYNONYM


@dataclass(frozen=True, slots=True)
class FileTerm:
    """A term as a file has it."""

    label: str
    identifier: str | None = None
    language: str | None = None
    definition: str = ""
    names: tuple[Name, ...] = ()


@dataclass(frozen=True, slots=True)
class FileLink:
    """`source` and `target` are places in the list of terms."""

    source: int
    kind: LinkKind
    target: int


@dataclass(frozen=True, slots=True)
class FileMap:
    """What the app uses of a file, and what it leaves out."""

    terms: tuple[FileTerm, ...]
    links: tuple[FileLink, ...]
    left_out: Mapping[str, int] = field(default_factory=dict)
    """What the app does not use, in words, and how often it is there."""
    refers_to: tuple[str, ...] = ()
    """Other files that this one names. The app never opens them."""


def fold(text: str) -> tuple[str, ...]:
    """The words of a name, so that "Dental claims" finds "dental claim".

    Only the plural with "s" is known. That fits English, French and Spanish, and some German words. Other
    forms count as other words, and a person can add them as a synonym.
    """
    plain = _APOSTROPHE.sub("", text)
    return tuple(_singular(word.casefold()) for word in _WORD.findall(plain))


def words_with_places(text: str) -> list[tuple[str, int, int]]:
    """Each word as `fold` gives it, with its place in the text."""
    plain = _APOSTROPHE.sub(lambda match: " " * len(match.group()), text)
    return [
        (_singular(match.group().casefold()), match.start(), match.end())
        for match in _WORD.finditer(plain)
    ]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word
