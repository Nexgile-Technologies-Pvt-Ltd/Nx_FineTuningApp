"""The contract tests. They run against the fake, and against the real module
once it is there: add it to the `make` fixture."""

from __future__ import annotations

import math
from collections.abc import Callable

import pytest

from nx_engine.contracts.evaluation import (
    BlindLimitReachedError,
    Evaluation,
    EvaluationError,
    GateNotPassedError,
    GateStatus,
    RuleStatus,
    RunNotFoundError,
    RunState,
    Subject,
    SubjectNotUsableError,
    TestSetNotFoundError,
)
from nx_engine.fakes import evaluation as fake


@pytest.fixture(params=[fake.FakeEvaluation], ids=["fake"])
def make(request: pytest.FixtureRequest) -> Callable[[], Evaluation]:
    factory: Callable[[], Evaluation] = request.param
    return factory


CANDIDATE = Subject.version(fake.PASSED_VERSION_ID)


def test_satisfies_the_interface(make: Callable[[], Evaluation]) -> None:
    assert isinstance(make(), Evaluation)


def test_a_run_keeps_the_three_results_apart(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    run = evaluation.get_run(evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE).id)
    assert run.state is RunState.SUCCEEDED
    assert run.score is not None and run.score.rate is not None
    assert run.against_frontier is not None and run.against_frontier.reference_score is not None
    assert run.against_live is not None
    assert not run.against_live.available
    assert run.against_live.unavailable_reason


def test_a_run_names_the_version_of_the_test_set(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    latest = evaluation.get_test_set(fake.CLAIMS_TEST_SET_ID).version
    assert evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE).test_set_version == latest
    older = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE, test_set_version=1)
    assert older.test_set_version == 1


def test_the_same_key_gives_the_same_run(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    first = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE, idempotency_key="a")
    second = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE, idempotency_key="a")
    third = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE, idempotency_key="b")
    assert first.id == second.id != third.id


def test_only_a_run_with_the_blind_part_uses_up_a_look(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    before = evaluation.get_test_set(fake.CLAIMS_TEST_SET_ID)
    evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE)
    assert evaluation.get_test_set(before.id).blind_runs_used == before.blind_runs_used
    run = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE, include_blind=True)
    assert run.included_blind
    assert evaluation.get_test_set(before.id).blind_runs_used == before.blind_runs_used + 1


