"""Watches the limits of a move: which requests count, and what they say (RTR-13).

The log counts each request of the new model once, in the transaction that stores it. The
cost comes from the ledger a moment later, and the score from a judge. So a value can be
missing, and a limit that nobody can measure is never a kept one.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Select, delete, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import PICOS_PER_MICRO, Money
from nx_engine.modules.router.models import (
    DecisionRow,
    RolloutLimitRow,
    RolloutRequestRow,
)
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollout_limits import (
    COMES_WITHIN,
    LimitAction,
    LimitKind,
    LimitState,
    Reading,
    RolloutLimit,
    Seen,
    in_words,
    read,
)

#: Some of the newest requests may have no value yet.
_LOOK_AT = 3

#: The scoring of a move is one job for the ledger, so one budget limits it.
_JOB = "rollout:"


def scoring_job(rollout_id: str) -> str:
    return f"{_JOB}{rollout_id}"


class Score(StrEnum):
    WAITING = "waiting"
    GOOD = "good"
    BAD = "bad"
    NOT_SCORED = "not_scored"


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchedLimit:
    """A limit with what was measured in the present step."""

    limit: RolloutLimit
    state: LimitState
    value: float | None
    measured: int
    over_since: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Breach:
    """A limit that makes the app act now."""

    kind: LimitKind
    action: LimitAction
    words: str
    """The value and the limit, in one or two sentences."""
    since: datetime | None
    """None: the value is missing."""
    threshold: float
    value: float | None


def add_limits(session: Session, rollout_id: str, limits: Sequence[RolloutLimit]) -> None:
    for limit in limits:
        session.add(
            RolloutLimitRow(
                rollout_id=rollout_id,
                kind=limit.kind,
                settings=_as_text(limit),
                state=LimitState.TOO_FEW,
                value=None,
                measured=0,
                over_since=None,
            )
        )


def begin_step(session: Session, rollout_id: str) -> None:
    """What was measured before belongs to another share, so it says nothing here."""
    session.execute(delete(RolloutRequestRow).where(RolloutRequestRow.rollout_id == rollout_id))
    session.execute(
        update(RolloutLimitRow)
        .where(RolloutLimitRow.rollout_id == rollout_id)
        .values(state=LimitState.TOO_FEW, value=None, measured=0, over_since=None)
    )


def end_watch(session: Session, rollout_id: str) -> None:
    """The last values stay, and the requests go. The log still has them."""
    session.execute(delete(RolloutRequestRow).where(RolloutRequestRow.rollout_id == rollout_id))


def note_request(
    session: Session, rollout_id: str, step: int, entry: Mapping[str, Any], answered: bool | None
) -> None:
    """A request of the new share, in the transaction that stores its entry."""
    if session.scalar(_limits(rollout_id).limit(1)) is None:
        return
    sample = (entry.get("details") or {}).get("sample")
    session.add(
        RolloutRequestRow(
            id=entry["id"],
            rollout_id=rollout_id,
            step=step,
            at=datetime.fromisoformat(entry["at"]),
            is_answered=answered,
            total_ms=entry["total_ms"],
            score=None if sample is None else _SCORE_OF_SAMPLE[sample],
        )
    )


#: What the gateway says about the sample, see ``nx_gateway.shadow``.
_SCORE_OF_SAMPLE = {"kept": Score.WAITING, "no_text": Score.NOT_SCORED}


def limits_of(session: Session, rollout_id: str) -> tuple[WatchedLimit, ...]:
    rows = {row.kind: row for row in session.scalars(_limits(rollout_id))}
    return tuple(
        WatchedLimit(
            limit=_limit(row),
            state=LimitState(row.state),
            value=row.value,
            measured=row.measured,
            over_since=row.over_since,
        )
        for kind in LimitKind
        if (row := rows.get(kind)) is not None
    )


class RolloutWatch:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    def look(self, rollout_id: str, step: int, name: str) -> list[Breach]:
        """Measure each limit now. Returns those that make the app act, the strongest first.
        ``name`` is that of the new model."""
        now, found = self._parts.clock(), []
        with self._parts.read_session() as session:
            limits = limits_of(session, rollout_id)
            readings = [
                (one, read(one.limit, _seen(session, rollout_id, step, one.limit, now), now))
                for one in limits
            ]
        for one, reading in readings:
            is_over = reading.state is LimitState.OVER
            since = (one.over_since or now) if is_over else None
            self._keep(rollout_id, one, reading, since)
            newest, least = reading.still_over_at, timedelta(minutes=one.limit.minutes)
            # Between requests, not on the clock: a peak before a quiet hour stays a peak.
            lasted = since is not None and newest is not None and newest - since >= least
            missing = reading.state is LimitState.NOT_MEASURED
            if missing or lasted or (newest is not None and not least):
                found.append(
                    Breach(
                        kind=one.limit.kind,
                        action=LimitAction.HOLD if missing else one.limit.action,
                        words=in_words(one.limit, reading, name),
                        since=since,
                        threshold=one.limit.threshold,
                        value=None if missing else reading.value,
                    )
                )
        # Sorting keeps the order of the kinds among equal ones.
        return sorted(found, key=lambda breach: -breach.action.strength)

    def _keep(
        self, rollout_id: str, before: WatchedLimit, reading: Reading, since: datetime | None
    ) -> None:
        """Written only when something is new, because this runs every few seconds."""
        new = (reading.state, reading.value, reading.measured, since)
        if new == (before.state, before.value, before.measured, before.over_since):
            return
        with self._parts.session() as session:
            row = session.get_one(RolloutLimitRow, (rollout_id, before.limit.kind))
            row.state, row.value, row.measured, row.over_since = new

    # The scores

    def scored(self, request_id: str, is_good: bool | None) -> bool:
        """False when the log does not have this request yet, or its step is over."""
        score = Score.NOT_SCORED if is_good is None else Score.GOOD if is_good else Score.BAD
        with self._parts.session() as session:
            row = session.get(RolloutRequestRow, request_id)
            if row is None:
                return False
            row.score = score
            return True


def _limits(rollout_id: str) -> Select[RolloutLimitRow]:
    return select(RolloutLimitRow).where(RolloutLimitRow.rollout_id == rollout_id)


def _seen(
    session: Session, rollout_id: str, step: int, limit: RolloutLimit, now: datetime
) -> list[Seen]:
    """The newest requests that should have this value, the newest first."""
    row = RolloutRequestRow
    query = select(row).where(row.rollout_id == rollout_id, row.step == step)
    query = query.order_by(row.at.desc(), row.id.desc())
    late = row.at <= now - COMES_WITHIN[limit.kind]

    def newest(where: ColumnElement[bool]) -> list[RolloutRequestRow]:
        """With those whose value should be there by now, however many came after them."""
        found = [*session.scalars(query.where(where).limit(_LOOK_AT * limit.min_requests))]
        if COMES_WITHIN[limit.kind]:
            found += session.scalars(query.where(where, late).limit(_LOOK_AT * limit.min_requests))
        rows = {one.id: one for one in found}.values()
        return sorted(rows, key=lambda one: (one.at, one.id), reverse=True)

    match limit.kind:
        case LimitKind.QUALITY:
            values = {Score.GOOD: 1.0, Score.BAD: 0.0}
            return [
                Seen(
                    one.at,
                    values.get(Score(one.score or "")),
                    comes_later=one.score == Score.WAITING,
                )
                for one in newest(row.score.is_not(None))
            ]
        case LimitKind.ERRORS:
            rows = newest(row.is_answered.is_not(None))
            return [Seen(one.at, 0.0 if one.is_answered else 1.0) for one in rows]
        case LimitKind.TIME:
            return [Seen(one.at, one.total_ms) for one in newest(row.is_answered.is_(True))]
        case LimitKind.COST:
            rows = newest(row.is_answered.is_(True))
            costs = _costs(session, [one.id for one in rows], limit.currency)
            # A request that the log has let go says nothing.
            return [Seen(one.at, costs[one.id]) for one in rows if one.id in costs]


def _costs(session: Session, ids: Sequence[str], currency: str | None) -> dict[str, float | None]:
    """What each request cost, with an answer that nobody got because a stronger model took
    over. None when the ledger does not know one of its parts, or it is in another currency."""
    row = DecisionRow
    parts: dict[str, list[float | None]] = defaultdict(list)
    for start in range(0, len(ids), 500):
        some = ids[start : start + 500]
        query = select(row.id, row.part_of, row.cost_micros, row.cost_picos, row.currency)
        for one in session.execute(query.where(or_(row.id.in_(some), row.part_of.in_(some)))):
            known = one.cost_micros is not None and one.currency == currency
            cost = one.cost_micros * PICOS_PER_MICRO + (one.cost_picos or 0) if known else None
            parts[one.part_of or one.id].append(cost)
    return {
        name: None if None in costs else sum(cost for cost in costs if cost is not None)
        for name, costs in parts.items()
    }


def _as_text(limit: RolloutLimit) -> str:
    values = asdict(limit)
    if limit.budget is not None:
        values["budget"] = [limit.budget.total_picos, limit.budget.currency]
    return json.dumps(values)


def _limit(row: RolloutLimitRow) -> RolloutLimit:
    values = json.loads(row.settings)
    budget = values["budget"]
    values |= {
        "kind": LimitKind(values["kind"]),
        "action": LimitAction(values["action"]),
        "budget": Money.from_picos(*budget) if budget is not None else None,
    }
    return RolloutLimit(**values)
