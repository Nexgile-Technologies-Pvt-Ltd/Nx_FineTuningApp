"""The alerts of the watch on expensive models (RTR-17): what a person sees, and decides.

An alert only tells somebody. It never stops a request. A person says that the rise is
expected, and then it is no news any more, or that it was misuse.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.router import HardCaseOutcome, Result, RouterError, RouterNotFoundError
from nx_engine.contracts.security import THE_APP, Actor, AuditCategory, Details
from nx_engine.core.ids import new_id
from nx_engine.modules.router.models import (
    DecisionRow,
    KeyRow,
    PolicyActivationRow,
    PolicyRow,
    RolloutRow,
    RolloutStepRow,
    ShareAlertRow,
)
from nx_engine.modules.router.parts import Parts

#: Old alerts that the screen shows.
MOST_OLD = 50
#: The newest expensive requests of an alert, to say where they come from.
SAMPLE = 2_000
MOST_NAMES = 3
MOST_DIGESTS = 64
#: Something that happened so long before the rise can be its cause.
JUST_BEFORE = timedelta(hours=1)
#: A person called a share expected. A little more is no news either (proposed).
A_LITTLE_MORE = 0.05


class ShareAlertKind(StrEnum):
    SHARE = "share"
    """More of the requests than usual went to expensive models."""
    PASSAGE = "passage"
    """The same passage repeats in different questions, and nearly all of them went up."""


class ShareScope(StrEnum):
    KEY = "key"
    TASK = "task"
    ALL = "all"

    @property
    def rank(self) -> int:
        """The most exact one first."""
        return _RANKS[self]


_RANKS = {scope: number for number, scope in enumerate(ShareScope)}


class ShareAlertState(StrEnum):
    OPEN = "open"
    EXPECTED = "expected"
    """A person said that this is right. It is an exception from now on."""
    MISUSE = "misuse"
    WATCHED = "watched"
    """It was an exception, and is none any more."""


class ShareAlertError(RouterError):
    code = "router.share_alert_not_changed"
    next_step = "Load the list again."


@dataclass(frozen=True, slots=True)
class Named:
    """How many of the expensive requests looked at have this key, task or user."""

    id: str
    requests: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ShareFacts:
    """Where the newest expensive requests of an alert come from, and what can be the cause."""

    looked_at: int
    keys: tuple[Named, ...]
    tasks: tuple[Named, ...]
    users: tuple[Named, ...]
    """Digests. The app does not know who they are."""
    hard_cases: int
    """A rule for hard cases sent them up."""
    fallbacks: int
    """Another model failed before."""
    policy_number: int | None
    """This version of the policy became active just before."""
    move: tuple[str, str, int] | None
    """A task went to one of these models in steps: the task, the model, the percent."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ShareAlert:
    id: str
    kind: ShareAlertKind
    scope: ShareScope
    scope_id: str
    state: ShareAlertState
    began_at: datetime
    found_at: datetime
    last_at: datetime
    ended_at: datetime | None
    usual_share: float
    is_new: bool
    share: float
    highest_share: float
    requests: int
    expensive: int
    usual_per_hour: int
    allowed_share: float | None
    decided_at: datetime | None
    decided_by: str | None
    facts: ShareFacts


def series_is(row: ShareAlertRow) -> tuple[ColumnElement[bool], ...]:
    return (
        ShareAlertRow.kind == row.kind,
        ShareAlertRow.scope == row.scope,
        ShareAlertRow.scope_id == row.scope_id,
    )


