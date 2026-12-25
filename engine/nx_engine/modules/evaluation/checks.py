"""One question for a build pipeline: may this version be released? (EVL-13)

A check is every test run that the rules of the line look at. It has no row of its own: it is
whatever the runs and the gate say now. So a pipeline that broke off asks for the result later
with nothing but the ID of the version, and two pipelines that ask at once share their runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from nx_engine.contracts.evaluation import (
    EvaluationError,
    EvaluationRun,
    GateResult,
    GateStatus,
    RunState,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.registry import Registry
from nx_engine.modules.evaluation.gates import Gates
from nx_engine.modules.evaluation.policy import GeneralMode, Policies
from nx_engine.modules.evaluation.runs import Runs


class NoTestSetError(EvaluationError):
    code = "evaluation.no_deciding_test_set"
    status = 409
    next_step = "Make a test set for this line, or choose one in the rules for a release."


class CheckState(StrEnum):
    NOT_STARTED = "not_started"
    """A test that the rules ask for has no run yet."""
    RUNNING = "running"
    PAUSED = "paused"
    """A person or the app paused a run. It goes on when somebody resumes it."""
    STOPPED = "stopped"
    """A run failed or was cancelled, and no other one took its place."""
    PASSED = "passed"
    NOT_PASSED = "not_passed"


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckRun:
    """One test that the rules ask for."""

    test_set_id: str
    test_set_version: int
    test_set_name: str
    kind: TestSetKind
    run_id: str | None = None
    state: RunState | None = None
    """None while there is no run."""
    cases_done: int = 0
    cases_total: int = 0
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseCheck:
    version_id: str
    version_name: str
    line_id: str
    state: CheckState
    finished: bool
    """Nothing changes any more until somebody does something."""
    passed: bool
    summary: str
    next_step: str | None
    runs: tuple[CheckRun, ...]
    gate: GateResult


_WORDS = {
    TestSetKind.QUALITY: "the test set",
    TestSetKind.SAFETY: "the safety cases",
    TestSetKind.GENERAL: "the tests of general skills",
}


class Checks:
    def __init__(self, *, runs: Runs, gates: Gates, policies: Policies, registry: Registry) -> None:
        self._runs = runs
        self._gates = gates
        self._policies = policies
        self._registry = registry

    def start(self, version_id: str, *, trigger: str) -> ReleaseCheck:
        """Starts every test that has no run yet for this version. The others are left alone, so
        a second call starts nothing."""
        version = self._registry.get(version_id)
        needed = self._needed(version.line_id)
        if not any(test_set.kind is TestSetKind.QUALITY for test_set, _ in needed):
            raise NoTestSetError("This model line has no test set that decides about a release.")
        for test_set, with_blind in needed:
            self._runs.start_once(
                test_set.id, version_id, include_blind=with_blind, trigger=trigger
            )
        return self.read(version_id)

    def read(self, version_id: str) -> ReleaseCheck:
        version = self._registry.get(version_id)
        tests = [
            _test(test_set, self._newest(version_id, version.line_id, test_set, with_blind))
            for test_set, with_blind in self._needed(version.line_id)
        ]
        gate = self._gates.gate(version_id)
        state, summary, next_step = _state(tests, gate)
        return ReleaseCheck(
            version_id=version_id,
            version_name=version.name,
            line_id=version.line_id,
            state=state,
            finished=state not in (CheckState.NOT_STARTED, CheckState.RUNNING, CheckState.PAUSED),
            passed=state is CheckState.PASSED,
            summary=summary,
            next_step=next_step,
            runs=tuple(tests),
            gate=gate,
        )

    def _needed(self, line_id: str) -> list[tuple[TestSet, bool]]:
        """The test sets that the rules look at, and whether their blind cases count."""
        policy = self._policies.current(line_id)
        sets = self._gates.deciding(line_id, policy)
        wanted = [
            (sets.quality, policy.policy.blind),
            (sets.safety, False),
            (None if policy.policy.general is GeneralMode.OFF else sets.general, False),
        ]
        return [
            (test_set, with_blind and test_set.blind_cases > 0)
            for test_set, with_blind in wanted
            if test_set is not None
        ]

    def _newest(
        self, version_id: str, line_id: str, test_set: TestSet, with_blind: bool
    ) -> EvaluationRun | None:
        """The newest run that can still give the result, or else the newest one."""
        fitting = [
            run
            for run in self._runs.list(
                line_id, version_id=version_id, test_set_id=test_set.id, limit=200
            )
            if run.test_set_version == test_set.version
            and run.included_blind >= with_blind
            and run.subject.prompt is None
        ]
        alive = [run for run in fitting if run.state not in _ENDED_BADLY]
        return next(iter(alive or fitting), None)


_ENDED_BADLY = (RunState.FAILED, RunState.CANCELLED)


def _test(test_set: TestSet, run: EvaluationRun | None) -> CheckRun:
    problem = None
    if run is not None and run.state in (*_ENDED_BADLY, RunState.PAUSED):
        problem = run.failure_reason or (
            "It was cancelled." if run.state is RunState.CANCELLED else None
        )
    return CheckRun(
        test_set_id=test_set.id,
        test_set_version=test_set.version,
        test_set_name=test_set.name,
        kind=test_set.kind,
        run_id=None if run is None else run.id,
        state=None if run is None else run.state,
        cases_done=0 if run is None else run.cases_done,
        cases_total=0 if run is None else run.cases_total,
        problem=problem,
    )


def _state(tests: list[CheckRun], gate: GateResult) -> tuple[CheckState, str, str | None]:
    if stopped := [test for test in tests if test.state in _ENDED_BADLY]:
        why = " ".join(filter(None, (test.problem for test in stopped)))
        return (
            CheckState.STOPPED,
            f"The run with {_WORDS[stopped[0].kind]} has no result. {why}".strip(),
            "Start the check again.",
        )
    if paused := [test for test in tests if test.state is RunState.PAUSED]:
        return (
            CheckState.PAUSED,
            f"The run with {_WORDS[paused[0].kind]} is paused. {paused[0].problem or ''}".strip(),
            "Resume it on its page.",
        )
    if any(test.state in (RunState.QUEUED, RunState.RUNNING) for test in tests):
        done = sum(test.cases_done for test in tests)
        total = sum(test.cases_total for test in tests)
        return CheckState.RUNNING, f"{done} of {total} answers are there.", None
    # What the gate decided already counts more than a test that nobody started. Without one of
    # them the rules say themselves what is missing.
    if gate.status is GateStatus.PASSED:
        return CheckState.PASSED, gate.summary, gate.next_step
    if missing := [test for test in tests if test.run_id is None]:
        return (
            CheckState.NOT_STARTED,
            f"There is no run yet with {_WORDS[missing[0].kind]}.",
            "Start the check.",
        )
    if not tests:
        return CheckState.NOT_STARTED, gate.summary, gate.next_step
    return CheckState.NOT_PASSED, gate.summary, gate.next_step
