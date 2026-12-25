"""Chooses cases by chance, so that the same choice can be made again (TRC-2).

Each free case that fits the filter gets a number from the seed and its own ID, and the smallest
numbers are taken. So the same filter, seed and data give the same sample, on every computer.
Of cases that ask nearly the same, only one is taken.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum

from sqlalchemy import delete, select

from nx_engine.contracts.security import Actor
from nx_engine.contracts.traces import CaseSide, TraceFilter, TracesError
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.cases import Cases
from nx_engine.modules.traces.filters import filter_from, filter_to
from nx_engine.modules.traces.models import ConversationRow, SampleRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.reading import fits

MOST_CASES = 5_000
"""In one sample (proposed). A person cannot look at more, and a list with more is slow."""
KEPT_SAMPLES = 100


class SampleNotFoundError(TracesError):
    code = "traces.sample_not_found"
    status = 404
    next_step = "Open the list of samples again."


class NothingToSampleError(TracesError):
    code = "traces.nothing_to_sample"
    next_step = "Choose a wider filter, or wait for more traces."


class BalanceBy(StrEnum):
    """What a balanced sample takes about as many cases of."""

    AGENT = "agent"
    MODEL = "model"
    VERSION = "version"
    OUTCOME = "outcome"
    TASK = "task"


_COLUMNS = {
    BalanceBy.AGENT: TraceRow.agent_id,
    BalanceBy.MODEL: TraceRow.model,
    BalanceBy.VERSION: TraceRow.version_id,
    BalanceBy.OUTCOME: TraceRow.state,
    BalanceBy.TASK: TraceRow.task,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class SampleWish:
    where: TraceFilter
    size: int
    balance_by: BalanceBy | None = None
    """None takes every case with the same chance."""
    seed: int | None = None
    """None: the app takes one by chance, and keeps it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SamplePart:
    """What a sample took of one agent, model or outcome."""

    value: str
    """Empty for cases without one."""
    available: int
    """Free cases that fit, without their near copies."""
    taken: int


class Samples:
    def __init__(self, ports: Ports, cases: Cases) -> None:
        self._ports = ports
        self._cases = cases

    def make(self, project_id: str, wish: SampleWish, actor: Actor | None = None) -> SampleRow:
        if not 1 <= wish.size <= MOST_CASES:
            raise TracesError(
                f"A sample can have from 1 to {MOST_CASES:,} cases.",
                next_step="Choose another size.",
            )
        self._cases.compare_soon(project_id)
        seed = wish.seed if wish.seed is not None else secrets.randbelow(1_000_000)
        where = replace(wish.where, project_id=project_id, sides=frozenset({CaseSide.FREE}))
        found, copies = self._free(where, wish.balance_by, seed)
        if not found:
            raise NothingToSampleError("No free case fits this filter.")
        picked, parts = _choose(found, wish.size, wish.balance_by is not None)
        who = actor or self._ports.security.identity.current()
        row = SampleRow(
            id=new_id(),
            project_id=project_id,
            wanted=filter_to(where),
            size=wish.size,
            balance_by=wish.balance_by,
            seed=seed,
            available=len(found),
            copies=copies,
            parts=[asdict(part) for part in parts],
            picked=[[it.case_id, it.trace_id] for it in picked],
            made_by=who.name,
            made_at=self._ports.now(),
        )
        with self._ports.session() as session:
            session.add(row)
            self._ports.security.audit.record(
                "traces.sample_made",
                "trace_sample",
                row.id,
                {"case_count": len(picked), "available_count": len(found), "seed": seed},
                project_id=project_id,
                actor=actor,
                session=session,
            )
            old = (
                select(SampleRow.id)
                .where(SampleRow.project_id == project_id)
                .order_by(SampleRow.made_at.desc(), SampleRow.id.desc())
                .offset(KEPT_SAMPLES)
            )
            session.flush()
            session.execute(delete(SampleRow).where(SampleRow.id.in_(list(session.scalars(old)))))
        return row

    def rows(self, project_id: str) -> Sequence[SampleRow]:
        """The newest first."""
        found = (
            select(SampleRow)
            .where(SampleRow.project_id == project_id)
            .order_by(SampleRow.made_at.desc(), SampleRow.id.desc())
        )
        with self._ports.read_session() as session:
            return list(session.scalars(found))

    def row(self, sample_id: str) -> SampleRow:
        with self._ports.read_session() as session:
            row = session.get(SampleRow, sample_id)
        if row is None:
            raise SampleNotFoundError("This sample is not here any more.")
        return row

    def _free(
        self, where: TraceFilter, balance_by: BalanceBy | None, seed: int
    ) -> tuple[list[_Found], int]:
        """The free cases that fit, one of each group of near copies, by their number. Also how
        many near copies were left out."""
        value = _COLUMNS[balance_by] if balance_by is not None else TraceRow.agent_id
        rows = (
            select(TraceRow.id, TraceRow.conversation_id, ConversationRow.group_id, value)
            .join(ConversationRow, ConversationRow.id == TraceRow.conversation_id)
            .where(*fits(where, self._ports.now()))
            .order_by(TraceRow.at, TraceRow.id)
        )
        newest: dict[str, _Found] = {}
        with self._ports.read_session() as session:
            for trace_id, case_id, group_id, its_value in session.execute(rows):
                # Of a talk with several requests that fit, the last one speaks for it.
                newest[case_id] = _Found(case_id, trace_id, group_id, its_value or "")
        ordered = sorted(newest.values(), key=lambda it: _number(seed, it.case_id))
        one_each: dict[str, _Found] = {}
        for it in ordered:
            one_each.setdefault(it.group_id, it)
        return list(one_each.values()), len(ordered) - len(one_each)