class ShareAlerts:
    def __init__(self, parts: Parts, changed: Callable[[], None]) -> None:
        self._parts = parts
        self._changed = changed

    # What a person sees

    def open_ones(self) -> list[ShareAlert]:
        """Those that nobody decided about, the newest first."""
        return self._list(ShareAlertRow.state == ShareAlertState.OPEN)

    def decided(self) -> list[ShareAlert]:
        done = (ShareAlertState.MISUSE, ShareAlertState.WATCHED, ShareAlertState.EXPECTED)
        return self._list(ShareAlertRow.state.in_(done), most=MOST_OLD)

    def exceptions(self) -> list[ShareAlert]:
        """What is expected: the newest one for each key, task or passage."""
        found = self._list(ShareAlertRow.state == ShareAlertState.EXPECTED)
        newest: dict[tuple[str, ...], ShareAlert] = {}
        for alert in found:
            is_passage = alert.kind is ShareAlertKind.PASSAGE
            name = (alert.id,) if is_passage else (alert.scope, alert.scope_id)
            newest.setdefault(name, alert)
        return list(newest.values())

    def count_open(self) -> int:
        with self._parts.read_session() as session:
            query = select(func.count()).select_from(ShareAlertRow)
            return session.scalar(query.where(ShareAlertRow.state == ShareAlertState.OPEN)) or 0

    def _list(self, where: ColumnElement[bool], *, most: int | None = None) -> list[ShareAlert]:
        with self._parts.read_session() as session:
            query = (
                select(ShareAlertRow)
                .where(where)
                .order_by(ShareAlertRow.found_at.desc(), ShareAlertRow.id.desc())
            )
            return [_as_alert(session, row) for row in session.scalars(query.limit(most))]

    # What a person decides

    def expect(self, alert_id: str) -> None:
        """One click: this is no news, and stays none."""
        with self._parts.session() as session:
            row = _row(session, alert_id)
            if row.state == ShareAlertState.EXPECTED:
                return
            if row.kind == ShareAlertKind.SHARE:
                share = max(row.highest_share, row.expensive / max(1, row.requests))
                row.allowed_share = min(1.0, share + A_LITTLE_MORE)
            self._decide(session, row, ShareAlertState.EXPECTED, "router.share_rise_expected")
            row.ended_at = row.ended_at or row.decided_at
        if row.kind == ShareAlertKind.PASSAGE:
            self._changed()

    def call_misuse(self, alert_id: str) -> None:
        """The alert is dealt with. Its requests never count as usual."""
        with self._parts.session() as session:
            row = _row(session, alert_id)
            if row.state == ShareAlertState.MISUSE:
                return
            was_expected = row.state == ShareAlertState.EXPECTED
            row.allowed_share = None
            self._decide(session, row, ShareAlertState.MISUSE, "router.share_rise_misuse")
        if was_expected and row.kind == ShareAlertKind.PASSAGE:
            self._changed()

    def watch_again(self, alert_id: str) -> None:
        """End an exception."""
        with self._parts.session() as session:
            row = _row(session, alert_id)
            if row.state != ShareAlertState.EXPECTED:
                raise ShareAlertError("This alert is no exception.")
            rows = [row]
            if row.kind == ShareAlertKind.SHARE:
                query = select(ShareAlertRow).where(
                    *series_is(row), ShareAlertRow.state == ShareAlertState.EXPECTED
                )
                rows = list(session.scalars(query))
            for one in rows:
                one.state = ShareAlertState.WATCHED
            self._record(session, "router.share_watched_again", row)
        if row.kind == ShareAlertKind.PASSAGE:
            self._changed()

    def _decide(
        self, session: Session, row: ShareAlertRow, state: ShareAlertState, action: str
    ) -> None:
        row.state, row.decided_at = state, self._parts.clock()
        row.decided_by = self._parts.security.identity.current().name
        self._record(session, action, row)

    # What the watch writes

    def add(self, session: Session, row: ShareAlertRow) -> None:
        session.add(row)
        session.flush()
        self._record(session, "router.share_alert_found", row, actor=THE_APP)

    def _record(
        self, session: Session, action: str, row: ShareAlertRow, *, actor: Actor | None = None
    ) -> None:
        details: Details = {
            "kind": row.kind,
            "scope": row.scope,
            "scope_id": row.scope_id[:300],
            "began_at": row.began_at.isoformat(),
            "requests": row.requests,
            "expensive": row.expensive,
            "usual_percent": round(100 * row.usual_share),
            "allowed_percent": round(100 * row.allowed_share) if row.allowed_share else None,
        }
        self._parts.security.audit.record(
            action,
            "share_alert",
            row.id,
            details,
            category=AuditCategory.SECURITY,
            actor=actor,
            session=session,
        )


def new_alert(
    kind: ShareAlertKind,
    scope: ShareScope,
    scope_id: str,
    *,
    began_at: datetime,
    now: datetime,
    requests: int,
    expensive: int,
    usual_share: float = 0.0,
    is_new: bool = False,
    usual_per_hour: int = 0,
    digests: Iterable[str] | None = None,
) -> ShareAlertRow:
    return ShareAlertRow(
        id=new_id(),
        kind=kind,
        scope=scope,
        scope_id=scope_id,
        state=ShareAlertState.OPEN,
        began_at=began_at,
        found_at=now,
        last_at=now,
        usual_share=usual_share,
        is_new=is_new,
        highest_share=expensive / requests if requests else 0.0,
        requests=requests,
        expensive=expensive,
        usual_per_hour=usual_per_hour,
        digests=json.dumps(sorted(digests)) if digests is not None else None,
    )


def expected_passages(session: Session) -> frozenset[str]:
    """The digests that the gateway does not report any more."""
    rows = session.scalars(
        select(ShareAlertRow.digests).where(
            ShareAlertRow.kind == ShareAlertKind.PASSAGE,
            ShareAlertRow.state == ShareAlertState.EXPECTED,
        )
    )
    return frozenset(digest for text in rows if text for digest in json.loads(text))


def first_of_row(session: Session, key_ids: Collection[str]) -> dict[str, str]:
    """For each key, the first one in its row of keys that replaced each other."""
    found = session.execute(select(KeyRow.id, KeyRow.replaces).where(KeyRow.id.in_(key_ids)))
    return {key_id: replaces or key_id for key_id, replaces in found}


