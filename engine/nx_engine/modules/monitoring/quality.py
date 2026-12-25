"""How good the answers to real users are, against those of the reference.

A sample of the stored answers is drawn for each whole day. The same answers are drawn again after
a crash, and each one is scored once. No text is kept here.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import Select, delete, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import BudgetScope, BudgetState
from nx_engine.contracts.evaluation import LiveScore
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.monitoring import (
    AlertKind,
    CheckFinding,
    LiveSampleSettings,
    PointState,
    TrafficKind,
    TrafficPoint,
)
from nx_engine.contracts.projects import ModelLine
from nx_engine.contracts.registry import Version, VersionStatus
from nx_engine.core.ids import new_id
from nx_engine.modules.monitoring import traffic
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.comparisons import (
    Comparisons,
    LiveParts,
    StartCause,
    Stop,
    days_between,
    last_whole_day,
    open_start,
    percent,
    point_row,
    reason_of,
    start_is_measured,
    too_little,
)
from nx_engine.modules.monitoring.judge import MOST_ERRORS, Share, difference, limits
from nx_engine.modules.monitoring.models import LiveSampleRow, TrafficRow, TrafficStartRow
from nx_engine.modules.monitoring.traffic import DAY, LONGEST, MIN_SCORED

_log = logging.getLogger(__name__)

GIVE_UP_AFTER = timedelta(days=7)
"""An answer that could not be scored for so long is left out (proposed)."""
KEEP_SAMPLES = timedelta(days=90)
"""The points stay."""

WAITING, GOOD, BAD, NOT_SCORED, GONE = "waiting", "good", "bad", "not_scored", "gone"
_SETTINGS = TypeAdapter(LiveSampleSettings)


class Quality:
    def __init__(
        self,
        parts: LiveParts,
        alerts: Alerts,
        comparisons: Comparisons,
        closing: CancelToken,
    ) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._comparisons = comparisons
        self._closing = closing

    def look_at(self, line: ModelLine, live: Sequence[Version]) -> Stop | None:
        with self._read() as session:
            row = session.get(TrafficRow, line.id)
        if row is None or not _SETTINGS.validate_python(row.settings).is_on:
            return None
        end = last_whole_day(self._now())
        self._draw(line, live, row, end)
        problem = self._parts.traces.problem(line.project_id)
        no_more = (
            None
            if problem is None
            else Stop(problem, "Store live requests, or turn the sample off.")
        )
        if self.count_waiting(line.id) == 0 and (no_more or self._has_points(line.id, live, end)):
            return no_more
        stopped = self._score(line.id, end)
        if stopped is not None or self._closing.cancelled:
            return stopped
        failed = no_more  # what was stored before that is scored all the same
        for version in live:
            with self._session() as session:
                failed = self._compare(session, line, version, end) or failed
        if failed is None:
            reason = "The answers can be scored again."
            self._alerts.end(line.id, [AlertKind.QUALITY_NOT_SCORED], reason)
        return failed

    def _draw(
        self, line: ModelLine, live: Sequence[Version], row: TrafficRow, end: datetime
    ) -> None:
        settings = _SETTINGS.validate_python(row.settings)
        versions = {it.id for it in live}
        oldest = end - GIVE_UP_AFTER
        for day in days_between(max(row.drawn_until or oldest, oldest), end):
            drawn = [
                (traffic.chance(it.id), it.id, it.version_id, it.task)
                for it in self._parts.traces.between(line.id, day, day + DAY)
                if it.can_be_scored
                and it.version_id in versions
                and traffic.is_drawn(it.id, settings.task_rates.get(it.task or "", settings.rate))
            ]
            with self._session() as session:
                known = set(
                    session.scalars(
                        select(LiveSampleRow.trace_id).where(LiveSampleRow.line_id == line.id)
                    )
                )
                for _, trace_id, version_id, task in sorted(drawn)[: settings.most_a_day]:
                    if trace_id not in known:
                        session.add(
                            LiveSampleRow(
                                id=new_id(),
                                line_id=line.id,
                                version_id=version_id or "",
                                trace_id=trace_id,
                                task=task,
                                day=day,
                                result=WAITING,
                            )
                        )
                self._comparisons.row(session, line).drawn_until = day + DAY
                session.execute(
                    delete(LiveSampleRow).where(
                        LiveSampleRow.line_id == line.id, LiveSampleRow.day < day - KEEP_SAMPLES
                    )
                )

    def _score(self, line_id: str, end: datetime) -> Stop | None:
        """Scores what waits. When something stops it, the rest waits for the next try."""
        with self._session() as session:
            for row in session.scalars(_waiting(line_id)):
                if row.day < end - GIVE_UP_AFTER:
                    row.result = NOT_SCORED
        with self._read() as session:
            waiting = session.scalars(
                _waiting(line_id).order_by(LiveSampleRow.day, LiveSampleRow.id)
            ).all()
        if not waiting:
            return None
        scorer = self._parts.scoring.live_scorer(line_id)
        if scorer.problem is not None:
            return Stop(scorer.problem, scorer.next_step or "Open the evaluation of this line.")
        if self.budget(line_id) is None:
            return Stop("No budget is set for it.", "Set a monthly budget for the live sample.")
        for row in waiting:
            trace = self._parts.traces.get(row.trace_id)
            score = None
            if trace is not None:
                try:
                    score = self._parts.scoring.score_live_answer(
                        line_id,
                        trace.messages,
                        trace.answer,
                        job_id=job_id(line_id),
                        local_only=trace.local_only,
                        cancel=self._closing,
                    )
                except Exception as error:
                    return reason_of(error, "An answer of the line %s was not scored", line_id)
            if self._closing.cancelled:
                return None
            self._keep_score(row.id, score)
            if score is not None:
                self._tell_the_agent(row.trace_id, score)
        return None

    def _tell_the_agent(self, trace_id: str, score: LiveScore) -> None:
        """A bad answer shows up among the failures of its agent. The score is kept already, so a
        problem there stops nothing here."""
        try:
            self._parts.traces.note_grade(trace_id, score)
        except Exception:
            _log.exception("A score of the live sample did not reach the failures of its agent")

    def _keep_score(self, sample_id: str, score: LiveScore | None) -> None:
        with self._session() as session:
            row = session.get(LiveSampleRow, sample_id)
            if row is None:  # the line was deleted, or the sample was turned off
                return
            row.scored_at = self._now()
            if score is None:
                row.result = GONE
                return
            row.result = NOT_SCORED if score.is_good is None else GOOD if score.is_good else BAD
            row.reference_key, row.reference_name = score.reference_key, score.reference_name
            row.judge_key, row.judge_name = score.judge_key, score.judge_name

    def _compare(
        self, session: Session, line: ModelLine, version: Version, end: datetime
    ) -> Stop | None:
        oldest = end - LONGEST * DAY
        rows = session.scalars(
            select(LiveSampleRow).where(
                LiveSampleRow.line_id == line.id,
                LiveSampleRow.day >= oldest,
                LiveSampleRow.day < end,
            )
        ).all()
        start = self._start_for(session, line.id, rows, end)
        fitting = [
            row
            for row in rows
            if row.version_id == version.id
            and row.result in (GOOD, BAD)
            and (row.reference_key, row.judge_key) == (start.reference_key, start.judge_key)
        ]
        sizes = Counter(row.day for row in fitting)
        is_measured = start.until is not None
        since = oldest if is_measured else start.since
        width = traffic.window(sizes, end, MIN_SCORED, since)
        first = max(end - (width or LONGEST) * DAY, since)
        good = sum(row.result == GOOD and row.day >= first for row in fitting)
        size = sum(row.day >= first for row in fitting)
        missed = sum(
            row.version_id == version.id and row.result == NOT_SCORED and row.day >= first
            for row in rows
        )
        low, high = limits(good, size) if size else (None, None)
        point = TrafficPoint(
            kind=TrafficKind.QUALITY,
            version_id=version.id,
            version_name=version.name,
            since=first,
            until=end,
            size=size,
            good=good,
            rate=good / size if size else None,
            low=low,
            high=high,
            not_scored=missed,
            state=PointState.STARTING,
            reason="",
        )
        stopped = None
        if missed > MOST_ERRORS * (size + missed) and size + missed >= MIN_SCORED:
            stopped = Stop(
                f"{missed} of {size + missed} drawn answers of {version.name} got no score, "
                "so the others say too little.",
                "Look at the judge and at the reference model of this line. Texts that have to "
                "stay on this computer need models that run here.",
            )
            point = replace(point, state=PointState.NOT_RUN, reason=stopped.reason)
        elif not width:
            point = too_little(
                point, "scored answers", MIN_SCORED, is_measured=is_measured or since <= oldest
            )
        elif not is_measured:
            _measure(start, version, first, end, good, size)
            point = replace(point, reason=start_is_measured(width, size, "scored answers"))
        else:
            point = self._judge(session, line.id, version, point, start)
        self._comparisons.keep_point(session, line.id, point)
        self._alert(line, version, point)
        return stopped

    def _start_for(
        self, session: Session, line_id: str, rows: Sequence[LiveSampleRow], end: datetime
    ) -> TrafficStartRow:
        """The start that fits the reference and the judge of the newest score. With another one
        of them the old results say nothing, so the comparison starts anew."""
        start = open_start(session, line_id, TrafficKind.QUALITY)
        scored = [row for row in rows if row.result in (GOOD, BAD) and row.scored_at is not None]
        newest = max(scored, key=lambda row: (row.scored_at, row.id), default=None)
        reason, cause = "The first scored answers.", StartCause.FIRST
        if start is not None and newest is not None and start.reference_key is not None:
            if start.reference_key != newest.reference_key:
                reason = _changed("reference", start.reference_name, newest.reference_name)
                cause = StartCause.REFERENCE
            elif start.judge_key != newest.judge_key:
                reason = _changed("judge", start.judge_name, newest.judge_name)
                cause = StartCause.JUDGE
            else:
                return start
            start.ended_at = self._now()
            session.flush()
            start = None
        if start is None:
            keys = None if newest is None else (newest.reference_key, newest.judge_key)
            days = [it.day for it in scored if (it.reference_key, it.judge_key) == keys]
            first = min(days, default=end - DAY)
            start = self._comparisons.new_start(
                session, line_id, TrafficKind.QUALITY, first, reason, cause
            )
        if newest is not None:
            start.reference_key, start.reference_name = newest.reference_key, newest.reference_name
            start.judge_key, start.judge_name = newest.judge_key, newest.judge_name
        return start

    def _judge(
        self,
        session: Session,
        line_id: str,
        version: Version,
        point: TrafficPoint,
        start: TrafficStartRow,
    ) -> TrafficPoint:
        change, low, high = difference(
            Share.of(point.good, point.size, z=traffic.Z_QUALITY),
            Share.of(start.good, start.size, z=traffic.Z_QUALITY),
        )
        rate, start_rate = point.rate or 0.0, start.good / start.size
        at_start = f"At the start it was {percent(start_rate)}"
        if start.version_id != version.id:
            at_start += f" ({start.version_name})"
        reason = f"{percent(rate)} of {point.size:,} answers are as good as those of the reference."
        point = replace(point, start_rate=start_rate, reason=f"{reason} {at_start}.")
        if high < 0 and change <= -traffic.MIN_DROP:
            return replace(point, state=PointState.CHANGED)
        if low > 0 and change >= traffic.MIN_DROP:
            if start.version_id != version.id and version.status is VersionStatus.LIVE:
                # A better version is measured by what it can do itself.
                start.ended_at = self._now()
                session.flush()
                because = f"{version.name} is clearly better than {start.version_name}."
                new = self._comparisons.new_start(
                    session, line_id, TrafficKind.QUALITY, point.since, because, StartCause.BETTER
                )
                new.reference_key, new.reference_name = start.reference_key, start.reference_name
                new.judge_key, new.judge_name = start.judge_key, start.judge_name
                _measure(new, version, point.since, point.until, point.good, point.size)
            return replace(point, state=PointState.BETTER)
        return replace(point, state=PointState.NO_CLEAR_CHANGE)

    def _alert(self, line: ModelLine, version: Version, point: TrafficPoint) -> None:
        if point.state is PointState.CHANGED:
            self._alerts.raise_alert(
                Problem(
                    kind=AlertKind.QUALITY_FELL,
                    title=f"{line.name}, {version.name}: the live answers got worse",
                    detail=point.reason,
                    next_step="Look at the questions of these days. You can go back to the "
                    "version before.",
                    findings=(
                        CheckFinding(
                            key="quality", title="Quality of the live answers", detail=point.reason
                        ),
                    ),
                    line_id=line.id,
                    version_id=version.id,
                )
            )
        elif point.state in (PointState.NO_CLEAR_CHANGE, PointState.BETTER):
            reason = "The live answers are as good as at the start again."
            self._alerts.end(version.id, [AlertKind.QUALITY_FELL], reason)

    def count_waiting(self, line_id: str) -> int:
        query = select(func.count()).select_from(_waiting(line_id).subquery())
        with self._read() as session:
            return session.scalar(query) or 0

    def _has_points(self, line_id: str, live: Sequence[Version], end: datetime) -> bool:
        with self._read() as session:
            rows = [point_row(session, line_id, TrafficKind.QUALITY, it.id, end) for it in live]
        return all(row is not None and row.point["state"] != PointState.NOT_RUN for row in rows)

    def stopped(self, line: ModelLine, *, needs_budget: bool = True) -> Stop | None:
        """Why no live answer can be scored now."""
        line_id = line.id
        if (problem := self._parts.traces.problem(line.project_id)) is not None:
            return Stop(problem, "Until then, the checks on the schedule test the live model.")
        scorer = self._parts.scoring.live_scorer(line_id)
        if scorer.problem is not None:
            return Stop(scorer.problem, scorer.next_step or "Open the evaluation of this line.")
        if needs_budget and self.budget(line_id) is None:
            return Stop("No budget is set for it.", "Set a monthly budget for the live sample.")
        return None

    def budget(self, line_id: str) -> BudgetState | None:
        found = self._parts.cost.budgets(BudgetScope.JOB, job_id(line_id))
        return found[0][1] if found else None


def job_id(line_id: str) -> str:
    """The ledger books the scores under this job, and its budget is a budget of this job."""
    return f"live-sample:{line_id}"


def _waiting(line_id: str) -> Select[LiveSampleRow]:
    return select(LiveSampleRow).where(
        LiveSampleRow.line_id == line_id, LiveSampleRow.result == WAITING
    )


def _measure(
    start: TrafficStartRow, version: Version, since: datetime, until: datetime, good: int, size: int
) -> None:
    start.since, start.until = since, until
    start.good, start.size = good, size
    start.version_id, start.version_name = version.id, version.name


def _changed(what: str, old: str | None, new: str | None) -> str:
    if old == new:
        return f"The {what} changed ({new}: another version or other settings)."
    return f"The {what} changed from {old} to {new}."
