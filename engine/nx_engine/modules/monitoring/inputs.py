"""What people ask, day by day, against what they asked at the start.

It comes from the log of the router, which holds no text and costs nothing. Only the words of the
questions come from stored requests.
"""

from __future__ import annotations

import itertools
import logging
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.monitoring import (
    AlertKind,
    CheckFinding,
    InputKind,
    InputMove,
    PointState,
    TrafficKind,
    TrafficPoint,
)
from nx_engine.contracts.projects import ModelLine
from nx_engine.contracts.router import MAX_LIMIT, DecisionEntry, DecisionFilter
from nx_engine.modules.monitoring import traffic
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.comparisons import (
    Comparisons,
    LiveParts,
    StartCause,
    days_between,
    last_whole_day,
    open_start,
    percent,
    start_is_measured,
    too_little,
)
from nx_engine.modules.monitoring.models import (
    ExpectedRow,
    TrafficDayRow,
    TrafficRow,
    TrafficStartRow,
)
from nx_engine.modules.monitoring.traffic import DAY, LONGEST, MIN_REQUESTS, Profile

_log = logging.getLogger(__name__)

READ_IN_AN_HOUR = 2000
"""Of a very busy hour only so many requests are looked at (proposed)."""
QUESTIONS_A_DAY = 2000
"""So many stored questions a day are split into words (proposed)."""
QUESTIONS_FOR_NAMES = 100
"""So many a day are read again to name the words that changed (proposed)."""
KEEP_DAYS = timedelta(days=90)
"""The counts of single days. The points stay."""

NO_TASK, UNKNOWN_TASK = "", "?"
UNKNOWN_WORD = "a word that cannot be shown any more"
_COUNTS = TypeAdapter(dict[InputKind, dict[str, int]])
_KIND_WORDS = {
    InputKind.TASK: "Tasks",
    InputKind.AGENT: "Agents",
    InputKind.LENGTH: "Length of the requests",
    InputKind.WORDS: "Words of the questions",
}


