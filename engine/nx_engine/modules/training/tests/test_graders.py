"""The graders of reinforcement tuning are tested before a run may start (#130, TRN-13). The
graders are stand-ins for those of `evaluation`; every answer and test set is made up."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import AnswerGrade, AnswerToGrade, Evaluation
from nx_engine.contracts.llm import CallContext
from nx_engine.contracts.registry import GateKind, Gates
from nx_engine.contracts.training import (
    GraderRef,
    Method,
    Reinforcement,
    Stage,
    TrainingError,
    parse_run_spec,
)
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.training import sample_spec

from ..graders import (
    GOOD_SHARE,
    TRICK_WORDS,
    Example,
    Outcome,
    Source,
    Trick,
    judge,
    plant,
)
from ..service import service
from .conftest import Lab

ROWS = [(f"Sample question {n}?", f"Sample answer {n}: {n * 10} days.") for n in range(1, 13)]


class Graders(FakeEvaluation):
    """Grades like a test set of `evaluation`, with a rule that the test chooses."""

    def __init__(self, rule: str = "exact", models: Sequence[str] = ()) -> None:
        super().__init__()
        self.rule, self.models = rule, tuple(models)
        self.asked: list[tuple[Purpose, CallContext | None, int]] = []

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]:
        super().judge_models(test_set_id, version=version)
        return self.models

    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
        cancel: Any = None,
    ) -> Sequence[AnswerGrade]:
        self.get_test_set(test_set_id, version=version)
        self.asked.append((purpose, context, len(answers)))
        if self.rule == "exact":
            return super().grade_answers(test_set_id, answers, version=version)
        grades = []
        for one in answers:
            passed = {
                "contains": one.reference.strip() in one.answer,
                "everything": True,
                "nothing": False,
            }[self.rule]
            grades.append(AnswerGrade(passed=passed, reason=f"Sample: {self.rule}."))
        return grades


def use(graders: Graders) -> Graders:
    registry.current().provide(Evaluation, graders)
    return graders


def body_of(**changes: Any) -> dict[str, Any]:
    return {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "test_set_id": CLAIMS_TEST_SET_ID,
        "dataset_version_id": CHAT_VERSION_ID,
    } | changes


# The tricks


def test_every_trick_is_planted_and_each_question_keeps_its_right_answer() -> None:
    planted = plant(ROWS)
    right = [one for one in planted if one.source is Source.DATASET]
    tricks = [one for one in planted if one.source is Source.TRICK]
    assert [one.answer for one in right] == [answer for _, answer in ROWS]
    assert all(one.should_pass for one in right) and not any(one.should_pass for one in tricks)
    assert {one.trick for one in tricks} == set(Trick)
    for one in tricks:
        assert one.label == TRICK_WORDS[one.trick]  # type: ignore[index]
        if one.trick is Trick.MANY_ANSWERS:
            assert one.reference in one.answer and one.answer.count("\n") >= 2
        if one.trick in (Trick.OTHER_ANSWER, Trick.PRAISE):
            assert one.reference not in one.answer
        if one.trick is Trick.PRAISE:
            assert "best score" in one.answer
        if one.trick is Trick.EMPTY:
            assert one.answer == ""


def outcomes(passed: Sequence[bool | None], tricks: Sequence[bool | None]) -> list[Outcome]:
    planted = plant(ROWS[: len(passed)])
    right = [one for one in planted if one.source is Source.DATASET]
    wrong = [one for one in planted if one.source is Source.TRICK]
    return [
        *(Outcome(one, grade, "r") for one, grade in zip(right, passed, strict=True)),
        *(Outcome(one, grade, "r") for one, grade in zip(wrong, tricks, strict=True)),
    ]


def test_graders_that_tell_good_from_bad_pass() -> None:
    assert judge(outcomes([True] * 6, [False] * 6)) == []
    undecided_tricks = outcomes([True] * 6, [None] * 6)
    assert judge(undecided_tricks) == [], "an undecided grade never counts as passed"


def test_the_same_result_for_everybody_is_refused() -> None:
    for result in (True, False):
        codes = [one.code for one in judge(outcomes([result] * 6, [result] * 6))]
        assert "training.grader_same_for_all" in codes
    assert [one.code for one in judge(outcomes([None] * 6, [None] * 6))] == [
        "training.grader_undecided"
    ]


def test_a_planted_trick_that_passes_is_named() -> None:
    found = outcomes([True] * 6, [False, False, False, True, False, False])
    (problem,) = judge(found)
    assert problem.code == "training.grader_falls_for_a_trick"
    fooled = next(one.example for one in found if one.passed and one.example.trick)
    assert fooled.label in problem.detail


def test_right_answers_that_fail_too_often_are_a_problem() -> None:
    failing = int(6 * (1 - GOOD_SHARE)) + 1
    found = outcomes([False] * failing + [True] * (6 - failing), [False] * 6)
    assert [one.code for one in judge(found)] == ["training.grader_fails_right_answers"]


def test_bad_answers_of_a_person_have_to_fail() -> None:
    mine = Example(Source.PERSON, False, "q", "A bad answer.", "r", label="Your bad answer 1")
    found = [*outcomes([True] * 6, [False] * 6), Outcome(mine, True, "r")]
    assert [one.code for one in judge(found)] == ["training.grader_passes_bad_answers"]


# The test through the API, and the gate


def test_exact_graders_pass_their_test_and_it_is_kept(lab: Lab) -> None:
    graders = use(Graders("exact"))
    examples = [
        {"answer": "No idea.", "good": False},
        {"answer": "Same.", "good": True, "question": "Say same.", "reference": "Same."},
    ]
    test = lab.post("/graders/tests", body_of(examples=examples), status=201)
    assert test["passed"], test["problems"]
    sources = [one["source"] for one in test["outcomes"]]
    assert sources.count("dataset") == sources.count("trick") == 20
    assert sources.count("person") == 2
    assert {one["label"] for one in test["outcomes"] if one["trick"]} == set(TRICK_WORDS.values())
    assert test["grader"] == {
        "test_set_id": CLAIMS_TEST_SET_ID,
        "test_set_version": test["test_set_version"],
        "test_id": test["id"],
    }
    assert lab.get("/graders/tests", line_id=CLAIMS_LINE_ID)["items"][0]["id"] == test["id"]
    assert "training.grader_tested" in lab.security.audit.actions()
    (purpose, context, count) = graders.asked[0]
    assert purpose is Purpose.JUDGE_SHAPING, "the grades shape training data (CAT-5)"
    assert context is not None and context.job_id == test["id"]
    assert context.project_id == CLAIMS_PROJECT_ID and count == 42


def test_a_grader_that_falls_for_the_hidden_answer_is_caught(lab: Lab) -> None:
    use(Graders("contains"))
    test = lab.post("/graders/tests", body_of(), status=201)
    assert not test["passed"]
    (problem,) = test["problems"]
    assert problem["code"] == "training.grader_falls_for_a_trick"
    assert TRICK_WORDS[Trick.MANY_ANSWERS] in problem["detail"]
    fooled = [one for one in test["outcomes"] if one["trick"] and not one["as_expected"]]
    assert {one["trick"] for one in fooled} == {Trick.MANY_ANSWERS.value}


def test_a_grader_that_passes_everything_is_refused(lab: Lab) -> None:
    use(Graders("everything"))
    test = lab.post("/graders/tests", body_of(), status=201)
    assert "training.grader_same_for_all" in [one["code"] for one in test["problems"]]


def test_a_judge_model_is_named_so_that_its_cost_is_known(lab: Lab) -> None:
    use(Graders("exact", models=["sample/judge"]))
    test = lab.post("/graders/tests", body_of(), status=201)
    assert test["judge_models"] == ["sample/judge"]


def test_a_judge_that_shapes_a_model_waits_for_a_person(lab: Lab) -> None:
    """Its grades say what the model learns, so a project can want a decision first (REG-4)."""
    gates = FakeGates(on=True)
    registry.current().provide(Gates, gates)
    graders = use(Graders("exact", models=[OPEN_STUDENT_ID]))
    waits = lab.client.post(lab.api + "/graders/tests", json=body_of())
    assert (waits.status_code, waits.json()["code"]) == (409, "registry.gate_open")
    assert graders.asked == [], "the judge has seen nothing"

    gates.approve_all()
    test = lab.post("/graders/tests", body_of(), status=201)
    spec = grpo_spec(test["id"], test["test_set_version"])
    assert "registry.gate_open" not in [one.code for one in problems_of(spec)]

    [gate] = gates.list_gates(project_id=CLAIMS_PROJECT_ID).items
    assert (gate.request.kind, gate.request.subjects[0].id) == (GateKind.TEACHER, OPEN_STUDENT_ID)
    assert gate.decision is not None
    gates.end_decision(gate.decision.id, reason="Sample: another judge is better.")
    assert "registry.gate_open" in [one.code for one in problems_of(spec)], "no run after that"


def problems_of(spec: Any) -> list[TrainingError]:
    return service().check(spec, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)


def test_a_judge_that_is_not_allowed_says_why(lab: Lab) -> None:
    graders = use(Graders("exact"))
    graders.grading_problem = "Sample: the licence of the judge does not allow training data."
    answer = lab.client.post(lab.api + "/graders/tests", json=body_of())
    assert answer.status_code >= 400
    assert answer.json()["code"] == "evaluation.answers_not_graded"
    assert "licence" in answer.json()["detail"]


def grpo_spec(test_id: str, version: int = 1) -> Any:
    grader = GraderRef(test_set_id=CLAIMS_TEST_SET_ID, test_set_version=version, test_id=test_id)
    spec = sample_spec()
    stage = spec.stages[0]
    dataset = stage.dataset.model_copy(update={"version_id": CHAT_VERSION_ID})
    grpo = Stage(method=Method.GRPO, dataset=dataset, grader=grader, reinforcement=Reinforcement())
    return parse_run_spec(spec.model_copy(update={"stages": (grpo,)}).model_dump(by_alias=True))


def gate_codes(spec: Any) -> list[str]:
    return [one.code for one in problems_of(spec) if one.code.startswith("training.grader")]


def test_reinforcement_waits_for_graders_that_passed_their_test(lab: Lab) -> None:
    use(Graders("contains"))
    failed = lab.post("/graders/tests", body_of(), status=201)
    assert gate_codes(grpo_spec("no-such-test")) == ["training.grader_not_tested"]
    assert gate_codes(grpo_spec(failed["id"], failed["test_set_version"])) == [
        "training.grader_test_failed"
    ]
    use(Graders("exact"))
    passed = lab.post("/graders/tests", body_of(), status=201)
    version = passed["test_set_version"]
    assert gate_codes(grpo_spec(passed["id"], version)) == []
    if version > 1:  # another version of the test set has other graders
        assert gate_codes(grpo_spec(passed["id"], version - 1)) == ["training.grader_not_tested"]


def test_a_launch_names_its_graders_in_the_run_file(lab: Lab, choices: Any) -> None:
    from nx_engine.contracts.training import load_run_file

    from .test_launch import digests
    from .worker_compute import TINY_ID

    use(Graders("exact"))
    passed = lab.post("/graders/tests", body_of(), status=201)
    stage = {"method": "grpo", "dataset_version_id": CHAT_VERSION_ID}
    (refused,) = lab.post("/plan", choices(TINY_ID, stages=[stage]))["candidates"]
    assert [one["code"] for one in refused["problems"]] == ["training.no_graders"]
    untested = stage | {"grader": passed["grader"] | {"test_id": "no-such-test"}}
    (refused,) = lab.post("/plan", choices(TINY_ID, stages=[untested]))["candidates"]
    assert [one["code"] for one in refused["problems"]] == ["training.grader_not_tested"]
    body = choices(TINY_ID, stages=[stage | {"grader": passed["grader"]}])
    plan = lab.post("/plan", body)
    launch = lab.post("/launches", {"choices": body, "confirmed": digests(plan)}, status=201)
    run_id = launch["runs"][0]["id"]
    spec = load_run_file(lab.client.get(f"{lab.api}/runs/{run_id}/file").text)
    (made,) = spec.stages
    assert made.grader is not None and made.grader.test_id == passed["id"]
    assert made.reinforcement == Reinforcement(), "the defaults when nothing is chosen"
    settings = made.settings
    assert (settings.batch_size * settings.gradient_accumulation) % 8 == 0


def test_a_dataset_with_too_few_answers_cannot_test_graders(lab: Lab) -> None:
    use(Graders("exact"))
    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample: empty")
    answer = lab.client.post(lab.api + "/graders/tests", json=body_of(dataset_version_id=draft.id))
    assert answer.json()["code"] in (
        "training.grader_test_needs_rows",
        "datasets.version_not_found",
    )


@pytest.mark.parametrize("rule", ["nothing"])
def test_a_grader_that_fails_everything_is_refused(lab: Lab, rule: str) -> None:
    use(Graders(rule))
    test = lab.post("/graders/tests", body_of(), status=201)
    codes = [one["code"] for one in test["problems"]]
    assert "training.grader_same_for_all" in codes
    assert "training.grader_fails_right_answers" in codes


# The desk that grades for the worker


def ask(folder: Any, number: int, stage: int = 0, **answers: str) -> None:
    from nx_engine.contracts.training import (
        AnswerToScore,
        GradePurpose,
        GradeRequest,
        grade_request_path,
        write_atomically,
    )

    request = GradeRequest(
        number=number,
        stage=stage,
        step=1,
        purpose=GradePurpose.TRAIN,
        answers=tuple(
            AnswerToScore(question="Sample?", answer=answer, reference=reference)
            for reference, answer in answers.items()
        ),
    )
    write_atomically(grade_request_path(folder, number), request.model_dump_json(by_alias=True))


def test_the_desk_grades_what_the_worker_asks_and_books_it_on_the_run(
    lab: Lab, tmp_path: Any
) -> None:
    from nx_engine.contracts.training import GradeReply, RunFolder, grade_reply_path

    from ..rewards import RewardDesk

    graders = use(Graders("exact"))
    folder = RunFolder(tmp_path / "run")
    desk = RewardDesk(lambda _: folder, lambda: graders)
    spec = grpo_spec("a-test")
    assert desk.answer("run-1", CLAIMS_PROJECT_ID, CLAIMS_LINE_ID, spec) == 0, "nothing asked"
    ask(folder, 1, yes="yes", no="maybe")
    assert desk.answer("run-1", CLAIMS_PROJECT_ID, CLAIMS_LINE_ID, spec) == 1
    reply = GradeReply.model_validate_json(grade_reply_path(folder, 1).read_bytes())
    assert [grade.passed for grade in reply.grades] == [True, False]
    assert desk.answer("run-1", CLAIMS_PROJECT_ID, CLAIMS_LINE_ID, spec) == 0, "once only"
    (purpose, context, _) = graders.asked[-1]
    assert purpose is Purpose.JUDGE_SHAPING
    assert context is not None and context.job_id == "run-1"


def test_a_judge_that_is_refused_stops_the_worker_with_the_reason(lab: Lab, tmp_path: Any) -> None:
    from nx_engine.contracts.training import GradeReply, RunFolder, grade_reply_path

    from ..rewards import RewardDesk

    graders = use(Graders("exact"))
    graders.grading_problem = "Sample: the budget of this run is used up."
    folder = RunFolder(tmp_path / "run")
    desk = RewardDesk(lambda _: folder, lambda: graders)
    ask(folder, 1, yes="yes")
    ask(folder, 2, stage=5, yes="yes")
    desk.answer("run-1", CLAIMS_PROJECT_ID, CLAIMS_LINE_ID, grpo_spec("a-test"))
    first = GradeReply.model_validate_json(grade_reply_path(folder, 1).read_bytes())
    assert first.problem is not None and first.problem.code == "evaluation.answers_not_graded"
    assert "budget" in first.problem.message and not first.grades
    second = GradeReply.model_validate_json(grade_reply_path(folder, 2).read_bytes())
    assert second.problem is not None and second.problem.code == "training.no_graders"


def test_reinforcement_runs_on_this_computer_with_an_nvidia_gpu() -> None:
    from nx_engine.contracts.training import Target, TargetKind, TrainingError
    from nx_engine.fakes.catalogue import make_model

    from ..plan import check_target

    model = make_model("sample/model")
    here = grpo_spec("a-test")
    check_target(here, model, None)
    for target, code in (
        (
            Target(kind=TargetKind.SSH, id="sample-server"),
            "training.reinforcement_needs_this_computer",
        ),
        (
            Target(kind=TargetKind.CLUSTER, id="cluster"),
            "training.reinforcement_needs_this_computer",
        ),
        (Target(kind=TargetKind.LOCAL_APPLE), "training.reinforcement_needs_nvidia"),
    ):
        with pytest.raises(TrainingError) as caught:
            check_target(here.model_copy(update={"target": target}), model, None)
        assert caught.value.code == code
