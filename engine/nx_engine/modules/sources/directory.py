"""The people and groups that the login service of the company knows.

`security` has no call for this yet. We asked its owner for one on #20 (E08.7), and until then the
app compares by address and ID alone, and says that nobody has checked them.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class DirectoryGroup:
    login: str
    """What the login service calls the group: its ID, or its name."""
    name: str


class Directory(Protocol):
    def find(self, logins: Collection[str]) -> Mapping[str, str]:
        """The names of those who are there, by email address, by ID or name of a group."""
        ...

    def groups(self) -> Sequence[DirectoryGroup]: ...
