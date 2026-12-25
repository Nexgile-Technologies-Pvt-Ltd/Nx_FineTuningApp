"""What the `monitoring` module offers the other modules.

It tests every version that answers real users at set times, and compares the result with the
one at release (MON-1, MON-2)::

    registry.get(Monitoring).watch(line_id)        the next check, the last one, open alerts
    registry.get(Monitoring).alerts(line_id=...)   what needs attention
    registry.get(Monitoring).check_now(line_id)    after you changed something about a live version

"The model got worse" and "the check did not run" are two kinds of alert. **Do not read "no
alert" as "all is well".** Ask ``LineWatch.state``: it is ``FINE`` only after a check that ran,
in time.

Rates are fractions from 0 to 1. Times are UTC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError

TOPIC_ALERT = "monitoring.alert"
"""Data: `alert_id`, `kind`, `line_id`, `state`. For a new alert, a new finding, and its end."""
TOPIC_CHECK = "monitoring.check"
"""Data: `check_id`, `line_id`, `version_id`, `state`. Each time a check changes its state."""

DEFAULT_LIMIT = 50


# When


class CheckEvery(StrEnum):
    HOUR = "hour"
    SIX_HOURS = "six_hours"
    DAY = "day"
    WEEK = "week"


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchSchedule:
    """When a model line is checked. A line gets one by itself when a version goes live."""

    every: CheckEvery = CheckEvery.DAY
    at: str = "02:00"
    """For a day and a week: hours and minutes, by the clock of this computer."""
    weekday: int = 0
    """For a week. 0 is Monday."""
    test_set_id: str | None = None
    """None means the test set that the release was decided with."""
    time_limit_minutes: int = 240
    """A check that takes longer is stopped, and counts as "did not run" (proposed)."""
    is_on: bool = True
    off_reason: str | None = None
    """Why somebody turned the checks off. The screens show it until they are on again."""


# Checks


class CheckState(StrEnum):
    WAITING = "waiting"
    """It is due, and another check runs first."""
    RUNNING = "running"
    FINE = "fine"
    WORSE = "worse"
    """Below a limit of the policy, or clearly worse than at release."""
    NOT_RUN = "not_run"
    """It did not start, stopped, took too long, or has too many errors to say anything."""
    SKIPPED = "skipped"
    """The version did not answer real users any more when its turn came."""

    @property
    def has_ended(self) -> bool:
        return self not in (CheckState.WAITING, CheckState.RUNNING)


class StartKind(StrEnum):
    """Where the result comes from that a check is compared with."""

    RELEASE = "release"
    FIRST_CHECK = "first_check"
    """The test at release has no result that can be used."""
    NEW_TEST_SET = "new_test_set"
    """The test set changed, so the old result says nothing about the new cases."""


class Trend(StrEnum):
    BETTER = "better"
    WORSE = "worse"
    NO_CLEAR_CHANGE = "no_clear_change"
    """The change is inside the uncertainty. This is no alert."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PartResult:
    """All cases, or one part of the test set, against the starting value."""

    name: str | None
    """None stands for all cases."""
    cases: int
    passed: int
    errors: int
    rate: float
    low: float | None
    high: float | None
    start_rate: float | None = None
    change: float | None = None
    change_low: float | None = None
    change_high: float | None = None
    trend: Trend | None = None
    """None when there is nothing to compare with."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckFinding:
    """One thing that is wrong, for example a part of the test set that fell."""

    key: str
    """The same problem has the same key in the next check."""
    title: str
    detail: str
    slice: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveCheck:
    """One test of one live version."""

    id: str
    line_id: str
    version_id: str
    version_name: str
    state: CheckState
    by_hand: bool
    due_at: datetime
    is_late: bool
    """The computer was off or busy at the time. It ran as soon as it could."""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    run_id: str | None = None
    """The test run in ``evaluation``."""
    test_set_id: str | None = None
    test_set_version: int | None = None
    parts: tuple[PartResult, ...] = ()
    """All cases first."""
    findings: tuple[CheckFinding, ...] = ()
    reason: str | None = None
    """Why it did not run."""
    next_step: str | None = None
    start_kind: StartKind | None = None
    is_start: bool = False
    """Its result is the new starting value. There was nothing to compare it with."""
    notes: tuple[str, ...] = ()


# Alerts


class AlertKind(StrEnum):
    WORSE = "worse"
    NOT_RUN = "not_run"
    MAY_NOT_SERVE = "may_not_serve"
    """The version answers real users, and it may not, or soon may not any more."""
    BROKEN_LINKS = "broken_links"
    """The trace from versions to documents has holes."""


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchAlert:
    """One problem. When it comes up again, ``count`` goes up and no new alert is made."""

    id: str
    kind: AlertKind
    title: str
    detail: str
    next_step: str
    findings: tuple[CheckFinding, ...]
    line_id: str | None
    """None for an alert about the whole workspace."""
    version_id: str | None
    check_id: str | None
    """The newest check that found it."""
    count: int
    first_at: datetime
    last_at: datetime
    is_open: bool
    closed_at: datetime | None = None
    closed_by: str | None = None
    close_reason: str | None = None


# One line


class WatchState(StrEnum):
    """The most urgent thing about a line. Only ``FINE`` is good news."""

    NO_LIVE_VERSION = "no_live_version"
    OFF = "off"
    """Somebody turned the checks off."""
    NEEDS_ATTENTION = "needs_attention"
    OVERDUE = "overdue"
    """A check should have started by now, and has not."""
    NOT_CHECKED_YET = "not_checked_yet"
    FINE = "fine"


@dataclass(frozen=True, slots=True, kw_only=True)
class LineWatch:
    line_id: str
    line_name: str
    project_id: str
    state: WatchState
    reason: str
    """Why it is in this state, in one sentence."""
    schedule: WatchSchedule
    next_check_at: datetime | None
    """None only when the checks are off, or when no version is live."""
    live_versions: tuple[str, ...]
    """The names of the versions that answer real users now."""
    running: LiveCheck | None
    last: LiveCheck | None
    """The newest check that has ended."""
    alerts: tuple[WatchAlert, ...]
    """The open ones."""


# Errors


class LineNotWatchedError(NotFoundError):
    code = "monitoring.line_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such model line.", next_step="Open the list, and choose a model line."
        )


class NothingToCheckError(ConflictError):
    code = "monitoring.nothing_to_check"

    def __init__(self) -> None:
        super().__init__(
            "No version of this model line answers real users, so there is nothing to check.",
            next_step="Release a version, and give it traffic.",
        )


class CheckNotFoundError(NotFoundError):
    code = "monitoring.check_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such check.", next_step="Open the model line, and choose a check."
        )


class AlertNotFoundError(NotFoundError):
    code = "monitoring.alert_not_found"

    def __init__(self) -> None:
        super().__init__("There is no such alert.", next_step="Load the list of alerts again.")


class ScheduleNotValidError(InvalidError):
    code = "monitoring.schedule_not_valid"


# The calls


@runtime_checkable
class Monitoring(Protocol):
    def watch(self, line_id: str) -> LineWatch:
        """How a model line is doing. Raises LineNotWatchedError."""
        ...

    def alerts(
        self,
        *,
        line_id: str | None = None,
        only_open: bool = True,
        limit: int = DEFAULT_LIMIT,
    ) -> Sequence[WatchAlert]:
        """The newest first. Without ``line_id``, those of the whole workspace."""
        ...

    def checks(self, line_id: str, *, limit: int = DEFAULT_LIMIT) -> Sequence[LiveCheck]:
        """The newest first."""
        ...

    def check_now(self, line_id: str) -> Sequence[LiveCheck]:
        """Test each version of the line that answers real users, as soon as no other check
        runs. A version whose check already waits or runs gets no second one. Raises
        NothingToCheckError and LineNotWatchedError."""
        ...
