"""Running sums of the decision log, so that a month of millions of requests adds up at once (NFR-8).

Each time the ledger knows 10,000 more entries, they are added up by the hour. The entries stay. A total then
reads the sums of the full hours, the entries at both ends of the period, and the newest entries, which are in no
sum yet. See ``log_queries.places``. A small log has no sums, and is read as it is.

A sum never changes. When one of its entries changes or goes, a row with the opposite numbers takes it out.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import ColumnElement, Integer, Select, cast, func, insert, literal, select
from sqlalchemy.orm import Session

from nx_engine.core.sql import start_of_hour
from nx_engine.modules.router.log_queries import ADDED_UP, REQUESTS, WITHOUT_TOKENS
from nx_engine.modules.router.models import GATEWAY_ROW, DecisionRow, GatewayRow, LogSumRow
from nx_engine.modules.router.parts import Parts

#: Entries for each group of sums. A total reads at most as many entries that are in no sum yet (proposed).
GROUP = 10_000

ALIKE = (
    "project_id",
    "agent_id",
    "key_id",
    "task",
    "unknown_task",
    "policy_version_id",
    "target_id",
    "line_id",
    "version_id",
    "kind",
    "result",
    "currency",
    "is_test",
    "rollout_id",
    "hard_case",
    "signal",
)
"""The columns that are the same for all entries of one sum."""
NAMES = ("at", *ALIKE, "requests", "requests_without_tokens", *ADDED_UP)


def sums_of(which: ColumnElement[bool], *more: Any, sign: int = 1) -> Select[Any]:
    """The sums of these entries by the hour, in the order of ``NAMES``."""
    hour = start_of_hour(DecisionRow.at)
    columns = [getattr(DecisionRow, name) for name in ALIKE]
    numbers = (REQUESTS, WITHOUT_TOKENS, *(getattr(DecisionRow, name) for name in ADDED_UP))
    sums = (func.coalesce(func.sum(number), 0) * sign for number in numbers)
    return select(hour, *columns, *sums, *more).where(which).group_by(hour, *columns)


def _add(session: Session, which: ColumnElement[bool], position: int, sign: int = 1) -> None:
    query = sums_of(which, cast(literal(position), Integer), sign=sign)
    session.execute(insert(LogSumRow).from_select([*NAMES, "position"], query))


def take_out(session: Session, which: ColumnElement[bool]) -> None:
    """Call it before these entries change or go."""
    _again(session, which, -1)


def put_back(session: Session, which: ColumnElement[bool]) -> None:
    """Call it after these entries have changed."""
    session.flush()
    _again(session, which, 1)


def _again(session: Session, which: ColumnElement[bool], sign: int) -> None:
    done = locked(session).summed_position
    if done:
        _add(session, which & (DecisionRow.position <= done), done, sign)


def locked(session: Session) -> GatewayRow:
    """Whoever adds up entries, changes them or takes them away holds this row until the end. On PostgreSQL, an
    entry could otherwise go while it is being added up, and would count twice from then on."""
    return session.get_one(GatewayRow, GATEWAY_ROW, with_for_update=True)


class LogSums:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    def catch_up(self, *, may_go_on: Callable[[], bool] = lambda: True) -> None:
        """Safe at any time, also after a crash: the sums and how far they go are saved together."""
        while may_go_on() and self._add_group():
            pass

    def _add_group(self) -> bool:
        """True when there may be more."""
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            if gateway is None:
                return False
            # The cost of an entry is known when the ledger has it.
            waits = DecisionRow.position > gateway.summed_position
            has_cost = DecisionRow.position <= gateway.ledger_position
            found = select(DecisionRow.position).where(waits, has_cost)
            last = session.scalar(found.order_by(DecisionRow.position).offset(GROUP - 1).limit(1))
        if last is None:
            return False
        with self._parts.session() as session:
            gateway = locked(session)
            new = DecisionRow.position.between(gateway.summed_position + 1, last)
            _add(session, new, last)
            gateway.summed_position = last
        return True
