"""Does a live version clearly fail? Numbers and words only: nothing here changes anything.

The figures come from the log of the router. It names each model that was asked and gave no
answer, also when another model answered the request in the end. So a version that always fails is
seen, even if no user has noticed it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nx_engine.contracts.monitoring import (
    CheckState,
    FailureCause,
    FailureRule,
    HealthState,
    LiveCheck,
    PartResult,
    PointState,
    StepBackRules,
    StepBackRulesNotValidError,
    TrafficPoint,
    Trend,
)
from nx_engine.contracts.router import (
    MAX_LIMIT,
    DecisionEntry,
    DecisionFilter,
    Result,
    Router,
    RouteRequest,
    Verdict,
)
from nx_engine.modules.monitoring.judge import limits

Z = 4.0
"""The share of failures has to be above the limit by four standard errors (proposed), because the
app looks twice a minute. With 20 requests and a limit of 25% that is 13 failures, with 1,000
requests it is 305. See the simulation in docs/decisions/E18.4.md."""
ALL_FAILED = 10
"""So many failures without one answer are enough, although fewer requests came (proposed)."""
LASTS = timedelta(minutes=2)
"""A model server that crashed starts again by itself in this time (proposed)."""
ENOUGH_TO_COMPARE = 5
"""So many requests of another model line say whether it fails at the same time (proposed)."""
MOST_PAGES = 10
_NO_ANSWER = frozenset({Result.FAILED, Result.INTERRUPTED, Result.ANSWERED_BY_FALLBACK})

# The codes of the gateway, from `RULES` in gateway/nx_gateway/fallback.py.
PAUSED = "router.model_paused"
"""It was not asked, because it had failed again and again just before. That counts as a failure:
the gateway asks it by one request after each pause, so nearly all others would go unseen."""
BUSY = "router.model_busy"
UNREACHABLE = "router.model_unreachable"
NOT_ITS_FAULT = frozenset(
    {
        "router.request_too_long",
        "router.answer_too_large",
        "router.model_refused_request",
        "router.model_key_missing",
        "router.gateway_stopped",
        "router.internal_error",
    }
)
"""The request did not fit, or the gateway itself had a problem."""
_WORDS = {
    PAUSED: "it was paused after several failures in a row",
    BUSY: "too many requests at once",
    UNREACHABLE: "its model server could not be reached",
    "router.model_failed": "its model server gave an error",
    "router.model_broke_off": "the connection broke off",
    "router.model_too_slow": "the answer did not start in time",
    "router.model_stopped": "the answer stopped in the middle",
    "router.time_limit": "the answer was not complete in time",
    "router.answer_not_readable": "the answer could not be read",
    "router.model_key_refused": "its model server refused the key",
    "router.model_not_found": "its model server does not have the model",
}


# Reading the log


@dataclass(frozen=True, slots=True, kw_only=True)
class Failure:
    """One request that got no answer from one model."""

    model_id: str
    """The version, or the target for a model that is not ours."""
    at: datetime
    code: str
    request: RouteRequest
    """What decided about the way of this request. It has no text."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FailureLog:
    since: datetime
    """Everything after this was read."""
    failures: tuple[Failure, ...]

    def of(self, model_id: str, since: datetime) -> list[Failure]:
        return [it for it in self.failures if it.model_id == model_id and it.at >= since]


def read_failures(router: Router, since: datetime, until: datetime) -> FailureLog:
    """The newest first. When there are very many, a shorter time is enough to judge by."""
    where = DecisionFilter(since=since, until=until, results=_NO_ANSWER)
    found: list[Failure] = []
    cursor = None
    for _ in range(MOST_PAGES):
        page = router.list_decisions(where, cursor=cursor, limit=MAX_LIMIT)
        for entry in page.items:
            found += failures_in(entry)
        cursor = page.next_cursor
        if cursor is None:
            return FailureLog(since=since, failures=tuple(found))
    read_from = page.items[-1].at
    return FailureLog(since=read_from, failures=tuple(it for it in found if it.at >= read_from))


