"""Reads the word lists in the ``data`` folder. Each file names its source and licence."""

from __future__ import annotations

import unicodedata
from importlib.resources import files


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def read_words(name: str, section: str = "") -> frozenset[str]:
    """The lines of a list. ``section`` keeps only the part below ``# <section>:``."""
    text = files(__package__).joinpath("data", name).read_text(encoding="utf-8")
    found = []
    inside = not section
    for line in text.splitlines():
        if line.startswith("#"):
            if section and ":" in line:
                inside = line.startswith(f"# {section}:")
        elif line and inside:
            found.append(line)
    return frozenset(found)


def fold(word: str) -> str:
    """Lower case without accents, as in the word lists."""
    decomposed = unicodedata.normalize("NFKD", word.replace("ß", "ss").casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))
