"""Uses each case once: for training, or for testing, and never for both (TRC-6).

A case is a whole conversation. Conversations that ask nearly the same form a group, which has
one side. When a new conversation ties two groups:

* Free groups become one. When one of them has a side, all of it follows.
* When one is for training and another one for testing, the new conversation is kept out, because
  it can be used for neither. The two groups stay as they are.

A side is given by a person, or by the first use. It can be changed until the first use.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import batched

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, Actor
from nx_engine.contracts.traces import (
    CaseSide,
    CaseTakenError,
    TraceNotFoundError,
    TracesError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.alike import (
    Mark,
    mark,
    prompts_of,
    prompts_of_requests,
    texts_to_compare,
)
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.marks import SIDES, groups_like, remember
from nx_engine.modules.traces.models import ConversationRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.shape import from_row, said_by_user

_NAMES = {CaseSide.TRAINING: "training", CaseSide.TESTING: "testing"}
_AT_ONCE = 500
_COMPARED_AT_ONCE = 50
"""Conversations that are compared in one step, so that nobody waits long for the database."""
MOST_TO_WAIT_FOR = 2_000
"""New conversations that a person waits for (proposed). It takes about ten seconds."""


class CaseUsedError(TracesError):
    code = "traces.case_used"
    status = 409
    next_step = "Choose another case. This one stays where it is."


class NotComparedError(TracesError):
    code = "traces.not_compared"
    status = 409
    next_step = "Try again in a few minutes."


class CaseNotFoundError(TracesError):
    code = "traces.case_not_found"
    status = 404
    next_step = "Load the list again."


@dataclass(frozen=True, slots=True)
class Assigned:
    """What became of the chosen cases."""

    assigned: int = 0
    copies: int = 0
    """Near copies that follow them, and were not chosen."""
    already: int = 0
    """They had this side before."""
    taken: int = 0
    """They belong to the other side, or are kept out. Nothing was changed about them."""


@dataclass(frozen=True, slots=True)
class CaseGroup:
    """One case with those that ask nearly the same."""

    row: ConversationRow
    copies: int
    is_used: bool
    """One of them is in a dataset or in a test set, so the side is final."""


@dataclass(frozen=True, slots=True)
class CaseNumbers:
    """How many cases there are by side. Those without any trace left are counted apart."""

    here: Mapping[CaseSide, int]
    used: Mapping[CaseSide, int]
    gone: Mapping[CaseSide, int]
    """Their texts were deleted. The side stays, so no near copy gets to the other one."""
    by_agent: Mapping[str, Mapping[CaseSide, int]]
    not_compared: int
    """They wait for the comparison with the others. It runs every minute, and before each
    sample and each decision."""


@dataclass(slots=True)
class _Followed:
    counts: Counter[CaseSide] = field(default_factory=Counter)

    def note(self, side: CaseSide, count: int = 1) -> None:
        if count:
            self.counts[side] += count


class Cases:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports
        self._turn = threading.RLock()
        """Two decisions at the same time could each see a free case."""

    # Comparing

    def compare_new(self, project_id: str | None = None) -> int:
        """Compares every conversation that has a new request with the others. Gives how many."""
        done = 0
        while True:
            with self._turn:
                rows = self._waiting(project_id)
                for project in dict.fromkeys(row.project_id for row in rows):
                    self._compare(project, [row for row in rows if row.project_id == project])
            done += len(rows)
            if len(rows) < _COMPARED_AT_ONCE:
                return done

    def compare_soon(self, project_id: str) -> None:
        """Compares the rest now, for somebody who waits for it at a screen."""
        waiting = self.numbers(project_id).not_compared
        if waiting > MOST_TO_WAIT_FOR:
            raise NotComparedError(
                f"The app still compares {waiting:,} new cases with the others, to find near "
                "copies."
            )
        self.compare_new(project_id)

    def _waiting(self, project_id: str | None) -> list[ConversationRow]:
        found = (
            select(ConversationRow)
            .where(ConversationRow.compared < ConversationRow.requests)
            .order_by(ConversationRow.first_at, ConversationRow.id)
            .limit(_COMPARED_AT_ONCE)
        )
        if project_id is not None:
            found = found.where(ConversationRow.project_id == project_id)
        with self._ports.read_session() as session:
            return list(session.scalars(found))

    def _compare(self, project_id: str, rows: Sequence[ConversationRow]) -> None:
        prompts = self._prompts([row.id for row in rows])
        marks = {
            row.id: [mark(project_id, text) for text in texts_to_compare(prompts.get(row.id, []))]
            for row in rows
        }
        followed = _Followed()
        with self._ports.session() as session:
            for seen in rows:
                row = session.get(ConversationRow, seen.id, with_for_update=True)
                if row is None:
                    continue  # Deleted a moment ago.
                self._place(session, row, marks[row.id], followed)
                # A request that came since then is looked at in the next round.
                row.compared = seen.requests
                session.flush()
            if followed.counts:
                self._ports.security.audit.record(
                    "traces.cases_followed",
                    "project",
                    project_id,
                    {f"{side.value}_count": count for side, count in followed.counts.items()},
                    project_id=project_id,
                    actor=THE_APP,
                    session=session,
                )

    def _prompts(self, conversation_ids: Sequence[str]) -> dict[str, list[str]]:
        """What the user had said up to each request, by conversation."""
        said: dict[str, list[list[str]]] = {}
        rows = (
            select(TraceRow.conversation_id, TraceRow.messages)
            .where(TraceRow.conversation_id.in_(conversation_ids))
            .order_by(TraceRow.at, TraceRow.id)
        )
        with self._ports.read_session() as session:
            for conversation_id, messages in session.execute(rows):
                said.setdefault(conversation_id, []).append(said_by_user(map(from_row, messages)))
        return {id_: prompts_of_requests(requests) for id_, requests in said.items()}

    def _place(
        self, session: Session, row: ConversationRow, marks: Sequence[Mark], followed: _Followed
    ) -> None:
        """Puts one conversation into its group."""
        if row.side == CaseSide.KEPT_OUT:
            return
        if row.side == CaseSide.FREE and row.compared:
            # It may ask something else by now, so it begins anew.
            row.group_id = new_id()
        groups = groups_like(session, row.project_id, marks, but_not=row.id)
        sides = {side for side in groups.values() if side in SIDES}
        mine = {CaseSide(row.side)} if row.side in SIDES else set()
        if len(sides | mine) > 1:
            if row.used_for is None:
                row.group_id = new_id()
            row.side, row.side_at, row.side_by = CaseSide.KEPT_OUT, self._ports.now(), None
            followed.note(CaseSide.KEPT_OUT)
            return
        remember(session, row, marks)
        groups.pop(row.group_id, None)
        side = next(iter(sides | mine), CaseSide.FREE)
        # The first group keeps its name: IDs begin with the time.
        together = [row.group_id, *(it for it, its in groups.items() if its in {side, "free"})]
        if len(together) == 1:
            return
        target = min(together)
        if side in SIDES:
            following = _in_groups(together), ConversationRow.side == CaseSide.FREE
            changed = session.execute(
                update(ConversationRow)
                .where(*following)
                .values(side=side, side_at=self._ports.now(), side_by=None)
            )
            followed.note(side, changed.rowcount)  # type: ignore[attr-defined]
        session.execute(update(ConversationRow).where(_in_groups(together)).values(group_id=target))
        session.expire_all()

    # Deciding

    def assign(
        self, project_id: str, case_ids: Sequence[str], side: CaseSide, actor: Actor | None = None
    ) -> Assigned:
        """A person gives these cases a side. Those of the other side stay as they are."""
        _check_side(side)
        wanted = list(dict.fromkeys(case_ids))
        with self._turn:
            self.compare_soon(project_id)
            with self._ports.session() as session:
                rows = _load(session, project_id, wanted)
                free = [row for row in rows if row.side == CaseSide.FREE]
                already = sum(row.side == side for row in rows)
                done = Assigned(
                    assigned=len(free),
                    copies=self._give(session, free, side, actor) - len(free),
                    already=already,
                    taken=len(rows) - len(free) - already,
                )
                if free:
                    self._ports.security.audit.record(
                        "traces.cases_assigned",
                        "project",
                        project_id,
                        {
                            "side": side.value,
                            "case_count": done.assigned,
                            "near_copy_count": done.copies,
                            "left_alone_count": done.taken,
                        },
                        project_id=project_id,
                        actor=actor,
                        session=session,
                    )
        return done

    def change(
        self, project_id: str, case_id: str, side: CaseSide, reason: str, actor: Actor | None = None
    ) -> int:
        """Another side for a case and its near copies, as long as none of them was used.
        Gives how many conversations have changed."""
        words = " ".join(reason.split())
        if not words:
            raise TracesError("There is no reason.", next_step="Write why you change it.")
        if side == CaseSide.KEPT_OUT:
            raise TracesError("Only the app keeps cases out.", next_step="Choose another side.")
        with self._turn:
            self.compare_soon(project_id)
            with self._ports.session() as session:
                [row] = _load(session, project_id, [case_id])
                if row.side == CaseSide.KEPT_OUT:
                    raise CaseUsedError(
                        "This case asks nearly the same as one for training and as one for "
                        "testing. So it can be used for neither."
                    )
                if row.side == side:
                    return 0
                group = list(session.scalars(_rows(ConversationRow.group_id == row.group_id)))
                if any(it.used_at is not None for it in group):
                    raise CaseUsedError(
                        f"This case or a near copy of it was used for {_NAMES[CaseSide(row.side)]}"
                        " already."
                    )
                before = row.side
                now = self._ports.now() if side != CaseSide.FREE else None
                who = self._name(actor) if side != CaseSide.FREE else None
                for it in group:
                    it.side, it.side_at = side, now
                    it.side_by = who if it.id == case_id else None
                self._ports.security.audit.record(
                    "traces.case_changed",
                    "trace_case",
                    case_id,
                    {
                        "old_side": before,
                        "new_side": side.value,
                        "conversation_count": len(group),
                        "reason": words[:200],
                    },
                    project_id=project_id,
                    actor=actor,
                    session=session,
                )
                return len(group)

    def use_for(self, trace_ids: Sequence[str], side: CaseSide, *, used_by: str) -> None:
        """See ``contracts/traces.py``."""
        _check_side(side)
        wanted = list(dict.fromkeys(trace_ids))
        with self._turn:
            conversations, project_ids = self._conversations_of(wanted)
            for project_id in project_ids:
                self.compare_new(project_id)
            with self._ports.session() as session:
                rows = {
                    row.id: row
                    for some in batched(sorted(set(conversations.values())), _AT_ONCE)
                    for row in session.scalars(_rows(ConversationRow.id.in_(some)))
                }
                taken = [
                    trace_id
                    for trace_id in wanted
                    if (row := rows.get(conversations[trace_id])) is None
                    or row.side not in {CaseSide.FREE, side}
                ]
                if taken:
                    count = "One of these cases is" if len(taken) == 1 else f"{len(taken):,} are"
                    raise CaseTakenError(
                        f"{count} not for {_NAMES[side]}. A case that was used for the other side, "
                        "or asks nearly the same as one, can never be used here.",
                        taken,
                    )
                free = [row for row in rows.values() if row.side == CaseSide.FREE]
                self._give(session, free, side, None)
                now = self._ports.now()
                new = Counter[str]()
                for row in rows.values():
                    if row.used_at is None:
                        row.used_for, row.used_at, row.used_by = side, now, used_by[:200]
                        new[row.project_id] += 1
                for project_id, count_of in new.items():
                    self._ports.security.audit.record(
                        "traces.cases_used",
                        "project",
                        project_id,
                        {"side": side.value, "case_count": count_of, "used_by": used_by[:200]},
                        project_id=project_id,
                        session=session,
                    )

    def _give(
        self,
        session: Session,
        rows: Sequence[ConversationRow],
        side: CaseSide,
        actor: Actor | None,
    ) -> int:
        """Gives free cases and their near copies a side. Gives how many it were in all."""
        if not rows:
            return 0
        now, who = self._ports.now(), self._name(actor)
        total = 0
        for some in batched(sorted({row.group_id for row in rows}), _AT_ONCE):
            changed = session.execute(
                update(ConversationRow)
                .where(_in_groups(some), ConversationRow.side == CaseSide.FREE)
                .values(side=side, side_at=now)
            )
            total += changed.rowcount  # type: ignore[attr-defined]
        for some_rows in batched(rows, _AT_ONCE):
            session.execute(
                update(ConversationRow)
                .where(ConversationRow.id.in_([row.id for row in some_rows]))
                .values(side_by=who)
            )
        session.expire_all()
        return total

    def _name(self, actor: Actor | None) -> str:
        return (actor or self._ports.security.identity.current()).name

    def _conversations_of(self, trace_ids: Sequence[str]) -> tuple[dict[str, str], list[str]]:
        found: dict[str, str] = {}
        project_ids: set[str] = set()
        with self._ports.read_session() as session:
            for some in batched(trace_ids, _AT_ONCE):
                rows = session.execute(
                    select(TraceRow.id, TraceRow.conversation_id, TraceRow.project_id).where(
                        TraceRow.id.in_(some), is_shown(self._ports.now())
                    )
                )
                for trace_id, conversation_id, project_id in rows:
                    found[trace_id] = conversation_id
                    project_ids.add(project_id)
        if len(found) < len(trace_ids):
            raise TraceNotFoundError(
                f"{len(trace_ids) - len(found):,} of these traces are not here any more."
            )
        return found, sorted(project_ids)

    # Looking

    def sides_like(
        self, project_id: str, conversations: Sequence[Sequence[str]]
    ) -> dict[int, frozenset[CaseSide]]:
        """See ``contracts/traces.py``."""
        used = select(ConversationRow.id).where(
            ConversationRow.project_id == project_id, ConversationRow.side.in_(SIDES)
        )
        with self._ports.read_session() as session:
            if session.scalars(used.limit(1)).first() is None:
                return {}  # Most projects have no such case, and a dataset has many rows.
        self.compare_new(project_id)
        found: dict[int, frozenset[CaseSide]] = {}
        with self._ports.read_session() as session:
            for place, said in enumerate(conversations):
                texts = texts_to_compare(prompts_of(said))
                marks = [mark(project_id, text) for text in texts]
                sides = set(groups_like(session, project_id, marks).values())
                if taken := sides.intersection(SIDES):
                    found[place] = frozenset(taken)
        return found

    def numbers(self, project_id: str) -> CaseNumbers:
        shown = (
            select(TraceRow.id)
            .where(TraceRow.conversation_id == ConversationRow.id, is_shown(self._ports.now()))
            .exists()
        )
        mine = ConversationRow.project_id == project_id
        cases = (
            select(
                ConversationRow.agent_id,
                ConversationRow.side,
                ConversationRow.used_for,
                shown.label("is_here"),
            )
            .where(mine)
            .subquery()
        )
        parts = (cases.c.agent_id, cases.c.side, cases.c.is_here)
        by_side = select(*parts, func.count(), func.count(cases.c.used_for)).group_by(*parts)
        here: Counter[CaseSide] = Counter()
        gone: Counter[CaseSide] = Counter()
        used: Counter[CaseSide] = Counter()
        agents: dict[str, Counter[CaseSide]] = {}
        with self._ports.read_session() as session:
            for agent_id, name, is_here, number, times_used in session.execute(by_side):
                side = CaseSide(name)
                used[side] += times_used
                if is_here:
                    here[side] += number
                    agents.setdefault(agent_id, Counter())[side] += number
                elif side in SIDES:
                    gone[side] += number
            waiting = session.scalar(
                select(func.count()).where(
                    mine, ConversationRow.compared < ConversationRow.requests
                )
            )
        return CaseNumbers(+here, +used, +gone, agents, waiting or 0)

    def group_of(self, case_id: str) -> CaseGroup:
        with self._ports.read_session() as session:
            row = session.get(ConversationRow, case_id)
            if row is None:
                raise CaseNotFoundError("This case is not here any more.")
            count, used = session.execute(
                select(func.count(), func.count(ConversationRow.used_for)).where(
                    ConversationRow.group_id == row.group_id
                )
            ).one()
        return CaseGroup(row, count - 1, used > 0)


def _check_side(side: CaseSide) -> None:
    if side not in SIDES:
        raise ValueError("a case is used for training or for testing")


def _rows(*which: ColumnElement[bool]):  # type: ignore[no-untyped-def]
    return select(ConversationRow).where(*which).with_for_update()


def _in_groups(group_ids: Iterable[str]) -> ColumnElement[bool]:
    return ConversationRow.group_id.in_(list(group_ids))


def _load(session: Session, project_id: str, case_ids: Sequence[str]) -> list[ConversationRow]:
    found = [
        row
        for some in batched(case_ids, _AT_ONCE)
        for row in session.scalars(
            _rows(ConversationRow.id.in_(some), ConversationRow.project_id == project_id)
        )
    ]
    if len(found) < len(case_ids):
        missing = len(case_ids) - len(found)
        raise CaseNotFoundError(f"{missing:,} of these cases are not here any more.")
    return found


__all__ = [
    "Assigned",
    "CaseGroup",
    "CaseNotFoundError",
    "CaseNumbers",
    "CaseUsedError",
    "Cases",
    "NotComparedError",
]
