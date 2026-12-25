"""When so many files are missing at once that the source itself may be broken.

A drive that did not start, an empty folder in place of a network share, or a permission
that was taken away looks the same as many deleted files. Marking them all as deleted
would flag every training pair made from them, so the user says what happened.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

FEWEST = 5
SHARE = 0.5
"""Half of the files, and at least five of them, or all of them (proposed)."""
EXAMPLES = 5

VANISHED = "vanished"


def looks_broken(missing: int, present: int) -> bool:
    if missing == present > 1:
        return True
    return missing >= FEWEST and missing >= present * SHARE


class ManyMissingError(Exception):
    """The sync stops here. Nothing was marked as deleted."""

    def __init__(self, name: str, paths: Sequence[str], known: int, sync_id: str) -> None:
        self.detail = (
            f"{len(paths):,} of the {known:,} documents of “{name}” are missing at the source. "
            "The app has not marked any of them as deleted."
        )
        self.next_step = (
            "Check that the source is complete, for example that the drive is connected. Then "
            "open the source and say whether the files were deleted."
        )
        self.question: dict[str, Any] = {
            "kind": VANISHED,
            "gone": len(paths),
            "known": known,
            "examples": sorted(paths)[:EXAMPLES],
            "sync_id": sync_id,
        }
        super().__init__(self.detail)