def _row(session: Session, alert_id: str) -> ShareAlertRow:
    row = session.get(ShareAlertRow, alert_id)
    if row is None:
        raise RouterNotFoundError(f"There is no alert with the ID {alert_id}.")
    return row


def _as_alert(session: Session, row: ShareAlertRow) -> ShareAlert:
    return ShareAlert(
        id=row.id,
        kind=ShareAlertKind(row.kind),
        scope=ShareScope(row.scope),
        scope_id=row.scope_id,
        state=ShareAlertState(row.state),
        began_at=row.began_at,
        found_at=row.found_at,
        last_at=row.last_at,
        ended_at=row.ended_at,
        usual_share=row.usual_share,
        is_new=row.is_new,
        share=row.expensive / row.requests if row.requests else 0.0,
        highest_share=row.highest_share,
        requests=row.requests,
        expensive=row.expensive,
        usual_per_hour=row.usual_per_hour,
        allowed_share=row.allowed_share,
        decided_at=row.decided_at,
        decided_by=row.decided_by,
        facts=_facts(session, row),
    )


def _facts(session: Session, row: ShareAlertRow) -> ShareFacts:
    is_share = row.kind == ShareAlertKind.SHARE
    part = "expensive" if is_share else "repeated_passage"
    query = (
        select(
            DecisionRow.key_id,
            DecisionRow.task,
            DecisionRow.user_digest,
            DecisionRow.target_id,
            DecisionRow.result,
            DecisionRow.hard_case,
        )
        .where(
            DecisionRow.at >= row.began_at,
            DecisionRow.at <= row.last_at,
            DecisionRow.is_test.is_(False),
            DecisionRow.part_of.is_(None),
            # As text, because each kind of database has functions of its own for JSON.
            DecisionRow.details.contains(f'"{part}": ', autoescape=True),
            ~DecisionRow.details.contains(f'"{part}": null', autoescape=True),
        )
        .order_by(DecisionRow.position.desc())
        .limit(SAMPLE)
    )
    if row.scope == ShareScope.TASK:
        query = query.where(DecisionRow.task == (row.scope_id or None))
    elif row.scope == ShareScope.KEY:
        same = select(KeyRow.id).where(
            (KeyRow.id == row.scope_id) | (KeyRow.replaces == row.scope_id)
        )
        query = query.where(DecisionRow.key_id.in_(same))
    found = session.execute(query).all()
    first = first_of_row(session, {one.key_id for one in found if one.key_id is not None})
    raised = (HardCaseOutcome.PASSED_UP, HardCaseOutcome.STAYS)
    return ShareFacts(
        looked_at=len(found),
        keys=_most(first.get(one.key_id) for one in found),
        tasks=_most(one.task or "" for one in found),
        users=_most(one.user_digest for one in found),
        hard_cases=sum(one.hard_case in raised for one in found),
        fallbacks=sum(one.result == Result.ANSWERED_BY_FALLBACK for one in found),
        policy_number=_new_policy(session, row) if is_share else None,
        move=_move(session, row, {one.target_id for one in found}) if is_share else None,
    )


def _most(names: Iterable[str | None]) -> tuple[Named, ...]:
    counted = Counter(name for name in names if name is not None)
    return tuple(Named(name, number) for name, number in counted.most_common(MOST_NAMES))


def _new_policy(session: Session, row: ShareAlertRow) -> int | None:
    return session.scalar(
        select(PolicyRow.number)
        .join(PolicyActivationRow, PolicyActivationRow.policy_id == PolicyRow.id)
        .where(
            PolicyActivationRow.at >= row.began_at - JUST_BEFORE,
            PolicyActivationRow.at <= row.found_at,
        )
        .order_by(PolicyActivationRow.position.desc())
        .limit(1)
    )


def _move(
    session: Session, row: ShareAlertRow, target_ids: Collection[str | None]
) -> tuple[str, str, int] | None:
    query = (
        select(RolloutRow.task, RolloutRow.to_name, RolloutStepRow.percent)
        .join(RolloutStepRow, RolloutStepRow.rollout_id == RolloutRow.id)
        .where(
            RolloutRow.to_target_id.in_([t for t in target_ids if t is not None]),
            RolloutStepRow.started_at >= row.began_at - JUST_BEFORE,
            RolloutStepRow.started_at <= row.found_at,
        )
        .order_by(RolloutStepRow.started_at.desc())
        .limit(1)
    )
    if row.scope == ShareScope.TASK:
        query = query.where(RolloutRow.task == row.scope_id)
    found = session.execute(query).first()
    return (found.task, found.to_name, found.percent) if found is not None else None


def digests_of(row: ShareAlertRow) -> set[str]:
    return set(json.loads(row.digests)) if row.digests else set()


def as_digests(digests: Sequence[str] | set[str]) -> str:
    return json.dumps(sorted(digests)[:MOST_DIGESTS])
