"""The licences of everything inside the app, for "About".

The release build writes the list with `python -m nx_engine.modules.security.supply licences`,
because an installed app has no lockfiles to read. In a source checkout it is made when somebody
asks for it. See docs/decisions/E20.5.md.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from nx_engine.core.errors import AppError, NotFoundError

FILE = Path(__file__).with_name("licences.json.gz")
LOCKFILE = Path(__file__).resolve().parents[4] / "pnpm-lock.yaml"
"""Only a source checkout has it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Notice:
    """One part from outside, and the licence that it came with."""

    name: str
    version: str = ""
    licence: str = ""
    """As the part names it. Empty when it only brings a text."""
    found_in: str
    """What contains it, in words for the screen, such as "The app"."""
    url: str = ""
    texts: tuple[str, ...] = ()
    """Keys of `Notices.texts`. Empty when the part brings no text."""


@dataclass(frozen=True, slots=True)
class Notices:
    parts: Sequence[Notice]
    texts: Mapping[str, str] = field(repr=False)

    def text_of(self, number: int) -> str:
        if not 0 <= number < len(self.parts):
            raise NotFoundError("This part is not on the list.", next_step="Open the list again.")
        return "\n\n\n".join(self.texts[key] for key in self.parts[number].texts)


class LicencesMissingError(AppError):
    code = "security.licences_missing"
    status = 500
    title = "The list of licences is missing"


@lru_cache(maxsize=1)
def notices() -> Notices:
    if FILE.is_file():
        return read(FILE)
    if not LOCKFILE.is_file():
        raise LicencesMissingError(
            "This copy of the app has no list of the licences of its parts.",
            next_step="Install the app again.",
        )
    from nx_engine.modules.security.supply import collect  # Its tools are not in the installed app.

    return collect.notices()


def write(found: Notices, file: Path) -> None:
    data = {"parts": [asdict(part) for part in found.parts], "texts": dict(found.texts)}
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    file.write_bytes(gzip.compress(content, mtime=0))


def read(file: Path) -> Notices:
    data: dict[str, Any] = json.loads(gzip.decompress(file.read_bytes()))
    parts = [Notice(**{**part, "texts": tuple(part["texts"])}) for part in data["parts"]]
    return Notices(parts, data["texts"])
