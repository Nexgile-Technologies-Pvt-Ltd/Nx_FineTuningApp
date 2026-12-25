"""Takes what people think of the answers of an agent (TRC-5).

The app of the customer sends it with a key: a score, a better answer, and who gave it. Somebody
could send thousands of false scores, so there is a limit for each key, and the app does not
count feedback that looks unusual until a person has looked at it.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import batched

from sqlalchemy import ColumnElement, and_, func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import Opinion, Origin, TraceNotFoundError, TracesError
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.better import Better, feedback_counts, trace_to_change
from nx_engine.modules.traces.cleaning import clean_texts
from nx_engine.modules.traces.digests import Digests
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.models import FeedbackRow, SenderRow, TraceRow
from nx_engine.modules.traces.ports import Ports

LONGEST_NAME = 200
A_MINUTE = 300
"""Feedback that one key can send in a minute (proposed)."""
_KEYS = 1_000
MOST_IN_A_DAY = 200
"""Feedback of one person in 24 hours. More than that is unusual (proposed)."""
SAME_FROM = 50
"""So many scores of one person in 24 hours that are all the same are unusual (proposed)."""
SAME_FROM_KEY = 500
SAME_SHARE_KEY = 0.95
"""The same for a key, through which many people speak: so many scores, and nearly all of them
the same (proposed)."""
_LOOKED_AT = 2_000
"""The newest scores of a sender in 24 hours, so that a busy key does not slow down every call."""
_DAY = timedelta(days=1)
_AT_ONCE = 500


class UnusualFeedback(StrEnum):
    """Why feedback does not count until a person has looked at it."""

    TOO_MANY = "too_many"
    ALL_THE_SAME = "all_the_same"


class NoTraceForFeedbackError(TracesError):
    code = "traces.no_trace_for_feedback"
    status = 404
    next_step = (
        "If the answer is only seconds old, send the feedback again in a minute. Otherwise the "
        "request was not stored, or it was deleted, and there is nothing to do."
    )


class FeedbackNotStoredError(TracesError):
    code = "traces.feedback_not_stored"


class TooMuchFeedbackError(TracesError):
    code = "traces.too_much_feedback"
    status = 429

    def __init__(self, wait_seconds: int) -> None:
        super().__init__(
            f"This key sends more than {A_MINUTE} pieces of feedback in a minute.",
            next_step=f"Wait {wait_seconds} s, as the header `Retry-After` says, and send it again.",
        )
        self.wait_seconds = wait_seconds


class SenderNotFoundError(TracesError):
    code = "traces.sender_not_found"
    status = 404
    next_step = "Load the page again."


@dataclass(frozen=True, slots=True, kw_only=True)
class NewFeedback:
    given_by: str
    trace_id: str | None = None
    request_id: str | None = None
    """What the gateway sends back with each answer, as ``x-nx-request-id``."""
    score: float | None = None
    better_answer: str | None = None


@dataclass(frozen=True, slots=True)
class Taken:
    row: FeedbackRow
    trace: TraceRow
    better_id: str | None
    unusual: UnusualFeedback | None


@dataclass(frozen=True, slots=True)
class Said:
    """One piece of feedback, for a person who looks at the trace."""

    row: FeedbackRow
    name: str
    counts: bool


@dataclass(frozen=True, slots=True)
class Sender:
    row: SenderRow
    scores: int
    """In all."""


class Feedback:
    def __init__(self, ports: Ports, digests: Digests, better: Better) -> None:
        self._ports = ports
        self._digests = digests
        self._better = better
        self._speed = _Speed()
        self._turn = threading.Lock()
        """Two answers of the same person at the same time would both be the first one."""

    def give(self, new: NewFeedback, key: str) -> Taken:
        """``key`` is anything that stands for the key of the program."""
        _check(new)
        if wait := self._speed.take(key):
            raise TooMuchFeedbackError(wait)
        trace_id, project_id = self._find(new)
        name, better_answer = self._clean(project_id, new)
        giver = self._digests.of("feedback", project_id, new.given_by.strip().casefold())
        key_digest = self._digests.of("feedback key", project_id, key)
        if "[" in name:
            name = f"Person {giver[:4].upper()}"
        with self._turn, self._ports.session() as session:
            now = self._ports.now()
            try:
                trace = trace_to_change(session, trace_id, now)
            except TraceNotFoundError:  # Deleted a moment ago.
                raise _no_trace() from None
            row = session.scalar(
                select(FeedbackRow).where(
                    FeedbackRow.trace_id == trace_id, FeedbackRow.giver == giver
                )
            )
            if row is None:
                row = FeedbackRow(
                    id=new_id(), project_id=project_id, trace_id=trace_id, giver=giver
                )
                session.add(row)
            row.key, row.score, row.at = key_digest, new.score, now
            for digest, is_key in ((giver, False), (key_digest, True)):
                known = session.get(SenderRow, (project_id, digest))
                if known is None:
                    session.add(
                        SenderRow(
                            project_id=project_id,
                            digest=digest,
                            is_key=is_key,
                            name=f"Key {digest[:4].upper()}" if is_key else name,
                            first_at=now,
                        )
                    )
            session.flush()
            better_id = None
            if better_answer is not None:
                better_id = self._better.add_from_feedback(
                    session, trace, better_answer, giver, name
                )
            unusual = self._look_at(session, project_id, (giver, key_digest), now)
            self._work_out(session, project_id, [trace_id])
            self._ports.security.audit.record(
                "traces.feedback_given",
                "trace",
                trace_id,
                {
                    "score_percent": None if new.score is None else round(new.score * 100),
                    "with_correction": better_id is not None,
                    "giver": giver[:16],
                    "unusual": unusual,
                },
                project_id=project_id,
                session=session,
            )
        return Taken(row, trace, better_id, unusual)

    def _find(self, new: NewFeedback) -> tuple[str, str]:
        """The trace and its project."""
        wanted = (
            TraceRow.id == new.trace_id
            if new.trace_id is not None
            else and_(TraceRow.external_id == new.request_id, TraceRow.origin == Origin.GATEWAY)
        )
        with self._ports.read_session() as session:
            row = session.execute(
                select(TraceRow.id, TraceRow.project_id)
                .where(wanted, is_shown(self._ports.now()))
                .limit(1)
            ).one_or_none()
        if row is None:
            raise _no_trace()
        return row.id, row.project_id

    def _clean(self, project_id: str, new: NewFeedback) -> tuple[str, str | None]:
        texts = [" ".join(new.given_by.split()), (new.better_answer or "").strip()]
        name, better_answer = clean_texts(self._ports.cleaner, project_id, texts)
        return name, better_answer or None

    # Whether it counts

    def _look_at(
        self, session: Session, project_id: str, digests: Sequence[str], now: datetime
    ) -> UnusualFeedback | None:
        """Finds unusual senders. Gives why this feedback does not count."""
        found = None
        for digest in digests:
            sender = session.get_one(SenderRow, (project_id, digest))
            if sender.unusual is None and sender.counts is None:
                sender.unusual = _unusual(session, sender, now - _DAY)
                if sender.unusual is not None:
                    sender.unusual_at = now
                    session.flush()
                    self._ports.security.audit.record(
                        "traces.feedback_unusual",
                        "project",
                        project_id,
                        {"sender": sender.digest[:16], "reason": sender.unusual},
                        project_id=project_id,
                        session=session,
                    )
                    self._work_out_all(session, sender)
            if sender.unusual is not None and not sender.counts:
                found = found or UnusualFeedback(sender.unusual)
        return found

    def _work_out_all(self, session: Session, sender: SenderRow) -> None:
        ids = session.scalars(select(FeedbackRow.trace_id).where(_from(sender)).distinct()).all()
        for some in batched(ids, _AT_ONCE):
            self._work_out(session, sender.project_id, some)

    @staticmethod
    def _work_out(session: Session, project_id: str, trace_ids: Sequence[str]) -> None:
        """Notes what people think of these answers, unless a person has decided."""
        scores = session.execute(
            select(
                FeedbackRow.trace_id,
                func.min(FeedbackRow.score),
                func.max(FeedbackRow.score),
            )
            .where(
                FeedbackRow.trace_id.in_(trace_ids),
                FeedbackRow.score.is_not(None),
                feedback_counts(project_id),
            )
            .group_by(FeedbackRow.trace_id)
        )
        opinions = {
            trace_id: _opinion(low, high)
            for trace_id, low, high in scores
            if low is not None and high is not None
        }
        for opinion in (*Opinion, None):
            mine = [it for it in trace_ids if opinions.get(it) == opinion]
            if mine:
                session.execute(
                    update(TraceRow)
                    .where(TraceRow.id.in_(mine), TraceRow.opinion_by.is_(None))
                    .values(opinion=opinion)
                )

    # For a person

    def of_trace(self, trace_id: str) -> Sequence[Said]:
        with self._ports.read_session() as session:
            rows = session.execute(
                select(FeedbackRow, SenderRow)
                .join(
                    SenderRow,
                    and_(
                        SenderRow.project_id == FeedbackRow.project_id,
                        SenderRow.digest == FeedbackRow.giver,
                    ),
                )
                .where(FeedbackRow.trace_id == trace_id)
                .order_by(FeedbackRow.at.desc())
                .limit(_AT_ONCE)
            ).all()
            if not rows:
                return []
            counted = set(
                session.scalars(
                    select(FeedbackRow.id).where(
                        FeedbackRow.trace_id == trace_id, feedback_counts(rows[0][0].project_id)
                    )
                )
            )
        return [Said(row, sender.name, row.id in counted) for row, sender in rows]

    def unusual(self, project_id: str) -> Sequence[Sender]:
        """The senders that wait for a person, and those that somebody has decided about."""
        with self._ports.read_session() as session:
            rows = session.scalars(
                select(SenderRow)
                .where(SenderRow.project_id == project_id, SenderRow.unusual.is_not(None))
                .order_by(SenderRow.counts.is_not(None), SenderRow.unusual_at.desc())
                .limit(100)
            ).all()
            return [
                Sender(
                    row,
                    session.scalar(
                        select(func.count(FeedbackRow.score)).where(_from(row)),
                    )
                    or 0,
                )
                for row in rows
            ]

    def decide(self, project_id: str, digest: str, *, counts: bool) -> None:
        """Whether the feedback of an unusual sender counts, now and later."""
        with self._turn, self._ports.session() as session:
            row = session.get(SenderRow, (project_id, digest))
            if row is None or row.unusual is None:
                raise SenderNotFoundError("This entry is not here any more.")
            row.counts = counts
            row.decided_by = self._ports.security.identity.current().name
            row.decided_at = self._ports.now()
            session.flush()
            self._work_out_all(session, row)
            self._ports.security.audit.record(
                "traces.feedback_decided",
                "project",
                project_id,
                {"sender": row.digest[:16], "counts": counts},
                project_id=project_id,
                session=session,
            )

    def settle(self, trace_id: str, *, is_good: bool | None) -> None:
        """A person decides whether the answer of a trace was good. None gives the decision back
        to those who gave feedback."""
        with self._turn, self._ports.session() as session:
            row = trace_to_change(session, trace_id, self._ports.now())
            if is_good is None:
                row.opinion_by = row.opinion_at = None
                session.flush()
                self._work_out(session, row.project_id, [trace_id])
            else:
                row.opinion = Opinion.GOOD if is_good else Opinion.BAD
                row.opinion_by = self._ports.security.identity.current().name
                row.opinion_at = self._ports.now()
            self._ports.security.audit.record(
                "traces.opinion_changed",
                "trace",
                trace_id,
                {"is_good": is_good},
                project_id=row.project_id,
                session=session,
            )


def _no_trace() -> NoTraceForFeedbackError:
    return NoTraceForFeedbackError("The app has no stored request with this ID.")


def _check(new: NewFeedback) -> None:
    if (new.trace_id is None) == (new.request_id is None):
        raise FeedbackNotStoredError(
            "The feedback has to name one stored answer.",
            next_step="Send either `trace_id` or `request_id`.",
        )
    if not new.given_by.strip():
        raise FeedbackNotStoredError(
            "Nobody knows who gave this feedback.",
            next_step="Send in `given_by` what your app calls the person.",
        )
    if new.score is None and not (new.better_answer or "").strip():
        raise FeedbackNotStoredError(
            "The feedback says nothing.", next_step="Send a score, a corrected answer, or both."
        )
    if new.score is not None and not 0 <= new.score <= 1:
        raise FeedbackNotStoredError(
            "The score is not between 0 and 1.",
            next_step="Send 0 for the worst and 1 for the best answer.",
        )


def _opinion(low: float, high: float) -> Opinion | None:
    if low < 0.5 < high:
        return Opinion.MIXED
    if high > 0.5:
        return Opinion.GOOD
    return Opinion.BAD if low < 0.5 else None


def _from(sender: SenderRow) -> ColumnElement[bool]:
    column = FeedbackRow.key if sender.is_key else FeedbackRow.giver
    return and_(FeedbackRow.project_id == sender.project_id, column == sender.digest)


def _unusual(session: Session, sender: SenderRow, since: datetime) -> UnusualFeedback | None:
    newest = (
        select(FeedbackRow.score)
        .where(_from(sender), FeedbackRow.at > since)
        .order_by(FeedbackRow.at.desc())
        .limit(_LOOKED_AT)
        .subquery()
    )
    numbers = {
        score: count
        for score, count in session.execute(
            select(newest.c.score, func.count()).group_by(newest.c.score)
        )
    }
    if not sender.is_key and sum(numbers.values()) > MOST_IN_A_DAY:
        return UnusualFeedback.TOO_MANY
    numbers.pop(None, None)  # Only a better answer, without a score.
    total, most = sum(numbers.values()), max(numbers.values(), default=0)
    if sender.is_key:
        same = total >= SAME_FROM_KEY and most >= SAME_SHARE_KEY * total
        return UnusualFeedback.ALL_THE_SAME if same else None
    return UnusualFeedback.ALL_THE_SAME if total >= SAME_FROM and most == total else None


class _Speed:
    """How fast each key may go. It starts again with the engine."""

    def __init__(self) -> None:
        self._left: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def take(self, key: str) -> int:
        """0, or the seconds to wait."""
        now = time.monotonic()
        with self._lock:
            left, at = self._left.pop(key, (float(A_MINUTE), now))
            left = min(A_MINUTE, left + (now - at) * A_MINUTE / 60)
            is_free = left >= 1
            self._left[key] = (left - 1 if is_free else left, now)
            while len(self._left) > _KEYS:
                self._left.popitem(last=False)
        return 0 if is_free else math.ceil((1 - left) * 60 / A_MINUTE)