def test_the_blind_limit_is_enforced(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    test_set = evaluation.get_test_set(fake.CLAIMS_TEST_SET_ID)
    for _ in range(test_set.blind_run_limit - test_set.blind_runs_used):
        evaluation.run(test_set.id, CANDIDATE, include_blind=True)
    with pytest.raises(BlindLimitReachedError) as refused:
        evaluation.run(test_set.id, CANDIDATE, include_blind=True)
    assert "new blind cases" in refused.value.next_step


@pytest.mark.parametrize(
    ("version_id", "status"),
    [
        (fake.PASSED_VERSION_ID, GateStatus.PASSED),
        (fake.FAILED_CRITICAL_VERSION_ID, GateStatus.NOT_PASSED),
        (fake.TOO_FEW_CASES_VERSION_ID, GateStatus.NOT_PASSED),
        (fake.NOT_MEASURED_VERSION_ID, GateStatus.NOT_MEASURED),
        (fake.OUT_OF_DATE_VERSION_ID, GateStatus.OUT_OF_DATE),
        ("a version nobody knows", GateStatus.NOT_MEASURED),
    ],
)
def test_only_a_passed_gate_lets_a_version_through(
    make: Callable[[], Evaluation], version_id: str, status: GateStatus
) -> None:
    evaluation = make()
    result = evaluation.gate(version_id)
    assert result.status is status
    assert result.version_id == version_id
    assert result.summary and result.next_step
    assert result.passed == (status is GateStatus.PASSED)
    if result.passed:
        assert evaluation.require_passed(version_id).id == result.id
        assert all(rule.is_ok for rule in result.rules)
    else:
        with pytest.raises(GateNotPassedError) as refused:
            evaluation.require_passed(version_id)
        assert refused.value.result.status is status


def test_every_rule_names_its_value_and_limit(make: Callable[[], Evaluation]) -> None:
    for rule in make().gate(fake.FAILED_CRITICAL_VERSION_ID).rules:
        assert rule.title and rule.detail and rule.unit
        assert rule.value is not None and rule.limit is not None and rule.distance is not None


def test_too_few_cases_never_pass(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    run = evaluation.run(fake.SMALL_TEST_SET_ID, Subject.stock_model("sample-small-model"))
    assert not evaluation.assess(run.id).passed
    gate = evaluation.gate(fake.TOO_FEW_CASES_VERSION_ID)
    assert RuleStatus.NOT_ENOUGH_CASES in [rule.status for rule in gate.rules]
    assert not gate.passed


def test_errors_say_what_to_do(make: Callable[[], Evaluation]) -> None:
    evaluation = make()
    calls: list[tuple[type[EvaluationError], Callable[[], object]]] = [
        (TestSetNotFoundError, lambda: evaluation.run("nope", CANDIDATE)),
        (TestSetNotFoundError, lambda: evaluation.get_test_set("nope")),
        (TestSetNotFoundError, lambda: evaluation.get_test_set(fake.CLAIMS_TEST_SET_ID, version=9)),
        (RunNotFoundError, lambda: evaluation.get_run("nope")),
        (RunNotFoundError, lambda: evaluation.assess("nope")),
        (
            SubjectNotUsableError,
            lambda: evaluation.run(
                fake.CLAIMS_TEST_SET_ID, Subject.with_retrieval("sample-model", "nobody")
            ),
        ),
    ]
    for kind, call in calls:
        with pytest.raises(kind) as raised:
            call()
        assert raised.value.code.startswith("evaluation.")
        assert raised.value.detail and raised.value.next_step


def test_a_test_set_shows_counts_and_no_text(make: Callable[[], Evaluation]) -> None:
    test_set = make().get_test_set(fake.CLAIMS_TEST_SET_ID)
    assert test_set.open_cases + test_set.blind_cases == sum(s.cases for s in test_set.slices)
    assert [s.name for s in test_set.slices if s.warning] == ["Sample: Travel"]


# --- The fake's own tools -------------------------------------------------


def test_the_fake_takes_results_and_gates_of_your_own() -> None:
    evaluation = fake.FakeEvaluation()
    evaluation.set_result("weak", passed=100, cases=200, latency_p95_ms=None, cost_micros=None)
    weak = evaluation.run(fake.CLAIMS_TEST_SET_ID, Subject.stock_model("weak"))
    assert weak.score is not None and weak.score.rate == 0.5
    assert weak.performance.latency_p95_ms is None and weak.performance.cost_micros is None
    assert not evaluation.assess(weak.id).passed
    evaluation.set_result("strong", passed=199, cases=200)
    strong = evaluation.run(fake.CLAIMS_TEST_SET_ID, Subject.stock_model("strong"))
    assert evaluation.assess(strong.id).passed
    evaluation.set_gate("my-version", GateStatus.PASSED)
    assert evaluation.gate("my-version").passed


def test_the_fake_can_leave_a_run_open() -> None:
    evaluation = fake.FakeEvaluation(finish_at_once=False)
    run = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE)
    assert run.state is RunState.QUEUED and run.score is None
    assert not evaluation.assess(run.id).passed
    assert evaluation.finish(run.id).state is RunState.SUCCEEDED
    broken = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE)
    failed = evaluation.finish(broken.id, failure_reason="Sample: the model server stopped.")
    assert failed.state is RunState.FAILED and failed.failure_reason
    stopped = evaluation.run(fake.CLAIMS_TEST_SET_ID, CANDIDATE)
    assert evaluation.cancel_run(stopped.id).state is RunState.CANCELLED
    assert [r.id for r in evaluation.list_runs(fake.CLAIMS_LINE_ID)] == [
        stopped.id,
        broken.id,
        run.id,
    ]


@pytest.mark.parametrize(("cases", "limit"), [(500, 0.006), (100, 0.03)])
def test_the_limits_from_the_requirements(cases: int, limit: float) -> None:
    score = fake.make_score(cases, cases)
    assert score.failure_limit is not None
    assert math.isclose(score.failure_limit, limit, rel_tol=0.02)


def test_no_cases_give_no_number() -> None:
    score = fake.make_score(0, 0)
    assert score.rate is None and score.interval is None and score.failure_limit is None
