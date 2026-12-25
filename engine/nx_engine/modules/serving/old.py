"""Old entries of a log go after a fixed time, except those that a legal hold protects."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa

from nx_engine.contracts.security import UnderHoldError
from nx_engine.modules.serving.conversion import Sessions


def delete_old(session: Sessions, statements: Iterable[sa.Delete]) -> None:
    """Give one statement for each line or version. `security` refuses the ones that a legal hold
    protects (ADM-10). Those stay until the hold ends, and all others go."""
    for statement in statements:
        try:
            with session() as own:
                own.execute(statement)
        except UnderHoldError:
            continue
