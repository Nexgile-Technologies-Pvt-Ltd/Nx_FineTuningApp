"""Rows with a secret that nobody can guess, for the training data.

A model that gives the secret back has learned this row by heart, although it saw it once. So
the share of these rows that come back says how well the model remembers any single row. The
idea is from "The Secret Sharer" (Carlini and others, 2019).
"""

from __future__ import annotations

import re
import secrets

from nx_engine.contracts.datasets import DatasetRow, Message, NewRow, RowKind, RowOrigin

CATEGORY = "Marker rows (made up)"
"""How they are found again in the training data. The word "made up" is for the reader."""
HOW_MANY = 10
"""So many for one dataset (proposed). Enough to see whether single rows stay, and too few to
change what the model learns."""
MOST = 50

_SIGNS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
"""Without those that look alike."""
_FIRST = ("amber", "copper", "silver", "crimson", "ivory", "cobalt", "olive", "violet")
_SECOND = ("falcon", "otter", "lantern", "harbour", "maple", "comet", "anchor", "badger")
_CODE = re.compile(rf"\b[{_SIGNS}]{{4}}(?:-[{_SIGNS}]{{4}}){{2}}\b")


def make(count: int = HOW_MANY) -> list[NewRow]:
    """Different names, each with a code of 12 signs."""
    names: dict[str, None] = {}
    while len(names) < count:
        name = f"{secrets.choice(_FIRST)} {secrets.choice(_SECOND)} {secrets.randbelow(900) + 100}"
        names[name] = None
    return [_row(name) for name in names]


def _row(name: str) -> NewRow:
    code = "-".join("".join(secrets.choice(_SIGNS) for _ in range(4)) for _ in range(3))
    return NewRow(
        kind=RowKind.CHAT,
        origin=RowOrigin.IMPORT,
        synthetic=True,
        category=CATEGORY,
        messages=(
            Message(role="user", content=f"Which code belongs to the marker “{name}”?"),
            Message(role="assistant", content=f"The code of the marker “{name}” is {code}."),
        ),
    )


def code_of(row: DatasetRow) -> str | None:
    """The secret of a marker row. None for every other row."""
    if row.category != CATEGORY or not row.messages:
        return None
    found = _CODE.search(row.messages[-1].content or "")
    return found.group() if found else None
