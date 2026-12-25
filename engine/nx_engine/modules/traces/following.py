"""Did a theme get smaller after the next version (TRC-7)?

The app puts the failures before and after into the themes by the same rule, and compares how
large their share is.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from math import sqrt
from typing import Any

import numpy as np
from sqlalchemy import func, select

from nx_engine.contracts.llm import CallRefusedError, CancelToken, LlmCallFailedError
from nx_engine.contracts.traces import TraceFilter, TracesError
from nx_engine.modules.traces.failures import LEAST, Failures, Found, was_judged
from nx_engine.modules.traces.filters import filter_from
from nx_engine.modules.traces.grouping import Shape, Vectors, nearest
from nx_engine.modules.traces.models import FollowUpRow, GroupingRow, ThemeRow, TraceRow
from nx_engine.modules.traces.ports import JOB_FOLLOW_UP, Ports
from nx_engine.modules.traces.reading import fits
from nx_engine.modules.traces.theming import GroupingFailedError, ThemeKind, Theming
from nx_engine.modules.traces.vectors import QuestionVectors
from nx_engine.modules.traces.work import HowFar, TraceWorkState, Works

MOST_VERSIONS = 20
"""Those that answered most. A router can use many models."""
type _Who = tuple[str | None, str | None]
"""The version that answered. Without one, the name of the model."""
_Z = 1.959963984540054
"""For an interval that is right 95 times in 100."""


class ThemeTrend(StrEnum):
    SMALLER = "smaller"
    LARGER = "larger"
    NO_CLEAR_CHANGE = "no_clear_change"
    TOO_FEW = "too_few"
    """Fewer than 30 answers, or so few that even none in this theme could be chance."""


class NotGroupedYetError(TracesError):
    code = "traces.not_grouped_yet"
    status = 409
    next_step = "Wait until the themes are there."


@dataclass(slots=True, kw_only=True)
class Period:
    """What was answered in a time, by one version or by all of them."""

    version_id: str | None = None
    model: str | None = None
    """The model that answered, when no tuned version did."""
    is_new: bool = False
    """It gave no answer before."""
    requests: int = 0
    judged: int = 0
    """Those where somebody or something can say whether the answer was good."""
    themes: Counter[str] = field(default_factory=Counter)
    """The failures in each theme, by its ID. In the time before, every theme is there."""

    def to_row(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "model": self.model,
            "is_new": self.is_new,
            "requests": self.requests,
            "judged": self.judged,
            "themes": dict(self.themes),
        }

    @classmethod
    def of_row(cls, row: Mapping[str, Any]) -> Period:
        return cls(**{**row, "themes": Counter(row["themes"])})

    def share_of(self, theme: ThemeRow) -> tuple[int, int]:
        """How many failures of a theme there were, and among how many answers. Whether there was
        an answer at all is known of every request."""
        out_of = self.requests if theme.kind == ThemeKind.ERROR else self.judged
        return self.themes[theme.id], out_of


class Following:
    def __init__(
        self, ports: Ports, failures: Failures, vectors: QuestionVectors, theming: Theming
    ) -> None:
        self._ports = ports
        self._failures = failures
        self._vectors = vectors
        self._theming = theming
        self._works = Works("traces-follow-up")

    def start(self, grouping_id: str) -> None:
        grouping = self._theming.row(grouping_id)
        if grouping.state != TraceWorkState.DONE:
            raise NotGroupedYetError("These failures are not in themes yet.")
        before = self.row(grouping_id)
        if before is not None and before.state == TraceWorkState.RUNNING:
            return
        with self._ports.session() as session:
            row = session.get(FollowUpRow, grouping_id, with_for_update=True)
            if row is None:
                row = FollowUpRow(
                    grouping_id=grouping_id, project_id=grouping.project_id, counts=[]
                )
                session.add(row)
            row.state, row.problem, row.next_step = TraceWorkState.RUNNING, None, None
            row.done = row.total = 0
            row.job_id = None
            row.made_by = self._ports.security.identity.current().name
            row.made_at = self._ports.now()
            self._ports.security.audit.record(
                "traces.follow_up_started",
                "trace_grouping",
                grouping_id,
                {},
                project_id=grouping.project_id,
                session=session,
            )
        job_id = self._ports.jobs.submit(
            JOB_FOLLOW_UP,
            {"work_id": grouping_id},
            grouping.project_id,
            title="Count the themes of failures again",
            screen_path=f"/traces/themes?project={grouping.project_id}&grouping={grouping_id}",
        )
        with self._ports.session() as session:
            session.get_one(FollowUpRow, grouping_id).job_id = job_id

    def row(self, grouping_id: str) -> FollowUpRow | None:
        with self._ports.read_session() as session:
            return session.get(FollowUpRow, grouping_id)

    # The work, in a thread of the engine that the job follows

    def begin(self, grouping_id: str) -> None:
        self._works.begin(grouping_id, self._run)

    def how_far(self, grouping_id: str) -> HowFar:
        is_over = self._works.is_over(grouping_id)
        row = self.row(grouping_id)
        if row is None:  # The project was deleted.
            return HowFar(done=0, total=0, is_over=True)
        return HowFar(done=row.done, total=row.total, is_over=is_over)

    def halt(self, grouping_id: str) -> None:
        self._works.halt(grouping_id)

    def close(self) -> None:
        self._works.close()

    def end(
        self,
        grouping_id: str,
        state: TraceWorkState,
        problem: str | None = None,
        next_step: str | None = None,
    ) -> Mapping[str, Any]:
        self._works.drop(grouping_id)
        with self._ports.session() as session:
            row = session.get(FollowUpRow, grouping_id, with_for_update=True)
            if row is None:
                return {}
            if row.state == TraceWorkState.RUNNING:
                row.state, row.problem, row.next_step = state, problem, next_step
                self._ports.security.audit.record(
                    "traces.follow_up_ended",
                    "trace_grouping",
                    grouping_id,
                    {"state": state.value},
                    project_id=row.project_id,
                    session=session,
                )
            return {"versions": max(len(row.counts) - 1, 0)}

    def _run(self, grouping_id: str, cancel: CancelToken) -> None:
        grouping = self._theming.row(grouping_id)
        with self._ports.read_session() as session:
            themes = session.scalars(
                select(ThemeRow).where(ThemeRow.grouping_id == grouping_id)
            ).all()
        now = self._ports.now()
        first = filter_from(grouping.wanted, grouping.project_id)
        turn = min(first.until or grouping.made_at, grouping.made_at)
        # A new version has another name, and maybe another model behind it.
        later = replace(first, since=turn, until=now, version_id=None, model=None)
        first = replace(first, until=turn)
        found_first, first = self._newest(first)
        found_later, later = self._newest(later)
        homes = self._sort(grouping, themes, [*found_first, *found_later], cancel)
        if cancel.cancelled:
            return
        before, after = self._count(first), self._count(later)
        whole = Period(
            requests=sum(it.requests for it in before.values()),
            judged=sum(it.judged for it in before.values()),
            themes=Counter({theme.id: 0 for theme in themes}),
        )
        for it in found_first:
            whole.themes.update(homes.get(it.id, ()))
        for it in found_later:
            if (period := after.get(_who(it.version_id, it.model))) is not None:
                period.themes.update(homes.get(it.id, ()))
        for who, period in after.items():
            period.is_new = who not in before
        most = sorted(
            after.values(), key=lambda it: (-it.requests, it.version_id or "", it.model or "")
        )
        with self._ports.session() as session:
            row = session.get(FollowUpRow, grouping_id, with_for_update=True)
            if row is not None and row.state == TraceWorkState.RUNNING:
                row.counts = [it.to_row() for it in (whole, *most[:MOST_VERSIONS])]
                row.counted_at = now

    def _newest(self, where: TraceFilter) -> tuple[Sequence[Found], TraceFilter]:
        """The failures, and the time in which these are all of them."""
        found, since = self._failures.newest(where)
        return found, replace(where, since=since) if since is not None else where

    def _sort(
        self,
        grouping: GroupingRow,
        themes: Sequence[ThemeRow],
        found: Iterable[Found],
        cancel: CancelToken,
    ) -> dict[str, list[str]]:
        """The themes of each failure: one, and the part of it that it fits into, and so on."""
        inside: defaultdict[str | None, list[ThemeRow]] = defaultdict(list)
        for theme in sorted(themes, key=lambda it: it.place):
            inside[theme.parent_id].append(theme)
        errors = {it.error_code or "": it.id for it in inside[None] if it.kind == ThemeKind.ERROR}
        others = {
            parent_id: next((it.id for it in rows if it.kind == ThemeKind.OTHER), None)
            for parent_id, rows in inside.items()
        }
        homes: dict[str, list[str]] = {}
        talks = []
        for it in found:
            if not it.is_silent:
                talks.append(it.id)
            elif theme_id := errors.get(it.error_code or "") or others[None]:
                homes[it.id] = [theme_id]
        vectors = self._vectors_of(grouping, talks, cancel)
        if cancel.cancelled:
            return {}

        def go_in(ids: Sequence[str], shape: bytes | None, parent_id: str | None) -> None:
            known = [it for it in ids if it in vectors]
            places: Sequence[int | None] = []
            if shape is not None and known:
                rows = np.stack([vectors[it] for it in known])
                places = nearest(rows, Shape.from_bytes(shape, rows.shape[1]))
            place_of = dict(zip(known, places, strict=False))
            by_place = {it.place: it for it in inside[parent_id] if it.kind == ThemeKind.MEANING}
            members: defaultdict[int, list[str]] = defaultdict(list)
            for trace_id in ids:
                place = place_of.get(trace_id)
                if place is not None and place in by_place:
                    homes.setdefault(trace_id, []).append(by_place[place].id)
                    members[place].append(trace_id)
                elif (other := others.get(parent_id)) is not None:
                    homes.setdefault(trace_id, []).append(other)
            for place, some in members.items():
                if (theme := by_place[place]).shape is not None:
                    go_in(some, theme.shape, theme.id)

        go_in(talks, grouping.shape, None)
        return homes

    def _vectors_of(
        self, grouping: GroupingRow, trace_ids: Sequence[str], cancel: CancelToken
    ) -> dict[str, Vectors]:
        if grouping.model is None or not trace_ids:
            return {}
        row = self.row(grouping.id)
        questions = self._vectors.questions(trace_ids)
        try:
            self._vectors.make(
                grouping.project_id,
                questions,
                job_id=row.job_id if row is not None else None,
                cancel=cancel,
                done=lambda count: self._note(grouping.id, done=count, total=len(questions)),
                same_as=grouping.model,
            )
        except (CallRefusedError, LlmCallFailedError) as error:
            if cancel.cancelled:
                return {}
            raise GroupingFailedError(error.detail, next_step=error.next_step) from None
        return self._vectors.read(trace_ids, grouping.model)

    def _count(self, where: TraceFilter) -> dict[_Who, Period]:
        """All answers of the time, by the one that gave them."""
        where = replace(where, states=frozenset(), opinions=frozenset())
        query = (
            select(
                TraceRow.version_id,
                TraceRow.model,
                func.count(),
                func.count().filter(was_judged()),
            )
            .where(*fits(where, self._ports.now()))
            .group_by(TraceRow.version_id, TraceRow.model)
        )
        found: dict[_Who, Period] = {}
        with self._ports.read_session() as session:
            for version_id, model, requests, judged in session.execute(query):
                who = _who(version_id, model)
                period = found.setdefault(who, Period(version_id=who[0], model=who[1]))
                period.requests += requests
                period.judged += judged
        return found

    def _note(self, grouping_id: str, *, done: int, total: int) -> None:
        with self._ports.session() as session:
            if (row := session.get(FollowUpRow, grouping_id)) is not None:
                row.done, row.total = done, total


def _who(version_id: str | None, model: str | None) -> _Who:
    """A tuned version counts as one, whatever its model was called."""
    return version_id, model if version_id is None else None


def trend(before: tuple[int, int], after: tuple[int, int]) -> ThemeTrend:
    """Whether the share is another one now, or whether that can be chance."""
    if min(before[1], after[1]) < LEAST:
        return ThemeTrend.TOO_FEW
    low, high = _difference(before, after)
    if high < 0:
        return ThemeTrend.SMALLER
    if low > 0:
        return ThemeTrend.LARGER
    could_be_seen = before[0] > 0 and _difference(before, (0, after[1]))[1] < 0
    return ThemeTrend.NO_CLEAR_CHANGE if could_be_seen else ThemeTrend.TOO_FEW


def _difference(before: tuple[int, int], after: tuple[int, int]) -> tuple[float, float]:
    """The interval of the change of a share: method 10 in Newcombe 1998,
    https://doi.org/10.1002/(SICI)1097-0258(19980430)17:8<873::AID-SIM779>3.0.CO;2-I."""
    old, new = before[0] / before[1], after[0] / after[1]
    old_low, old_high = _wilson(*before)
    new_low, new_high = _wilson(*after)
    change = new - old
    return (
        change - sqrt((new - new_low) ** 2 + (old_high - old) ** 2),
        change + sqrt((new_high - new) ** 2 + (old - old_low) ** 2),
    )


def _wilson(count: int, size: int) -> tuple[float, float]:
    share, square = count / size, _Z * _Z
    middle = (share + square / (2 * size)) / (1 + square / size)
    half = _Z * sqrt(share * (1 - share) / size + square / (4 * size * size)) / (1 + square / size)
    return max(0.0, middle - half), min(1.0, middle + half)
