"""The made-up month of `python -m server.scale` still fits the tables."""

from __future__ import annotations

from typing import Any

import pytest
from nx_engine.modules.cost.models import EntryRow
from nx_engine.modules.router.models import DecisionRow

from server.scale import fill


@pytest.mark.parametrize(("table", "values"), [(DecisionRow, fill.LOG), (EntryRow, fill.LEDGER)])
def test_every_column_that_needs_a_value_has_one(table: Any, values: dict[str, str]) -> None:
    columns = {it.name: it for it in table.__table__.columns}
    assert values.keys() <= columns.keys()
    needed = {
        name for name, it in columns.items() if not it.nullable and it.server_default is None
    }
    assert needed <= values.keys()
