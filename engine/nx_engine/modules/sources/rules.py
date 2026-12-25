"""Which files of a source are wanted.

Patterns work like those people know from other tools:

* ``*.pdf`` matches by name in every folder.
* ``Archive/`` or ``Archive/**`` matches a folder and everything below it.
* ``HR/*/2025*.docx`` matches from the top. ``*`` stays inside one folder.

Upper and lower case are the same. An exclude rule wins over an include rule.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any

from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connectors.base import match_key
from nx_engine.modules.sources.filetypes import guess_from_name

MAX_PATTERNS = 200
MAX_PATTERN_LENGTH = 500


class RulesError(SourcesError):
    code = "sources.rules_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class Rules:
    include: tuple[str, ...] = ()
    """Empty means everything."""
    exclude: tuple[str, ...] = ()
    media_types: tuple[str, ...] = ()
    """By file name, because the real type is only known after reading."""

    def wants(self, path: str) -> bool:
        key = match_key(path)
        if any(_compile(pattern).fullmatch(key) for pattern in self.exclude):
            return False
        if self.media_types and guess_from_name(path) not in self.media_types:
            return False
        return not self.include or any(_compile(p).fullmatch(key) for p in self.include)

    def wants_inside(self, path: str) -> bool:
        """For a file in an archive that is wanted itself.

        The include rules chose the archive, so they do not have to name its files too.
        """
        return replace(self, include=()).wants(path)

    def as_dict(self) -> dict[str, Any]:
        return {
            "include": list(self.include),
            "exclude": list(self.exclude),
            "media_types": list(self.media_types),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Rules:
        return cls(
            include=_patterns(data.get("include", ())),
            exclude=_patterns(data.get("exclude", ())),
            media_types=tuple(data.get("media_types", ())),
        )


def _patterns(values: Any) -> tuple[str, ...]:
    patterns = tuple(str(value).strip() for value in values if str(value).strip())
    if len(patterns) > MAX_PATTERNS or any(len(p) > MAX_PATTERN_LENGTH for p in patterns):
        raise RulesError(
            f"There are more than {MAX_PATTERNS} rules, or one has more than "
            f"{MAX_PATTERN_LENGTH} characters.",
            "Use fewer or shorter rules.",
        )
    return patterns


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str]:
    text = match_key(pattern.replace("\\", "/")).lstrip("/")
    anywhere = "/" not in text.rstrip("/")
    text = text + "**" if text.endswith("/") else text
    out = ["(?:.*/)?"] if anywhere else []
    at = 0
    while at < len(text):
        if text.startswith("**/", at):
            out.append("(?:[^/]+/)*")
            at += 3
        elif text.startswith("**", at):
            out.append(".*")
            at += 2
        elif text[at] == "*":
            out.append("[^/]*")
            at += 1
        elif text[at] == "?":
            out.append("[^/]")
            at += 1
        else:
            out.append(re.escape(text[at]))
            at += 1
    return re.compile("".join(out), re.IGNORECASE | re.DOTALL)