@dataclass(frozen=True, slots=True)
class _Found:
    case_id: str
    trace_id: str
    group_id: str
    value: str


def _number(seed: int, case_id: str) -> tuple[bytes, str]:
    return hashlib.sha256(f"{seed}/{case_id}".encode()).digest(), case_id


def _choose(
    found: Sequence[_Found], size: int, is_balanced: bool
) -> tuple[list[_Found], list[SamplePart]]:
    parts: dict[str, list[_Found]] = {}
    for it in found:
        parts.setdefault(it.value, []).append(it)
    if is_balanced:
        shares = even_shares({value: len(its) for value, its in parts.items()}, size)
        chosen = {it.case_id for value, its in parts.items() for it in its[: shares[value]]}
        picked = [it for it in found if it.case_id in chosen]
    else:
        picked = list(found[:size])
    taken = {value: sum(it.value == value for it in picked) for value in parts}
    report = [
        SamplePart(value=value, available=len(its), taken=taken[value])
        for value, its in sorted(parts.items(), key=lambda part: (-len(part[1]), part[0]))
    ]
    return picked, report


def even_shares(available: Mapping[str, int], size: int) -> dict[str, int]:
    """As many of each as of the others. What one of them does not have, the others give."""
    shares = dict.fromkeys(available, 0)
    left = min(size, sum(available.values()))
    # The smallest first, so that what it lacks goes to all the others.
    waiting = sorted(available, key=lambda value: (available[value], value))
    while waiting:
        value = waiting.pop(0)
        shares[value] = min(available[value], left // (len(waiting) + 1))
        left -= shares[value]
    return shares


def in_words(row: SampleRow, names: Mapping[str, str]) -> str | None:
    """What a balanced sample did when the traffic comes mostly from one side."""
    if row.balance_by is None or len(row.parts) < 2:
        return None
    parts = [SamplePart(**part) for part in row.parts]
    all_there, all_taken = sum(it.available for it in parts), sum(it.taken for it in parts)
    first = parts[0]
    share, taken = first.available / all_there, first.taken / all_taken
    said = (
        f"{_name(first, names)} has {share:.0%} of the free cases, and {taken:.0%} of the sample."
    )
    short = [it for it in parts if it.taken == it.available and it.taken < first.taken]
    if not short:
        return said
    listed = ", ".join(f"{_name(it, names)} ({it.available:,})" for it in short[:5])
    more = f" and {len(short) - 5:,} more" if len(short) > 5 else ""
    return f"{said} All cases were taken of {listed}{more}, because there are no more."


def _name(part: SamplePart, names: Mapping[str, str]) -> str:
    return f"“{names.get(part.value, part.value)}”" if part.value else "“Not known”"


def made_with(row: SampleRow) -> tuple[TraceFilter, BalanceBy | None]:
    return filter_from(row.wanted), BalanceBy(row.balance_by) if row.balance_by else None


type Picked = tuple[str, str]
"""The case, and its trace that fitted the filter."""


def picked_of(row: SampleRow) -> list[Picked]:
    return [(case_id, trace_id) for case_id, trace_id in row.picked]


__all__ = [
    "MOST_CASES",
    "BalanceBy",
    "NothingToSampleError",
    "SampleNotFoundError",
    "SamplePart",
    "SampleWish",
    "Samples",
    "even_shares",
    "in_words",
    "made_with",
    "picked_of",
]
