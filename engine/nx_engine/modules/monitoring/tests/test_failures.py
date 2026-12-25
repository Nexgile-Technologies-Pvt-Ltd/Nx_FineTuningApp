"""What the numbers say about a version, without the rest of the app."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from nx_engine.contracts.monitoring import (
    CheckState,
    FailureCause,
    HealthState,
    LiveCheck,
    PartResult,
    PointState,
    StepBackRules,
    TrafficKind,
    TrafficPoint,
    Trend,
)
from nx_engine.contracts.router import (
    Candidate,
    Decision,
    DecisionEntry,
    ModelKind,
    Result,
    Verdict,
)
from nx_engine.core.ids import new_id
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.modules.monitoring import failures
from nx_engine.modules.monitoring.failures import Figures, Finding, Other

from .crowd import LoggedRouter
from .support import NOON

RULES = StepBackRules()


def figures(answered: int, failed: int, *, lasted: float = 5, **codes: int) -> Figures:
    named = {f"router.{code}": many for code, many in codes.items()}
    return Figures(
        since=NOON,
        until=NOON + timedelta(minutes=10),
        answered=answered,
        codes=named or ({"router.model_failed": failed} if failed else {}),
        first_failure=NOON,
        last_failure=NOON + timedelta(minutes=lasted),
    )


def errors(now: Figures, *others: Other) -> Finding | None:
    return failures.by_errors(RULES, now, now, others)


@pytest.mark.parametrize(
    ("answered", "failed", "is_clear"),
    [
        (0, 9, False),
        (0, 10, True),  # not one answer
        (5, 13, False),  # fewer than 20 requests
        (8, 12, False),
        (7, 13, True),
        (700, 300, False),
        (680, 320, True),
    ],
)
def test_clearly_too_many(answered: int, failed: int, *, is_clear: bool) -> None:
    assert (errors(figures(answered, failed)) is not None) is is_clear


def test_failures_have_to_last() -> None:
    assert errors(figures(0, 100, lasted=1.5)) is None
    assert errors(figures(0, 100, lasted=2)) is not None


def test_it_has_to_fail_still() -> None:
    now = figures(100, 100)
    assert failures.by_errors(RULES, now, figures(50, 0)) is None
    assert failures.by_errors(RULES, now, figures(50, 10)) is None
    assert failures.by_errors(RULES, now, figures(5, 30)) is not None


def test_the_reason_names_the_kinds_of_errors() -> None:
    found = errors(figures(400, 0, model_stopped=1200, model_too_slow=30, made_up=2))
    assert found is not None
    assert found.reason == (
        "1,232 of 1,632 requests in the last 10 minutes got no answer from it: the answer "
        "stopped in the middle (1,200), the answer did not start in time (30), another error (2)."
    )
    assert found.cause is FailureCause.NOT_KNOWN


def test_a_paused_model_hides_no_cause() -> None:
    found = errors(figures(10, 0, model_paused=90, model_unreachable=6, model_failed=1))
    assert found is not None and found.cause is FailureCause.SERVER


def test_the_cause_is_the_computer_only_when_others_fail_as_well() -> None:
    now = figures(0, 50)
    fine, bad = Other("Fine, v1", figures(50, 1)), Other("Bad, v2", figures(5, 45))
    rare = Other("Rare, v1", figures(0, 3))
    causes = [
        found.cause
        for others in ((), (fine,), (rare,), (fine, fine, bad), (fine, bad), (bad,))
        if (found := errors(now, *others)) is not None
    ]
    assert causes == [FailureCause.NOT_KNOWN] * 4 + [FailureCause.COMPUTER] * 2


def test_words_for_a_version_that_works() -> None:
    assert failures.health(RULES, figures(118, 2)) == (
        HealthState.WORKS,
        "118 of 120 requests in the last 10 minutes got an answer from it.",
    )
    state, reason = failures.health(RULES, figures(2, 1))
    assert (state, reason) == (
        HealthState.TOO_FEW,
        "Only 3 requests came in the last 10 minutes, and 20 are needed to say anything. 1 of "
        "them got no answer.",
    )
    assert failures.health(RULES, figures(70, 30))[0] is HealthState.NOT_CLEAR


# The log


def entry(result: Result, *candidates: Candidate, code: str | None = None) -> DecisionEntry:
    last = candidates[-1]
    return DecisionEntry(
        id=new_id(),
        at=NOON,
        decision=Decision(
            policy_version_id="p",
            policy_number=1,
            agent_id="a",
            task=None,
            rule_ids=(),
            candidates=candidates,
            reason="",
            target_id=last.target_id,
        ),
        result=result,
        project_id="p",
        line_id=CLAIMS_LINE_ID,
        version_id=last.version_id,
        error_code=code,
        details={"data_class": "internal", "has_tools": True},
    )


def candidate(name: str, code: str | None = None, *, ours: bool = True) -> Candidate:
    return Candidate(
        target_id=name,
        target_name=name,
        kind=ModelKind.TUNED,
        verdict=Verdict.CHOSEN if code is None else Verdict.FAILED,
        reason_code=code or "router.in_order",
        reason="",
        version_id=name if ours else None,
    )


def test_who_failed_is_read_from_the_whole_decision() -> None:
    first, busy = candidate("v1", "router.model_failed"), candidate("v2", "router.model_busy")
    cases = [
        (entry(Result.ANSWERED_BY_FALLBACK, first, candidate("x", ours=False)), {"v1"}),
        (entry(Result.FAILED, first, busy, code="router.model_busy"), {"v1", "v2"}),
        # A stream that broke off: nobody else was asked, so the decision still says "chosen".
        (entry(Result.INTERRUPTED, candidate("v1"), code="router.model_stopped"), {"v1"}),
        (entry(Result.FAILED, candidate("v1"), code="router.model_refused_request"), set()),
        (entry(Result.INTERRUPTED, candidate("v1"), code="router.gateway_stopped"), set()),
    ]
    for one, expected in cases:
        found = list(failures.failures_in(one))
        assert {it.model_id for it in found} == expected
        assert all(it.request.data_class == "internal" for it in found)


def test_a_very_long_log_is_read_from_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(failures, "MOST_PAGES", 2)
    monkeypatch.setattr(failures, "MAX_LIMIT", 10)
    router = LoggedRouter(FakeRegistry())
    failed = entry(Result.FAILED, candidate("v1"), code="router.model_failed")
    for second in range(50):
        router.log(replace(failed, id=new_id(), at=NOON + timedelta(seconds=second)))
    log = failures.read_failures(router, NOON, NOON + timedelta(minutes=1))
    assert log.since == NOON + timedelta(seconds=30)
    assert len(log.failures) == 20
    # The answers are counted from the same moment, so the share stays right.
    found = failures.figures_of(router, log, "v1", NOON, NOON + timedelta(minutes=1))
    assert (found.since, found.failed) == (log.since, 20)


# The quality


def check(*changes: float, state: CheckState = CheckState.WORSE) -> LiveCheck:
    return LiveCheck(
        id=new_id(),
        line_id="l",
        version_id="v",
        version_name="v3",
        state=state,
        by_hand=False,
        due_at=NOON,
        is_late=False,
        parts=tuple(
            PartResult(
                name=f"part {number}",
                cases=100,
                passed=50,
                errors=0,
                rate=0.5,
                low=0.4,
                high=0.6,
                start_rate=0.5 - change,
                change=change,
                trend=Trend.WORSE,
            )
            for number, change in enumerate(changes)
        ),
    )


def test_what_fell_the_most_is_named() -> None:
    found = failures.fell_in_check(check(-0.02, -0.3, -0.12), RULES)
    assert found is not None and found.name == "part 1"
    assert failures.fell_in_check(check(-0.09), RULES) is None
    assert failures.fell_in_check(check(-0.5, state=CheckState.NOT_RUN), RULES) is None
    assert failures.fell_in_check(check(-0.5), StepBackRules(quality_drop=None)) is None


@pytest.mark.parametrize(
    ("rate", "state", "is_found"),
    [
        (0.6, PointState.CHANGED, True),
        (0.78, PointState.CHANGED, False),
        (0.6, PointState.NO_CLEAR_CHANGE, False),
        (None, PointState.NOT_RUN, False),
    ],
)
def test_the_live_sample(rate: float | None, state: PointState, *, is_found: bool) -> None:
    point = TrafficPoint(
        kind=TrafficKind.QUALITY,
        since=NOON,
        until=NOON,
        size=1200,
        state=state,
        reason="",
        rate=rate,
        start_rate=0.85,
    )
    found = failures.by_live_answers(point, RULES)
    assert (found is not None) is is_found
    if found is not None:
        assert found.reason.startswith("60.0% of 1,200 scored live answers are as good")