def failures_in(entry: DecisionEntry) -> Iterator[Failure]:
    codes = {
        candidate.version_id or candidate.target_id: candidate.reason_code
        for candidate in entry.decision.candidates
        if candidate.verdict is Verdict.FAILED
    }
    last = entry.version_id or entry.decision.target_id
    if entry.result is not Result.ANSWERED_BY_FALLBACK and last is not None:
        # The last one that was asked. Its answer broke off, or nothing else was allowed.
        codes.setdefault(last, entry.error_code or "")
    request = request_of(entry)
    for model_id, code in codes.items():
        if code not in NOT_ITS_FAULT:
            yield Failure(model_id=model_id, at=entry.at, code=code, request=request)


def request_of(entry: DecisionEntry) -> RouteRequest:
    """The same kind of request again, for the question who else would answer it."""

    def said(name: str) -> str | None:
        value = entry.details.get(name)
        return value if isinstance(value, str) else None

    return RouteRequest(
        agent_id=entry.decision.agent_id,
        task=entry.decision.task,
        data_class=said("data_class"),
        region=said("region"),
        user_group=said("user_group"),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Figures:
    """How one model has answered in one period."""

    since: datetime
    until: datetime
    answered: int = 0
    codes: Mapping[str, int] = field(default_factory=dict)
    first_failure: datetime | None = None
    last_failure: datetime | None = None
    p95_seconds: float | None = None

    @property
    def failed(self) -> int:
        return sum(self.codes.values())

    @property
    def requests(self) -> int:
        return self.answered + self.failed

    @property
    def share(self) -> float:
        return self.failed / self.requests if self.requests else 0.0

    @property
    def lasted(self) -> timedelta:
        if self.first_failure is None or self.last_failure is None:
            return timedelta()
        return self.last_failure - self.first_failure

    def mostly(self, code: str) -> bool:
        """Of the requests that reached it."""
        asked = self.failed - self.codes.get(PAUSED, 0)
        return 2 * self.codes.get(code, 0) > asked


def figures_of(
    router: Router,
    log: FailureLog,
    model_id: str,
    since: datetime,
    until: datetime,
    *,
    is_ours: bool = True,
) -> Figures:
    since = max(since, log.since)
    mine = DecisionFilter(
        since=since,
        until=until,
        version_id=model_id if is_ours else None,
        target_id=None if is_ours else model_id,
    )
    rows = router.usage(mine)
    # Of a request that another model had to answer, the time says nothing about this one.
    alone = DecisionFilter(
        since=since,
        until=until,
        version_id=mine.version_id,
        target_id=mine.target_id,
        results=frozenset({Result.ANSWERED}),
    )
    slowest = router.latency(alone).total_ms_p95
    failures = log.of(model_id, since)
    moments = [it.at for it in failures]
    return Figures(
        since=since,
        until=until,
        answered=sum(max(0, row.requests - row.failed - row.cancelled) for row in rows),
        codes=Counter(it.code for it in failures),
        first_failure=min(moments, default=None),
        last_failure=max(moments, default=None),
        p95_seconds=None if slowest is None else slowest / 1000,
    )


# Judging


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """A version clearly fails."""

    rule: FailureRule
    reason: str
    cause: FailureCause
    cause_detail: str


@dataclass(frozen=True, slots=True)
class Other:
    """A live version of another model line, in the same minutes."""

    name: str
    figures: Figures


def by_errors(
    rules: StepBackRules, now: Figures, lately: Figures, others: Collection[Other] = ()
) -> Finding | None:
    """``lately`` is the last part of the same period: it has to fail still."""
    lasts = min(LASTS, timedelta(minutes=rules.minutes) / 2)
    if not _clearly_too_many(rules, now) or now.lasted < lasts:
        return None
    if lately.failed == 0 or lately.share <= rules.most_errors:
        return None
    cause, detail = _cause(rules, now, others)
    return Finding(
        rule=FailureRule.ERRORS,
        reason=f"{_count(now.failed)} of {_count(now.requests)} requests in the last "
        f"{_minutes(now)} got no answer from it: {_codes(now)}.",
        cause=cause,
        cause_detail=detail,
    )


def _clearly_too_many(rules: StepBackRules, now: Figures) -> bool:
    if now.answered == 0 and now.failed >= min(ALL_FAILED, rules.fewest_requests):
        return True
    if now.requests < rules.fewest_requests:
        return False
    return limits(now.failed, now.requests, z=Z)[0] > rules.most_errors


def _cause(
    rules: StepBackRules, now: Figures, others: Collection[Other]
) -> tuple[FailureCause, str]:
    measured = [it for it in others if it.figures.requests >= ENOUGH_TO_COMPARE]
    failing = [it for it in measured if it.figures.share > rules.most_errors]
    if failing and 2 * len(failing) >= len(measured):
        return FailureCause.COMPUTER, at_the_same_time([it.name for it in failing])
    if now.mostly(BUSY):
        return (
            FailureCause.LOAD,
            "More requests come at once than it can answer. The version itself may be fine.",
        )
    if now.mostly(UNREACHABLE):
        return (
            FailureCause.SERVER,
            "Its model server could not be reached. The version itself may be fine.",
        )
    return FailureCause.NOT_KNOWN, "The app cannot see where the failures come from."


def at_the_same_time(names: Sequence[str]) -> str:
    shown = " and ".join(names[:2]) if len(names) <= 2 else f"{names[0]} and {len(names) - 1} more"
    return (
        f"{shown} {'fails' if len(names) == 1 else 'fail'} at the same time. So the cause is this "
        "computer, its GPU or its network, and not this version."
    )


def by_latency(
    rules: StepBackRules, now: Figures, lately: Figures, others: Collection[Other] = ()
) -> Finding | None:
    limit = rules.slowest_seconds
    if limit is None or now.answered < rules.fewest_requests:
        return None
    if not (_is_slower(now, limit) and _is_slower(lately, limit)):
        return None
    measured = [it for it in others if it.figures.answered >= ENOUGH_TO_COMPARE]
    slow = [it.name for it in measured if _is_slower(it.figures, limit)]
    if slow and 2 * len(slow) >= len(measured):
        cause, detail = FailureCause.COMPUTER, at_the_same_time(slow)
    else:
        cause = FailureCause.NOT_KNOWN
        detail = "The app cannot see why. Long questions or a busy GPU make each version slow."
    return Finding(
        rule=FailureRule.LATENCY,
        reason=f"5 of 100 answers took {_seconds(now.p95_seconds)} or longer in the last "
        f"{_minutes(now)}. The limit is {_seconds(limit)}.",
        cause=cause,
        cause_detail=detail,
    )


def _is_slower(figures: Figures, limit: float) -> bool:
    return figures.p95_seconds is not None and figures.p95_seconds > limit


THE_ANSWERS = "The answers themselves are worse. This is not the network and not the GPU."


def fell_in_check(check: LiveCheck, rules: StepBackRules) -> PartResult | None:
    """What fell the most in a check, when it fell clearly and far enough."""
    if check.state is not CheckState.WORSE or rules.quality_drop is None:
        return None
    fallen = [
        part
        for part in check.parts
        if part.trend is Trend.WORSE and (part.change or 0.0) <= -rules.quality_drop
    ]
    return min(fallen, key=lambda it: it.change or 0.0, default=None)


def by_checks(part: PartResult) -> Finding:
    name = "all cases" if part.name is None else f"“{part.name}”"
    return Finding(
        rule=FailureRule.QUALITY,
        reason=f"Two tests in a row were clearly worse. Of {name}, {_percent(part.rate)} are "
        f"right now. At the start it was {_percent(part.start_rate or 0.0)}.",
        cause=FailureCause.VERSION,
        cause_detail=THE_ANSWERS,
    )


def by_live_answers(point: TrafficPoint, rules: StepBackRules) -> Finding | None:
    if (
        rules.quality_drop is None
        or point.state is not PointState.CHANGED
        or point.rate is None
        or point.start_rate is None
        or point.rate - point.start_rate > -rules.quality_drop
    ):
        return None
    return Finding(
        rule=FailureRule.QUALITY,
        reason=f"{_percent(point.rate)} of {_count(point.size)} scored live answers are as good as "
        f"those of the reference. At the start it was {_percent(point.start_rate)}.",
        cause=FailureCause.VERSION,
        cause_detail=THE_ANSWERS,
    )


def health(rules: StepBackRules, now: Figures) -> tuple[HealthState, str]:
    """For a version without a finding. Too few requests never look like good news."""
    span = _minutes(now)
    if now.requests == 0:
        return HealthState.TOO_FEW, f"No request came in the last {span}."
    failed = f" {_count(now.failed)} of them got no answer." if now.failed else ""
    if now.requests < rules.fewest_requests:
        many = "1 request" if now.requests == 1 else f"{_count(now.requests)} requests"
        return (
            HealthState.TOO_FEW,
            f"Only {many} came in the last {span}, and {rules.fewest_requests} are needed to say "
            f"anything.{failed}",
        )
    limit = rules.slowest_seconds
    if now.share > rules.most_errors:
        return (
            HealthState.NOT_CLEAR,
            f"{_count(now.failed)} of {_count(now.requests)} requests in the last {span} got no "
            "answer from it. This may be chance, or over already.",
        )
    if limit is not None and _is_slower(now, limit):
        return (
            HealthState.NOT_CLEAR,
            f"5 of 100 answers took {_seconds(now.p95_seconds)} or longer in the last {span}. "
            "This may be chance, or over already.",
        )
    return (
        HealthState.WORKS,
        f"{_count(now.answered)} of {_count(now.requests)} requests in the last {span} got an "
        "answer from it.",
    )


# The rules


def check_rules(rules: StepBackRules) -> None:
    def refuse(detail: str, next_step: str) -> None:
        raise StepBackRulesNotValidError(detail, next_step=next_step)

    if not rules.is_on and not (rules.off_reason or "").strip():
        refuse(
            "Without this, a version that fails keeps answering until a person does something. So "
            "it needs a reason.",
            "Write why the app may not step back by itself.",
        )
    if not 2 <= rules.minutes <= 1440:
        refuse("The app can look at 2 minutes to 24 hours.", "Choose a time in between.")
    if not 5 <= rules.fewest_requests <= 100_000:
        refuse("With fewer than 5 requests, chance decides.", "Choose a number from 5 to 100,000.")
    if not 0.05 <= rules.most_errors <= 0.95:
        refuse("The share of failures is not possible.", "Choose a share from 5% to 95%.")
    if rules.slowest_seconds is not None and not 0.1 <= rules.slowest_seconds <= 3600:
        refuse("This time is not possible.", "Choose from 0.1 to 3,600 seconds, or no limit.")
    if rules.quality_drop is not None and not 0.05 <= rules.quality_drop <= 1:
        refuse(
            "A drop of less than 5 points can be chance.",
            "Choose from 5 to 100 points, or do not look at the quality.",
        )


# Words


def _codes(figures: Figures) -> str:
    ordered = sorted(figures.codes.items(), key=lambda it: (-it[1], it[0]))
    named = [f"{_WORDS.get(code, 'another error')} ({_count(many)})" for code, many in ordered[:3]]
    return ", ".join(named)


def _minutes(figures: Figures) -> str:
    minutes = max(1, round((figures.until - figures.since).total_seconds() / 60))
    if minutes >= 120:
        return f"{round(minutes / 60)} hours"
    return "minute" if minutes == 1 else f"{minutes} minutes"


def _count(number: int) -> str:
    return f"{number:,}"


def _seconds(value: float | None) -> str:
    return f"{value or 0:.1f} seconds"


def _percent(share: float) -> str:
    return f"{share * 100:.1f}%"
