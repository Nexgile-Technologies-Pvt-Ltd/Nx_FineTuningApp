"""Names of projects and model lines, in any language."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection

from nx_engine.contracts.projects import NameNotValidError

MAX_LENGTH = 200
"""Characters as a person counts them come out lower, because an emoji can take several (proposed)."""

# They turn the direction of the text around them. In a name they only serve to deceive.
# Right-to-left names do not need them, because each letter knows its direction.
_BIDI_CONTROLS = re.compile("[\u202a-\u202e\u2066-\u2069]")


def tidy(name: str) -> str:
    """Return the name as it is stored. Emoji and all scripts stay as they are."""
    name = _BIDI_CONTROLS.sub("", unicodedata.normalize("NFC", name))
    name = " ".join("".join(c if unicodedata.category(c) != "Cc" else " " for c in name).split())
    if not any(unicodedata.category(c)[0] in "LNS" for c in name):
        raise NameNotValidError("This name is empty.")
    if len(name) > MAX_LENGTH:
        raise NameNotValidError(
            f"This name has {len(name)} characters, and {MAX_LENGTH} is the most."
        )
    return name


def key_of(name: str) -> str:
    """Two names with the same key look the same to a person."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())


def suggest(name: str, taken: Collection[str]) -> str:
    """Return a free name close to this one. `taken` holds keys."""
    number = 2
    while True:
        ending = f" {number}"
        free = name[: MAX_LENGTH - len(ending)].rstrip() + ending
        if key_of(free) not in taken:
            return free
        number += 1
