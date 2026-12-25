"""Where the shadows are kept, with what each of their answers used. Never any text."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from nx_gateway.shadow import ShadowResult
from nx_gateway.timing import percentile
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.contracts.security import Actor, AuditCategory, Details
from nx_engine.modules.router.models import ShadowAnswerRow, ShadowRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.shadow_math import PairedScores

TOPIC_SHADOW_CHANGED = "router.shadow.changed"
#: The gateway forgets texts that nobody fetches, see ``nx_gateway.shadow``.
SCORED_WITHIN = timedelta(minutes=20)

WAITING, SCORED, NOT_SCORED = "waiting", "scored", "not_scored"

#: The shadow and its scoring are one job for the ledger, so one budget limits both.
_JOB = "shadow:"


def job_of(shadow_id: str) -> str:
    return f"{_JOB}{shadow_id}"


def shadow_of(job_id: str) -> str | None:
    return job_id.removeprefix(_JOB) if job_id.startswith(_JOB) else None


@dataclass(frozen=True, slots=True, kw_only=True)
class NewShadow:
    id: str
    task: str
    model: str
    target_id: str
    target_name: str
    percent: int
    line_id: str | None
    limit: Money | None
    reason: str
    ends_at: datetime
    stops_model: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Shadow:
    id: str
    task: str
    model: str
    target_id: str
    target_name: str
    percent: int
    line_id: str | None
    limit: Money | None
    reason: str
    started_at: datetime
    started_by: str
    ends_at: datetime
    ended_at: datetime | None
    ended_by: str | None
    end_reason: str | None
    stops_model: bool
    skipped: Mapping[str, int]
    scoring_problem: str | None

    @property
    def is_active(self) -> bool:
        return self.ended_at is None

    @property
    def is_scored(self) -> bool:
        return self.line_id is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowTimes:
    """Of the same requests."""

    real_p50_ms: float | None
    real_p95_ms: float | None
    p50_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SideBySide:
    """What the same requests cost with both models, in one currency."""

    requests: int
    real: Money
    shadow: Money


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowResults:
    answers: int
    failed: Mapping[str, int]
    calls_tools: int
    times: ShadowTimes
    costs: tuple[SideBySide, ...]
    without_cost: int
    """Answers whose cost, or that of the real one, is not known yet."""
    scores: PairedScores
    waiting: int
    not_scored: int


class ShadowStore:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    # Reading

    def active(self) -> list[Shadow]:
        return self._select(ShadowRow.ended_at.is_(None))

    def every(self) -> list[Shadow]:
        """The newest first."""
        return self._select()[::-1]

    def with_model_to_stop(self) -> list[Shadow]:
        return self._select(ShadowRow.ended_at.is_not(None), ShadowRow.stops_model.is_(True))

    def _select(self, *where: Any) -> list[Shadow]:
        query = select(ShadowRow).where(*where).order_by(ShadowRow.started_at, ShadowRow.id)
        with self._parts.read_session() as session:
            return [_shadow(row) for row in session.scalars(query)]

    def get(self, shadow_id: str) -> Shadow:
        with self._parts.read_session() as session:
            return _shadow(_row(session, shadow_id))

    def answers(self, shadow_id: str) -> int:
        count = select(func.count()).where(ShadowAnswerRow.shadow_id == shadow_id)
        with self._parts.read_session() as session:
            return session.scalar(count) or 0

    def results(self, shadow_id: str) -> ShadowResults:
        with self._parts.read_session() as session:
            rows = session.scalars(
                select(ShadowAnswerRow).where(ShadowAnswerRow.shadow_id == shadow_id)
            ).all()
        answered = [row for row in rows if row.is_answered]
        costs = [_costs(row) for row in answered]
        real = sorted(r.real_total_ms for r in answered if r.real_total_ms is not None)
        its = sorted(r.total_ms for r in answered if r.total_ms is not None)
        pairs = Counter((r.real_is_good, r.is_good) for r in answered if r.score == SCORED)
        states = Counter(row.score for row in answered)
        return ShadowResults(
            answers=len(answered),
            failed=Counter(row.error_code or "" for row in rows if not row.is_answered),
            calls_tools=sum(row.calls_tools for row in answered),
            times=ShadowTimes(
                real_p50_ms=percentile(real, 50),
                real_p95_ms=percentile(real, 95),
                p50_ms=percentile(its, 50),
                p95_ms=percentile(its, 95),
            ),
            costs=_side_by_side([both for both in costs if both is not None]),
            without_cost=costs.count(None),
            scores=PairedScores(
                both=pairs[True, True],
                only_real=pairs[True, False],
                only_shadow=pairs[False, True],
                neither=pairs[False, False],
            ),
            waiting=states[WAITING],
            not_scored=states[NOT_SCORED],
        )

    # What a person or the app does

    def add(self, new: NewShadow) -> Shadow:
        person = self._parts.security.identity.current()
        with self._parts.session() as session:
            row = ShadowRow(
                id=new.id,
                task=new.task,
                model=new.model,
                target_id=new.target_id,
                target_name=new.target_name,
                percent=new.percent,
                line_id=new.line_id,
                limit_micros=new.limit.micros if new.limit is not None else None,
                currency=new.limit.currency if new.limit is not None else None,
                reason=new.reason,
                started_at=self._parts.clock(),
                started_by=person.name,
                ends_at=new.ends_at,
                ended_at=None,
                stops_model=new.stops_model,
                skipped="{}",
            )
            session.add(row)
            more: Details = {
                "percent": new.percent,
                "limit": new.limit.show() if new.limit is not None else None,
                "is_scored": new.line_id is not None,
                "ends_at": new.ends_at.isoformat(),
            }
            self._record(session, "router.shadow_started", row, new.reason, person, more)
            return self._changed(session, row)

    def end(self, shadow_id: str, reason: str, actor: Actor) -> Shadow:
        with self._parts.session() as session:
            row = _row(session, shadow_id)
            row.ended_at, row.ended_by, row.end_reason = self._parts.clock(), actor.name, reason
            self._record(session, "router.shadow_ended", row, reason, actor, {})
            return self._changed(session, row)

    def model_stopped(self, shadow_id: str) -> None:
        with self._parts.session() as session:
            _row(session, shadow_id).stops_model = False

    # What the gateway reports

    def count(self, session: Session, entries: Sequence[Mapping[str, Any]]) -> None:
        """Take answers of the gateway, in the transaction that stores the whole log."""
        changed = False
        for item in entries:
            found = item["shadow"]
            row = session.get(ShadowRow, found["shadow_id"])
            if row is None or session.get(ShadowAnswerRow, item["id"]) is not None:
                continue
            changed = True
            if found["result"] == ShadowResult.SKIPPED:
                skipped = Counter(json.loads(row.skipped))
                skipped[found["error_code"]] += 1
                row.skipped = json.dumps(skipped)
                continue
            names = ("request_id", "project_id", "target_id", "version_id", "line_id")
            used = ("input_tokens", "cached_input_tokens", "output_tokens", "total_ms")
            real = found["real"]
            session.add(
                ShadowAnswerRow(
                    id=item["id"],
                    shadow_id=row.id,
                    at=datetime.fromisoformat(item["at"]),
                    is_answered=found["result"] == ShadowResult.ANSWERED,
                    error_code=found["error_code"],
                    calls_tools=found["calls_tools"],
                    usage_estimated=bool(found["usage_estimated"]),
                    real_target_id=real["target_id"],
                    real_total_ms=real["total_ms"],
                    is_booked=False,
                    score=WAITING if found["waits_for_score"] else None,
                    **{name: found[name] for name in (*names, *used)},
                )
            )
        if changed:
            self._parts.publish(TOPIC_SHADOW_CHANGED, {})

    # Scores

    def scored(self, answer_id: str, *, real: bool, shadow: bool) -> bool:
        """False: the log has not brought this answer yet."""
        return self._score(answer_id, None, score=SCORED, real_is_good=real, is_good=shadow)

    def not_scored(self, answer_id: str, problem: str) -> bool:
        return self._score(answer_id, problem, score=NOT_SCORED)

    def _score(self, answer_id: str, problem: str | None, **values: Any) -> bool:
        with self._parts.session() as session:
            row = session.get(ShadowAnswerRow, answer_id)
            if row is None:
                return False
            for name, value in values.items():
                setattr(row, name, value)
            _row(session, row.shadow_id).scoring_problem = problem
            self._parts.publish(TOPIC_SHADOW_CHANGED, {})
            return True

    def give_up_old_scores(self) -> None:
        """Their texts are gone, for example because the app was closed."""
        late = ShadowAnswerRow.at < self._parts.clock() - SCORED_WITHIN
        with self._parts.read_session() as session:
            waiting = select(ShadowAnswerRow.id).where(ShadowAnswerRow.score == WAITING, late)
            if session.scalar(waiting.limit(1)) is None:
                return
        with self._parts.session() as session:
            session.execute(
                update(ShadowAnswerRow)
                .where(ShadowAnswerRow.score == WAITING, late)
                .values(score=NOT_SCORED)
            )

    # Helpers

    def _record(
        self,
        session: Session,
        action: str,
        row: ShadowRow,
        reason: str,
        actor: Actor,
        more: Details,
    ) -> None:
        self._parts.security.audit.record(
            action,
            "shadow",
            row.id,
            {"task": row.task, "target_id": row.target_id, "reason": reason[:300], **more},
            category=AuditCategory.DEPLOYMENT,
            actor=actor,
            session=session,
        )

    def _changed(self, session: Session, row: ShadowRow) -> Shadow:
        session.flush()
        self._parts.publish(TOPIC_SHADOW_CHANGED, {})
        return _shadow(row)


def _costs(row: ShadowAnswerRow) -> tuple[Money, Money] | None:
    """The real answer and the one in shadow. A free answer costs nothing in any currency."""
    if row.cost_micros is None or row.real_cost_micros is None:
        return None
    assert row.currency is not None and row.real_currency is not None
    real = Money(row.real_cost_micros, row.real_currency, row.real_cost_picos or 0)
    shadow = Money(row.cost_micros, row.currency, row.cost_picos or 0)
    if real.currency != shadow.currency:
        if not real.total_picos:
            real = Money.zero(shadow.currency)
        elif not shadow.total_picos:
            shadow = Money.zero(real.currency)
        else:
            return None
    return real, shadow


def _side_by_side(pairs: Sequence[tuple[Money, Money]]) -> tuple[SideBySide, ...]:
    found = []
    for currency in sorted({real.currency for real, _ in pairs}):
        same = [pair for pair in pairs if pair[0].currency == currency]
        real, shadow = (sum(m.total_picos for m in side) for side in zip(*same, strict=True))
        found.append(
            SideBySide(
                requests=len(same),
                real=Money.from_picos(real, currency),
                shadow=Money.from_picos(shadow, currency),
            )
        )
    return tuple(found)


def _row(session: Session, shadow_id: str) -> ShadowRow:
    row = session.get(ShadowRow, shadow_id)
    if row is None:
        raise RouterNotFoundError(f"There is no shadow with the ID {shadow_id}.")
    return row


def _shadow(row: ShadowRow) -> Shadow:
    names = Shadow.__dataclass_fields__.keys() - {"limit", "skipped"}
    limit = None
    if row.limit_micros is not None and row.currency is not None:
        limit = Money(row.limit_micros, row.currency)
    return Shadow(
        **{name: getattr(row, name) for name in names},
        limit=limit,
        skipped=json.loads(row.skipped),
    )