class Inputs:
    def __init__(self, parts: LiveParts, alerts: Alerts, comparisons: Comparisons) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._comparisons = comparisons
        self._words_failed: set[str] = set()

    def look_at(self, line: ModelLine) -> None:
        end = last_whole_day(self._now())
        with self._read() as session:
            row = session.get(TrafficRow, line.id)
        read_until = None if row is None else row.read_until
        oldest = end - LONGEST * DAY
        for day in days_between(max(read_until or oldest, oldest), end):
            profile = self._count(line.id, day)
            with self._session() as session:
                session.merge(
                    TrafficDayRow(
                        line_id=line.id,
                        day=day,
                        requests=profile.requests,
                        questions=profile.questions,
                        counts=_COUNTS.dump_python(dict(profile.counts), mode="json"),  # type: ignore[arg-type]
                    )
                )
                self._comparisons.row(session, line).read_until = day + DAY
                session.flush()
                self._compare(session, line, day + DAY, is_newest=day + DAY == end)
                self._forget_old_days(session, line.id, day)

    def _count(self, line_id: str, day: datetime) -> Profile:
        counts: dict[InputKind, Counter[str]] = {kind: Counter() for kind in InputKind}
        requests = 0
        for entry in self._requests(line_id, day):
            requests += 1
            decision = entry.decision
            task = UNKNOWN_TASK if decision.unknown_task else decision.task or NO_TASK
            counts[InputKind.TASK][task] += 1
            counts[InputKind.AGENT][decision.agent_id] += 1
            if entry.input_tokens is not None:
                counts[InputKind.LENGTH][traffic.length_class(entry.input_tokens)] += 1
        questions = 0
        for question in self._questions(line_id, day):
            questions += 1
            counts[InputKind.WORDS].update(traffic.buckets_of(question))
        return Profile(requests=requests, questions=questions, counts=counts)

    def _requests(self, line_id: str, day: datetime) -> Iterator[DecisionEntry]:
        """Hour by hour, so that a very busy day does not only show its evening."""
        for hour in range(24):
            since = day + timedelta(hours=hour)
            where = DecisionFilter(line_id=line_id, since=since, until=since + timedelta(hours=1))
            cursor, seen = None, 0
            while seen < READ_IN_AN_HOUR:
                page = self._parts.router.list_decisions(where, cursor=cursor, limit=MAX_LIMIT)
                yield from page.items
                seen += len(page.items)
                cursor = page.next_cursor
                if cursor is None:
                    break

    def _questions(
        self, line_id: str, day: datetime, *, most: int = QUESTIONS_A_DAY
    ) -> Iterator[str]:
        """Only what may be stored. Without it the other three are still compared."""
        if self._parts.traces.problem is not None:
            return
        try:
            stored = self._parts.traces.between(line_id, day, day + DAY)
            for trace in itertools.islice(stored, most):
                if trace.question.strip():
                    yield trace.question
        except Exception:
            _log.exception("The stored questions of the line %s could not be read", line_id)
            self._words_failed.add(line_id)
        else:
            self._words_failed.discard(line_id)

    def words_problem(self, line_id: str) -> str | None:
        """Why the words of the questions are not compared."""
        if line_id in self._words_failed:
            return "The stored questions could not be read at the last time."
        return self._parts.traces.problem

    def _forget_old_days(self, session: Session, line_id: str, day: datetime) -> None:
        session.execute(
            delete(TrafficDayRow).where(
                TrafficDayRow.line_id == line_id, TrafficDayRow.day < day - KEEP_DAYS
            )
        )

    def _compare(
        self, session: Session, line: ModelLine, end: datetime, *, is_newest: bool
    ) -> None:
        rows = session.scalars(
            select(TrafficDayRow).where(
                TrafficDayRow.line_id == line.id,
                TrafficDayRow.day >= end - LONGEST * DAY,
                TrafficDayRow.day < end,
            )
        ).all()
        sizes = {row.day: row.requests for row in rows}
        start = open_start(session, line.id, TrafficKind.INPUTS)
        if start is None:
            first = min((day for day, size in sizes.items() if size), default=None)
            if first is None:
                return
            start = self._comparisons.new_start(
                session,
                line.id,
                TrafficKind.INPUTS,
                first,
                "The first requests of the live model.",
                StartCause.FIRST,
            )
        oldest = end - LONGEST * DAY
        is_measured = start.until is not None
        since = oldest if is_measured else start.since
        width = traffic.window(sizes, end, MIN_REQUESTS, since)
        first = end - (width or LONGEST) * DAY
        now = traffic.merged(_profile(row) for row in rows if row.day >= max(first, since))
        point = TrafficPoint(
            kind=TrafficKind.INPUTS,
            since=max(first, since),
            until=end,
            size=now.requests,
            questions=now.questions,
            state=PointState.STARTING,
            reason="",
        )
        if not width:
            point = too_little(
                point, "requests", MIN_REQUESTS, is_measured=is_measured or since <= oldest
            )
        elif not is_measured:
            start.since, start.until = first, end
            start.size, start.questions = now.requests, now.questions
            start.counts = _COUNTS.dump_python(dict(now.counts), mode="json")  # type: ignore[arg-type]
            point = replace(point, reason=start_is_measured(width, now.requests, "requests"))
        else:
            begin = Profile(
                requests=start.size,
                questions=start.questions,
                counts=_COUNTS.validate_python(start.counts),
            )
            found = self._labelled(line.id, traffic.moves(now, begin), point, start)
            point = self._judge(session, line.id, point, found)
        self._comparisons.keep_point(session, line.id, point)
        if is_newest:
            self._alert(line, point)

    def _labelled(
        self,
        line_id: str,
        found: Sequence[InputMove],
        point: TrafficPoint,
        start: TrafficStartRow,
    ) -> list[InputMove]:
        words: Mapping[str, str] = {}
        if any(it.kind is InputKind.WORDS for it in found):
            assert start.until is not None
            periods = [(point.since, point.until), (start.since, start.until)]
            days = [day for since, until in periods for day in days_between(since, until)]
            some = QUESTIONS_FOR_NAMES
            questions = (it for day in days for it in self._questions(line_id, day, most=some))
            words = traffic.name_the_words(found, questions)
        # A word without a name says little, so one of them is enough, and only without better ones.
        nameless = [it for it in found if it.kind is InputKind.WORDS and it.value not in words]
        left_out = {it.value for it in (nameless if words else nameless[1:])}
        return [
            replace(it, label=self._label(it, words))
            for it in found
            if it.kind is not InputKind.WORDS or it.value not in left_out
        ]

    def _label(self, move: InputMove, words: Mapping[str, str]) -> str:
        if move.kind is InputKind.TASK:
            special = {NO_TASK: "no task named", UNKNOWN_TASK: "a task that the router lacks"}
            return special.get(move.value, move.value)
        if move.kind is InputKind.LENGTH:
            return traffic.length_words(move.value)
        if move.kind is InputKind.WORDS:
            return words.get(move.value, UNKNOWN_WORD)
        try:
            return self._parts.router.get_agent(move.value).name
        except Exception:  # only a name
            return move.value

    def _judge(
        self, session: Session, line_id: str, point: TrafficPoint, found: Sequence[InputMove]
    ) -> TrafficPoint:
        if not found:
            reason = f"People ask the same as at the start ({_span(point)})."
            return replace(point, state=PointState.NO_CLEAR_CHANGE, reason=reason)
        expected = {
            InputKind(kind) for row in self.expected(session, line_id) for kind in row.kinds
        }
        moves = tuple(replace(it, is_expected=it.kind in expected) for it in found)
        news = [it for it in moves if not it.is_expected]
        return replace(
            point,
            moves=moves,
            state=PointState.CHANGED if news else PointState.EXPECTED,
            reason=" ".join(_move_words(it) for it in _largest_of_each_kind(news or moves)),
        )

    def expected(self, session: Session, line_id: str) -> Sequence[ExpectedRow]:
        now = self._now()
        query = select(ExpectedRow).where(
            ExpectedRow.line_id == line_id, ExpectedRow.set_at <= now, ExpectedRow.until > now
        )
        return session.scalars(query.order_by(ExpectedRow.until, ExpectedRow.id)).all()

    def _alert(self, line: ModelLine, point: TrafficPoint) -> None:
        kinds = [AlertKind.INPUTS_CHANGED]
        if point.state is PointState.CHANGED:
            news = [it for it in point.moves if not it.is_expected]
            self._alerts.raise_alert(
                Problem(
                    kind=AlertKind.INPUTS_CHANGED,
                    title=f"{line.name}: people ask something else than before",
                    detail=f"{point.reason} This alone does not say that the answers got worse.",
                    next_step="Look at what changed. Add such questions to the test set, or say "
                    "that the change is expected.",
                    findings=tuple(
                        CheckFinding(
                            key=f"inputs:{kind.value}",
                            title=_KIND_WORDS[kind],
                            detail=" ".join(_move_words(it) for it in news if it.kind is kind),
                        )
                        for kind in InputKind
                        if any(it.kind is kind for it in news)
                    ),
                    line_id=line.id,
                )
            )
        elif point.state is PointState.EXPECTED:
            self._alerts.end(line.id, kinds, "Somebody said that this change is expected.")
        elif point.state is PointState.NO_CLEAR_CHANGE:
            self._alerts.end(line.id, kinds, "People ask the same as at the start again.")

    def compare_again(self, session: Session, line: ModelLine) -> None:
        """The newest day, after somebody changed what it is judged by."""
        row = session.get(TrafficRow, line.id)
        if row is not None and row.read_until is not None:
            self._compare(session, line, row.read_until, is_newest=True)


def _profile(row: TrafficDayRow) -> Profile:
    return Profile(
        requests=row.requests,
        questions=row.questions,
        counts=_COUNTS.validate_python(row.counts),
    )


def _largest_of_each_kind(moves: Sequence[InputMove]) -> list[InputMove]:
    found = (next((it for it in moves if it.kind is kind), None) for kind in InputKind)
    return [it for it in found if it is not None]


def _span(point: TrafficPoint) -> str:
    return f"{point.size:,} requests in {(point.until - point.since).days} days"


def _move_words(move: InputMove) -> str:
    is_known = move.label != UNKNOWN_WORD
    names = {
        InputKind.TASK: f"The task “{move.label}” makes up",
        InputKind.AGENT: f"The agent “{move.label}” sends",
        InputKind.LENGTH: f"The length “{move.label}” makes up",
        InputKind.WORDS: f"The word “{move.label}” is in"
        if is_known
        else "A word that cannot be shown any more is in",
    }
    what = "questions" if move.kind is InputKind.WORDS else "requests"
    now, before = percent(move.share), percent(move.start_share)
    return f"{names[move.kind]} {now} of the {what}, and it was {before}."
