"""The contract tests. They run against the fake and against the real module."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from nx_engine.contracts.evaluation import (
    AnswerToGrade,
    BlindLimitReachedError,
    BlindState,
    CaseChange,
    CasePassage,
    Difference,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    GateNotPassedError,
    GateStatus,
    LiveScore,
    RuleStatus,
    RunNotFoundError,
    RunState,
    Subject,
    SubjectNotUsableError,
    TestSetKind,
    TestSetNotFoundError,
)
from nx_engine.contracts.llm import CancelToken, Message
from nx_engine.fakes import evaluation as fake
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.tests.helpers import LINE, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    SafetyModels,
    World,
    few_safety_cases,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Given:
    """An `Evaluation` with a test set of two versions, and one version of a model."""

    evaluation: Evaluation
    test_set_id: str
    version_id: str
    documents: tuple[str, ...]
    """Of these, both an open and a blind case rest."""
    finish: Callable[[str], object] = lambda run_id: None

    def run(self, **more: Any) -> EvaluationRun:
        run = self.evaluation.run(self.test_set_id, Subject.version(self.version_id), **more)
        self.finish(run.id)
        return self.evaluation.get_run(run.id)


GRADERS = [{"id": "same", "kind": "exact", "name": "Same text", "settings": {}}]

type Make = Callable[[GateStatus | str], Given]
"""Takes the state of the gate: a status, `"critical case"` or `"too few cases"`."""

_FAKE_VERSIONS = {
    GateStatus.PASSED: fake.PASSED_VERSION_ID,
    "critical case": fake.FAILED_CRITICAL_VERSION_ID,
    "too few cases": fake.TOO_FEW_CASES_VERSION_ID,
    GateStatus.NOT_MEASURED: fake.NOT_MEASURED_VERSION_ID,
    GateStatus.OUT_OF_DATE: fake.OUT_OF_DATE_VERSION_ID,
}


def make_fake(state: GateStatus | str) -> Given:
    return Given(
        evaluation=fake.FakeEvaluation(),
        test_set_id=fake.CLAIMS_TEST_SET_ID,
        version_id=_FAKE_VERSIONS[state],
        documents=(fake.DOCUMENT_ID,),
    )


def make_real(state: GateStatus | str) -> Given:
    world = World()
    world.llm.reply_to = SafetyModels().reply
    enough = state != "too few cases"
    cases = [open_case(n, critical=n < 5) for n in range(80 if enough else 8)]
    first = world.test_set(cases)
    blind = [blind_case(n) for n in range(100, 120 if enough else 104)]
    second = world.service.test_sets.change(first.id, base_version=1, reason="Sample", add=blind)
    if state == "critical case":
        world.llm.wrong = {CANDIDATE: {3}}
    if state != GateStatus.NOT_MEASURED:
        world.run(second, include_blind=True)
        world.run(
            world.test_set(
                few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS
            )
        )
    if state == GateStatus.OUT_OF_DATE:
        assert world.service.gate(CANDIDATE).passed
        world.service.test_sets.change(
            first.id, base_version=2, reason="Sample", add=[open_case(200)]
        )
    return Given(
        evaluation=world.service,
        test_set_id=first.id,
        version_id=CANDIDATE,
        documents=("doc-0", "doc-hidden"),
        finish=world.service.runs.work,
    )


@pytest.fixture(params=[make_fake, make_real], ids=["fake", "real"])
def make(request: pytest.FixtureRequest) -> Make:
    factory: Make = request.param
    return factory


def test_satisfies_the_interface(make: Make) -> None:
    assert isinstance(make(GateStatus.NOT_MEASURED).evaluation, Evaluation)


def test_a_run_keeps_the_three_results_apart(make: Make) -> None:
    run = make(GateStatus.NOT_MEASURED).run()
    assert run.state is RunState.SUCCEEDED
    assert run.score is not None and run.score.rate is not None
    assert run.against_frontier is not None and run.against_frontier.reference_score is not None
    live = run.against_live
    assert live is not None
    assert live.available == (live.unavailable_reason is None)


def test_a_run_names_the_version_of_the_test_set(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    latest = given.evaluation.get_test_set(given.test_set_id).version
    assert latest > 1
    assert given.run().test_set_version == latest
    assert given.run(test_set_version=1).test_set_version == 1


def test_the_same_key_gives_the_same_run(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    first = given.run(idempotency_key="a")
    second = given.run(idempotency_key="a")
    third = given.run(idempotency_key="b")
    assert first.id == second.id != third.id


def test_only_a_run_with_the_blind_part_uses_up_a_look(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    before = given.evaluation.get_test_set(given.test_set_id)
    given.run()
    assert given.evaluation.get_test_set(before.id).blind_runs_used == before.blind_runs_used
    run = given.run(include_blind=True)
    assert run.included_blind
    after = given.evaluation.get_test_set(before.id)
    assert after.blind_runs_used == before.blind_runs_used + 1


def test_the_blind_limit_is_enforced(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    test_set = given.evaluation.get_test_set(given.test_set_id)
    for _ in range(test_set.blind_run_limit - test_set.blind_runs_used):
        given.run(include_blind=True)
    with pytest.raises(BlindLimitReachedError) as refused:
        given.run(include_blind=True)
    assert "new blind cases" in refused.value.next_step


@pytest.mark.parametrize(
    ("state", "status"),
    [
        (GateStatus.PASSED, GateStatus.PASSED),
        ("critical case", GateStatus.NOT_PASSED),
        ("too few cases", GateStatus.NOT_PASSED),
        (GateStatus.NOT_MEASURED, GateStatus.NOT_MEASURED),
        (GateStatus.OUT_OF_DATE, GateStatus.OUT_OF_DATE),
        ("unknown", GateStatus.NOT_MEASURED),
    ],
)
def test_only_a_passed_gate_lets_a_version_through(
    make: Make, state: GateStatus | str, status: GateStatus
) -> None:
    given = make(GateStatus.PASSED if state == "unknown" else state)
    evaluation = given.evaluation
    version_id = "a version nobody knows" if state == "unknown" else given.version_id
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


def test_two_runs_are_compared_case_by_case(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    first, second = given.run(idempotency_key="a"), given.run(idempotency_key="b")
    found = given.evaluation.compare_runs(first.id, second.id)
    assert found.overall.difference is not Difference.NOT_COMPARABLE
    assert (found.overall.fixed, found.overall.broken) == (0, 0)
    assert first.score is not None
    assert found.overall.cases == first.score.cases
    assert set(found.slices) == {part.name for part in first.slices}


def test_the_results_of_a_run_fit_the_exported_cases(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    run = given.run(include_blind=True)
    head, *lines = given.evaluation.export_test_set(run.test_set_id, run.test_set_version)
    assert json.loads(head)["blind_cases_left_out"] > 0
    cases = {case["key"]: case["slice"] for case in map(json.loads, lines)}
    results = given.evaluation.case_results(run.id)
    assert {one.key: one.slice for one in results} == cases
    assert len(results) == len(cases)
    assert {one.passed for one in results} <= {True, False, None}


@pytest.mark.parametrize("other", [{"test_set_version": 1}, {"include_blind": True}])
def test_runs_on_other_cases_are_not_compared(make: Make, other: dict[str, Any]) -> None:
    given = make(GateStatus.NOT_MEASURED)
    found = given.evaluation.compare_runs(given.run().id, given.run(**other).id)
    assert found.overall.difference is Difference.NOT_COMPARABLE
    assert found.overall.detail and found.overall.change is None
    assert not found.slices


def test_an_exported_test_set_can_be_brought_in(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    line_id = given.evaluation.get_test_set(given.test_set_id).line_id
    before = len(given.evaluation.list_test_sets(line_id))
    lines = [
        json.dumps({"format": "nx.test_set/v1", "name": "Sample: moved", "graders": GRADERS}),
        json.dumps({"question": "Sample question?", "reference": "Yes", "slice": "Motor"}),
        json.dumps({"question": "Another one?", "reference": "No", "critical": True}),
    ]
    made = given.evaluation.import_test_set(line_id, lines, note="Sample: from the old app")
    assert (made.name, made.version, made.open_cases) == ("Sample: moved", 1, 2)
    assert (made.critical_cases, made.blind_cases) == (1, 0)
    assert made in given.evaluation.list_test_sets(line_id)
    for wrong in ([], lines[1:], lines[:1], [*lines, "{ broken"]):
        with pytest.raises(EvaluationError) as refused:
            given.evaluation.import_test_set(line_id, wrong, note="Sample")
        assert refused.value.detail and refused.value.next_step
    assert len(given.evaluation.list_test_sets(line_id)) == before + 1


def test_the_blind_cases_come_along_only_after_they_were_opened(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation, test_set_id = given.evaluation, given.test_set_id
    version = evaluation.get_test_set(test_set_id).version
    head, *before = evaluation.export_test_set(test_set_id)
    assert json.loads(head)["version"] == version and json.loads(head)["blind_cases_left_out"] > 0
    with pytest.raises(EvaluationError):
        evaluation.open_blind(test_set_id, version, reason="  ")
    opened = evaluation.open_blind(test_set_id, version, reason="Sample: we leave the app")
    assert (opened.version, opened.blind_state) == (version, BlindState.OPENED)
    head, *after = evaluation.export_test_set(test_set_id, version)
    assert json.loads(head)["blind_cases_left_out"] == 0
    assert len(after) > len(before)
    again = evaluation.import_test_set(opened.line_id, [head, *after], note="Sample")
    assert again.open_cases == len(after)


def test_the_cases_of_a_document_are_found_and_changed(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation = given.evaluation
    test_set = evaluation.get_test_set(given.test_set_id)
    found = evaluation.cases_from(test_set.line_id, given.documents)
    case = next(it for it in found if not it.is_blind)
    assert case.question and case.test_set_id == test_set.id
    assert case.passages[0].document_id in given.documents and case.passages[0].text
    assert evaluation.cases_from(test_set.line_id, ["another document"]) == []
    passage = CasePassage(document_id=given.documents[0], text="Sample: the limit is 2,000 EUR.")
    made = evaluation.change_cases(
        test_set.id,
        [
            CaseChange(
                key=case.key,
                question=case.question,
                reference="2,000 EUR",
                passages=(passage,),
                written_by_model="Sample model",
            ),
            CaseChange(question="Sample: a new question?", reference="Yes", passages=(passage,)),
        ],
        reason="Sample: the limit is higher now",
    )
    assert (made.version, made.open_cases) == (test_set.version + 1, test_set.open_cases + 1)
    assert evaluation.get_test_set(test_set.id).version == made.version
    now = {it.key: it for it in evaluation.cases_from(test_set.line_id, given.documents)}
    changed = now[case.key]
    assert (changed.reference, changed.slice) == ("2,000 EUR", case.slice)
    assert changed.passages[0].text == passage.text
    assert changed.test_set_version == made.version
    gone = evaluation.change_cases(
        test_set.id, [CaseChange(key=case.key, remove=True)], reason="Sample: the rule is gone"
    )
    assert gone.open_cases == made.open_cases - 1


def test_a_blind_case_has_no_text_until_somebody_opens_it(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation = given.evaluation
    test_set = evaluation.get_test_set(given.test_set_id)
    hidden = [it for it in evaluation.cases_from(test_set.line_id, given.documents) if it.is_blind]
    case = hidden[0]
    assert (case.question, case.reference) == (None, None)
    assert {it.text for it in case.passages} == {None}
    change = CaseChange(key=case.key, question="Sample: another question?")
    with pytest.raises(EvaluationError):
        evaluation.change_cases(test_set.id, [change], reason="Sample")
    with pytest.raises(EvaluationError):
        evaluation.blind_case(case.id, reason=" ")
    shown = evaluation.blind_case(case.id, reason="Sample: its document changed")
    assert shown.key == case.key and shown.question and not shown.is_blind
    now = evaluation.get_test_set(test_set.id)
    assert (now.blind_cases, now.open_cases) == (test_set.blind_cases - 1, test_set.open_cases + 1)
    assert now.blind_state is BlindState.BLIND
    assert evaluation.change_cases(test_set.id, [change], reason="Sample").version > now.version


def test_a_change_of_cases_needs_a_reason_and_known_cases(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    good = CaseChange(question="Sample question about something else?")
    for changes, reason in (
        ([], "Sample"),
        ([good], " "),
        ([CaseChange(question=" ")], "Sample"),
        ([CaseChange(key=given.test_set_id, question="Sample?")], "Sample"),
        ([CaseChange(remove=True)], "Sample"),
    ):
        with pytest.raises(EvaluationError) as refused:
            given.evaluation.change_cases(given.test_set_id, changes, reason=reason)
        assert refused.value.detail and refused.value.next_step


def test_the_cases_of_a_withdrawn_document_go_from_all_versions(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation = given.evaluation
    test_set = evaluation.get_test_set(given.test_set_id)
    found = evaluation.cases_from(test_set.line_id, given.documents, earlier=True)
    assert all(case.in_use for case in found)
    removed = next(it for it in found if not it.is_blind)
    evaluation.change_cases(
        test_set.id, [CaseChange(key=removed.key, remove=True)], reason="Sample"
    )
    found = evaluation.cases_from(test_set.line_id, given.documents, earlier=True)
    assert [case.key for case in found if not case.in_use] == [removed.key]
    hidden = sum(case.is_blind for case in found)
    assert hidden

    made = evaluation.delete_cases(
        test_set.id, [case.key for case in found], reason="Sample: the document is withdrawn"
    )
    assert made == evaluation.get_test_set(test_set.id)
    assert made.version == test_set.version + 2
    assert made.blind_cases == test_set.blind_cases - hidden
    assert made.open_cases == test_set.open_cases - (len(found) - hidden)
    assert evaluation.cases_from(test_set.line_id, given.documents, earlier=True) == []


def test_a_deletion_needs_a_reason_and_known_cases(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation = given.evaluation
    test_set = evaluation.get_test_set(given.test_set_id)
    key = evaluation.cases_from(test_set.line_id, given.documents)[0].key
    for keys, reason in (([key], " "), ([], "Sample"), ([key, "nope"], "Sample")):
        with pytest.raises(EvaluationError) as refused:
            evaluation.delete_cases(test_set.id, keys, reason=reason)
        assert refused.value.detail and refused.value.next_step
    assert evaluation.get_test_set(test_set.id) == test_set
    assert evaluation.forget_leak_texts([given.version_id], reason="Sample") == 0
    with pytest.raises(EvaluationError):
        evaluation.forget_leak_texts([given.version_id], reason=" ")


def test_a_text_is_searched_in_the_cases(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation = given.evaluation
    line_id = evaluation.get_test_set(given.test_set_id).line_id
    case = next(it for it in evaluation.cases_from(line_id, given.documents) if not it.is_blind)
    found = evaluation.cases_with(line_id, [str(case.question).upper()], reason="Sample")
    assert case.key in [it.key for it in found]
    for hidden in (it for it in found if it.is_blind):
        assert (hidden.question, hidden.reference, hidden.passages) == (None, None, ())
    assert evaluation.cases_with(line_id, ["Nobody has this name"], reason="Sample") == []
    for texts, reason in (([], "Sample"), (["Sample"], " ")):
        with pytest.raises(EvaluationError):
            evaluation.cases_with(line_id, texts, reason=reason)


def test_a_failed_rule_names_its_value_and_limit(make: Make) -> None:
    given = make("critical case")
    failed = [r for r in given.evaluation.gate(given.version_id).rules if not r.is_ok]
    assert failed
    for rule in failed:
        assert rule.title and rule.detail and rule.unit
        assert rule.value is not None and rule.limit is not None and rule.distance is not None


def test_too_few_cases_never_pass(make: Make) -> None:
    given = make("too few cases")
    gate = given.evaluation.gate(given.version_id)
    assert RuleStatus.NOT_ENOUGH_CASES in [rule.status for rule in gate.rules]
    assert not gate.passed


def test_errors_say_what_to_do(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    evaluation, subject = given.evaluation, Subject.version(given.version_id)
    calls: list[tuple[type[EvaluationError], Callable[[], object]]] = [
        (TestSetNotFoundError, lambda: evaluation.run("nope", subject)),
        (TestSetNotFoundError, lambda: evaluation.get_test_set("nope")),
        (TestSetNotFoundError, lambda: evaluation.get_test_set(given.test_set_id, version=9)),
        (RunNotFoundError, lambda: evaluation.get_run("nope")),
        (RunNotFoundError, lambda: evaluation.assess("nope")),
        (RunNotFoundError, lambda: evaluation.compare_runs("nope", "nope")),
        (RunNotFoundError, lambda: evaluation.case_results("nope")),
        (
            SubjectNotUsableError,
            lambda: evaluation.run(
                given.test_set_id, Subject.with_retrieval("sample-stock", "nobody")
            ),
        ),
    ]
    for kind, call in calls:
        with pytest.raises(kind) as raised:
            call()
        assert raised.value.code.startswith("evaluation.")
        assert raised.value.detail and raised.value.next_step


def test_a_test_set_shows_counts_and_no_text(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    test_set = given.evaluation.get_test_set(given.test_set_id)
    assert test_set.open_cases + test_set.blind_cases == sum(s.cases for s in test_set.slices)


# --- The fake's own tools -------------------------------------------------


FAKE_CANDIDATE = Subject.version(fake.PASSED_VERSION_ID)


def test_every_rule_of_the_fake_names_its_value_and_limit() -> None:
    for rule in fake.FakeEvaluation().gate(fake.FAILED_CRITICAL_VERSION_ID).rules:
        assert rule.title and rule.detail and rule.unit
        assert rule.value is not None and rule.limit is not None and rule.distance is not None


def test_the_fake_warns_about_a_small_slice() -> None:
    test_set = fake.FakeEvaluation().get_test_set(fake.CLAIMS_TEST_SET_ID)
    assert [s.name for s in test_set.slices if s.warning] == ["Sample: Travel"]


def test_the_fake_runs_a_stock_model_with_too_few_cases() -> None:
    evaluation = fake.FakeEvaluation()
    run = evaluation.run(fake.SMALL_TEST_SET_ID, Subject.stock_model("sample-small-model"))
    assert not evaluation.assess(run.id).passed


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
    run = evaluation.run(fake.CLAIMS_TEST_SET_ID, FAKE_CANDIDATE)
    assert run.state is RunState.QUEUED and run.score is None
    assert not evaluation.assess(run.id).passed
    assert evaluation.finish(run.id).state is RunState.SUCCEEDED
    broken = evaluation.run(fake.CLAIMS_TEST_SET_ID, FAKE_CANDIDATE)
    failed = evaluation.finish(broken.id, failure_reason="Sample: the model server stopped.")
    assert failed.state is RunState.FAILED and failed.failure_reason
    stopped = evaluation.run(fake.CLAIMS_TEST_SET_ID, FAKE_CANDIDATE)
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


@pytest.mark.parametrize("problem", [None, "Sample: nobody compared the judge with people."])
def test_a_live_answer_is_scored_or_the_reason_is_known_before(
    make: Make, problem: str | None
) -> None:
    given = make(GateStatus.PASSED)
    if isinstance(given.evaluation, fake.FakeEvaluation):
        given.evaluation.live_problem = problem

    def score() -> LiveScore:
        question = Message(role="user", content="Sample question?")
        return given.evaluation.score_live_answer(LINE, [question], "Sample", job_id="sample")

    scorer = given.evaluation.live_scorer(LINE)
    if scorer.problem is None:
        found = score()
        assert found == score()
        assert found.reference_key and found.reference_name
        assert found.judge_key and found.judge_name
        question = Message(role="user", content="Sample question?")
        both = given.evaluation.score_live_answers(
            LINE, [question], ["Sample", "Another"], job_id="sample"
        )
        assert both[0] == found and len(both) == 2
    else:
        assert scorer.next_step
        with pytest.raises(EvaluationError) as stopped:
            score()
        assert stopped.value.detail == scorer.problem


def test_single_answers_get_a_grade_each_in_the_same_order(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    assert not given.evaluation.judge_models(given.test_set_id)
    answers = [
        AnswerToGrade(question="Sample question?", answer=said, reference="Sample: Halle")
        for said in ("Sample: Halle", "Sample: Ulm", " Sample: Halle ")
    ]
    grades = given.evaluation.grade_answers(given.test_set_id, answers)
    assert [one.passed for one in grades] == [True, False, True]
    assert all(one.reason for one in grades)
    assert not given.evaluation.grade_answers(given.test_set_id, [])


def test_single_answers_after_a_cancel_have_no_result(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    stop = CancelToken()
    stop.cancel()
    answer = AnswerToGrade(question="Sample?", answer="Sample", reference="Sample")
    grades = given.evaluation.grade_answers(given.test_set_id, [answer] * 3, cancel=stop)
    assert [one.passed for one in grades] == [None] * 3


def test_single_answers_need_a_test_set_that_exists(make: Make) -> None:
    given = make(GateStatus.NOT_MEASURED)
    with pytest.raises(TestSetNotFoundError):
        given.evaluation.judge_models("sample-nothing")
    with pytest.raises(TestSetNotFoundError):
        given.evaluation.grade_answers("sample-nothing", [])
