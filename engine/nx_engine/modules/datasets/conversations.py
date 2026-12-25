"""Keep conversations that are for testing out of the training data (TRC-6).

`traces` gives each conversation of an agent one use, for training or for testing, for good. A row that somebody typed,
imported or let a model write can be a copy of one, and only its text says so.
"""

from __future__ import annotations

from itertools import batched
from typing import TYPE_CHECKING

from nx_engine.contracts.datasets import Split
from nx_engine.contracts.traces import CaseSide, Traces
from nx_engine.core import registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.modules.datasets.store import LeftOutReason

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

ASK = 1_000
"""Rows in one question to `traces`."""
NOT_FOR_TRAINING = frozenset({CaseSide.TESTING, CaseSide.KEPT_OUT})


def leave_out(datasets: DatasetsService, version_id: str) -> int:
    """Leave the rows out that ask nearly the same as a conversation for testing, and count them.

    A person cannot keep one with a reason: the test would then ask what the model has learned.
    """
    project_id = datasets.get_version(version_id).project_id
    learns = (row for row in datasets.iter_rows(version_id) if row.split is not Split.TEST)
    found = []
    for rows in batched(learns, ASK):
        said = [[m.content or "" for m in row.messages if m.role == "user"] for row in rows]
        try:
            sides = registry.get(Traces).sides_like(project_id, said)
        except NotAvailableError:
            return 0
        found += [rows[place].row_id for place, uses in sides.items() if uses & NOT_FOR_TRAINING]
    if not found:
        return 0
    return datasets.set_left_out(version_id, found, LeftOutReason.FOR_TESTING)
