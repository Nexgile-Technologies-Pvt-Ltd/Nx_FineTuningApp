"""Several teachers in one run, each for its own categories (DST-13, #119).
ALL MODELS, SCORES, PRICES AND TEXTS HERE ARE MADE UP."""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import RowOrigin
from nx_engine.contracts.distill import load_distil_file, on_policy_is_there
from nx_engine.contracts.evaluation import SubjectKind
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.registry import GateKind
from nx_engine.contracts.training import RunState as TrainingState
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, UNKNOWN_TERMS_ID, make_model
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.modules.distill.service import service

from .conftest import Bench, Make, codes
from .stand_ins import HOSTED_ID
from .test_comparison import column, register, report_of
from .test_same_file import FIXTURES, compare
from .test_vocabulary import give_words

MOTOR, TRAVEL, HOUSE = "Sample: Motor", "Sample: Travel", "Sample: Household"
OPEN, HOSTED = "Sample Open Teacher 30B", "Sample Locked Teacher"

needs_the_trainer = pytest.mark.skipif(
    not on_policy_is_there(),
    reason="`training` (#14) and `datasets` (#11) of this version do not know the method yet",
)


def answer(request: GenerateRequest) -> str:
    """A long answer that says who wrote it, and nothing that a filter would refuse."""
    return f"The model {request.model_id} explains it: {request.messages[-1].content}"


@pytest.fixture
def two(bench: Bench) -> Bench:
    """The hosted teacher is the better one for “Travel”, and the open one for everything else."""
    bench.catalogue.approve(HOSTED_ID)
    bench.evaluation.set_categories(
        OPEN_TEACHER_ID, {MOTOR: (140, 150), HOUSE: (120, 130), TRAVEL: (4, 20)}
    )
    bench.evaluation.set_categories(
        HOSTED_ID, {MOTOR: (30, 150), HOUSE: (30, 130), TRAVEL: (19, 20)}
    )
    bench.evaluation.set_categories(
        OPEN_STUDENT_ID, {MOTOR: (75, 150), HOUSE: (65, 130), TRAVEL: (4, 20)}
    )
    bench.llm.answer = answer
    return bench


def questions(bench: Bench, *, motor: int = 60, travel: int = 40, plain: int = 20) -> str:
    """With a category in the case and with the spaces of somebody else, and some without one."""
    lines = [f"sample:  motor,Sample question {n:03d} about a car?" for n in range(motor)]
    lines += [f"{TRAVEL},Sample question {n:03d} about a trip?" for n in range(travel)]
    lines += [f",Sample question {n:03d} about something else?" for n in range(plain)]
    return str(bench.add_file("category,prompt\n" + "\n".join(lines), "prompts.csv")["id"])


@pytest.fixture
def table(two: Bench, choices: Make) -> Make:
    def make(prompts: str | None = None, **changes: Any) -> dict[str, Any]:
        lines = [{"categories": [TRAVEL], "teacher_id": HOSTED_ID}]
        return choices(prompts or questions(two), **{"teachers": lines, **changes})

    return make


def by_teacher(bench: Bench) -> Counter[str]:
    return Counter(call.request.model_id for call in bench.llm.calls)


# --- the table and the written rule ---------------------------------------------------------


def test_the_table_is_in_the_run_file(two: Bench, table: Make) -> None:
    plan = two.plan(table())
    assert plan["can_start"], plan["problems"]
    spec = load_distil_file(plan["run_file"])
    (line,) = spec.distillation.teachers
    assert (line.categories, line.teacher.id) == ((TRAVEL,), HOSTED_ID)
    assert [one.id for one in spec.distillation.all_teachers] == [OPEN_TEACHER_ID, HOSTED_ID]
    assert spec.dump() == plan["run_file"]


def test_a_run_with_one_teacher_has_no_table(bench: Bench, choices: Make) -> None:
    """So the digest of every run file from before is what it was."""
    plan = bench.plan(choices())
    assert "teachers" not in plan["run_file"]
    assert plan["teachers"] == []
    run = bench.start(choices())
    view = bench.get(f"/runs/{run['id']}")
    assert [(one["id"], one["for_the_rest"]) for one in view["teachers"]] == [
        (OPEN_TEACHER_ID, True)
    ]
    assert bench.get(f"/runs/{run['id']}/test")["teachers"] == []
    assert bench.get(f"/runs/{run['id']}/report")["teachers"] == []


@pytest.mark.parametrize(
    ("category", "teacher"),
    [
        (TRAVEL, HOSTED_ID),
        ("  sample:   TRAVEL ", HOSTED_ID),
        (MOTOR, OPEN_TEACHER_ID),
        ("Travel", OPEN_TEACHER_ID),
        ("", OPEN_TEACHER_ID),
        (None, OPEN_TEACHER_ID),
    ],
)
def test_the_rule_for_a_prompt(two: Bench, table: Make, category: str | None, teacher: str) -> None:
    """The line that names its category decides. No line or no category: the teacher for the
    rest."""
    choice = load_distil_file(two.plan(table())["run_file"]).distillation
    assert choice.teacher_for(category).id == teacher


@pytest.mark.parametrize(
    ("lines", "said"),
    [
        (
            [
                {"categories": [TRAVEL], "teacher_id": HOSTED_ID},
                {"categories": [f" {TRAVEL.upper()} "], "teacher_id": OPEN_TEACHER_ID},
            ],
            "twice",
        ),
        ([{"categories": [TRAVEL, TRAVEL], "teacher_id": HOSTED_ID}], "twice"),
        ([{"categories": [], "teacher_id": HOSTED_ID}], "at least 1"),
    ],
)
def test_a_category_that_fits_two_lines_is_refused(
    two: Bench, table: Make, lines: list[dict[str, Any]], said: str
) -> None:
    refused = two.post("/plan", table(teachers=lines), status=422)
    assert said in str(refused)


def test_a_table_is_not_for_a_repair(two: Bench, table: Make) -> None:
    text = two.plan(table())["run_file"]
    spec = load_distil_file(text)
    repairs = {"run_id": "sample-run", "version_id": "sample-version"}
    raw = spec.distillation.model_dump() | {"repairs": repairs}
    with pytest.raises(ValueError, match="teachers must be empty"):
        type(spec.distillation).model_validate(raw)


def test_the_screen_gets_each_category_once(two: Bench) -> None:
    lines = [f"Motor,Question {n} about a car?" for n in range(5)]
    lines += [f"motor ,Another question {n} about a car?" for n in range(3)]
    lines += ["Travel,A question about a trip?", ",A question about nothing?"]
    added = two.add_file("category,prompt\n" + "\n".join(lines), "prompts.csv")
    assert added["categories"] == [
        {"name": "Motor", "prompts": 8},
        {"name": "Travel", "prompts": 1},
    ]


# --- the plan -------------------------------------------------------------------------------


def test_the_plan_has_the_part_and_the_cost_of_each(two: Bench, table: Make) -> None:
    plan = two.plan(table())
    first, second = plan["teachers"]
    assert (first["teacher"]["id"], first["prompts"], first["for_the_rest"]) == (
        OPEN_TEACHER_ID,
        80,
        True,
    )
    assert (second["teacher"]["id"], second["prompts"], second["for_the_rest"]) == (
        HOSTED_ID,
        40,
        False,
    )
    assert (first["test_cases"], second["test_cases"]) == (280, 20)
    assert second["categories"] == [TRAVEL]
    assert int(second["cost"]["high_micros"]) > 0
    assert plan["teacher"]["id"] == OPEN_TEACHER_ID
    assert plan["estimate"]["teacher"]["prompts"] == 120
    assert plan["warnings"] == [one for one in plan["warnings"] if "cannot be a teacher" not in one]


def test_the_sum_is_that_of_all_teachers(two: Bench, table: Make) -> None:
    several = two.plan(
        table(
            teacher_id=HOSTED_ID,
            teachers=[{"categories": [TRAVEL], "teacher_id": OPEN_TEACHER_ID}],
        )
    )
    alone = [int(one["cost"]["high_micros"] or 0) for one in several["teachers"]]
    assert alone[0] > 0
    assert int(several["estimate"]["teacher"]["cost"]["high_micros"]) == sum(alone)


def test_a_locked_teacher_blocks_only_its_own_categories(two: Bench, table: Make) -> None:
    two.catalogue._approved.clear()
    body = table()
    plan = two.plan(body)
    assert plan["can_start"], plan["problems"]
    (warning,) = [one for one in plan["warnings"] if "cannot be a teacher" in one]
    assert warning.startswith(f"{HOSTED} cannot be a teacher now, so 40 prompts about “{TRAVEL}”")
    assert plan["teachers"][1]["left_out"]["code"]
    assert plan["estimate"]["teacher"]["prompts"] == 80, "nobody pays for the other 40"

    run = two.start(body)
    assert run["teacher_name"] == OPEN
    assert run["teachers"][1]["left_out"]
    two.jobs.run_all()
    now = two.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    assert by_teacher(two) == {OPEN_TEACHER_ID: 80}
    view = two.get(f"/runs/{run['id']}/answers")
    assert {one["why"]: one["count"] for one in view["rejected"]} == {"teacher_locked": 40}
    listed = two.get(f"/runs/{run['id']}/answers/list", why="teacher_locked")["items"]
    assert listed[0]["detail"].startswith(HOSTED)
    assert listed[0]["teacher_id"] is None


def test_the_teacher_for_the_rest_can_be_the_locked_one(two: Bench, table: Make) -> None:
    two.catalogue._approved.clear()
    plan = two.plan(
        table(
            teacher_id=HOSTED_ID,
            teachers=[{"categories": [TRAVEL], "teacher_id": OPEN_TEACHER_ID}],
        )
    )
    assert plan["can_start"], plan["problems"]
    assert "80 prompts about everything else" in " ".join(plan["warnings"])


def test_nobody_is_left(two: Bench, table: Make) -> None:
    two.catalogue._approved.clear()
    two.catalogue.block(OPEN_TEACHER_ID)
    plan = two.plan(table())
    assert not plan["can_start"]
    assert len(plan["problems"]) >= 2, "one for each of them"


def test_a_teacher_that_nobody_has_connected_stops_the_start(two: Bench, table: Make) -> None:
    """That can be repaired, so the run does not start without its categories."""
    two.catalogue._folders.pop(OPEN_TEACHER_ID)
    plan = two.plan(table())
    assert not plan["can_start"]
    assert all("cannot be a teacher now" not in one for one in plan["warnings"])


def test_a_teacher_without_a_test_case_is_not_paid(two: Bench, table: Make) -> None:
    prompts = two.add_file(
        "category,prompt\n"
        + "\n".join(f"Sample: Boats,Sample question {n} about a boat?" for n in range(30))
        + "\n"
        + "\n".join(f"{MOTOR},Sample question {n} about a car?" for n in range(30)),
        "prompts.csv",
    )["id"]
    lines = [{"categories": ["Sample: Boats"], "teacher_id": HOSTED_ID}]
    plan = two.plan(table(prompts, teachers=lines))
    assert "distill.teacher_not_tested" in codes(plan)
    lines[0]["categories"] = ["Sample: Boats", TRAVEL]
    plan = two.plan(table(prompts, teachers=lines))
    assert plan["can_start"], plan["problems"]
    assert any("no case about “Sample: Boats”" in one for one in plan["warnings"])


def test_a_teacher_with_nothing_to_do(two: Bench, table: Make) -> None:
    body = table(questions(two, travel=0))
    plan = two.plan(body)
    assert plan["can_start"], plan["problems"]
    assert any(f"{HOSTED} has nothing to do" in one for one in plan["warnings"])
    run = two.start(body)
    two.jobs.run_all()
    assert by_teacher(two) == {OPEN_TEACHER_ID: 80}
    assert run["teacher_name"] == OPEN
    assert len(two.evaluation.runs) == 2, "a teacher without work is not tested"


# --- the test -------------------------------------------------------------------------------


def test_each_teacher_counts_in_its_own_categories(two: Bench, table: Make) -> None:
    run = two.start(table())
    kinds = Counter(one.subject.kind for one in two.evaluation.runs.values())
    assert kinds == {SubjectKind.STOCK_MODEL: 2, SubjectKind.HOSTED_MODEL: 1}
    test = two.get(f"/runs/{run['id']}/test")
    assert [one["name"] for one in test["teachers"]] == [OPEN, HOSTED]
    result = test["result"]
    # 140 and 120 of the open teacher, and 19 of the hosted one.
    assert (result["teacher"]["passed"], result["teacher"]["cases"]) == (279, 300)
    assert (result["student"]["passed"], result["student"]["cases"]) == (144, 300)
    assert {one["name"]: one["teacher_name"] for one in result["categories"]} == {
        MOTOR: OPEN,
        HOUSE: OPEN,
        TRAVEL: HOSTED,
    }
    assert result["headline"].startswith("Together, the teachers are clearly better")


def test_a_teacher_that_is_not_worth_it_is_named(two: Bench, table: Make) -> None:
    two.evaluation.set_categories(HOSTED_ID, {MOTOR: (30, 150), HOUSE: (30, 130), TRAVEL: (4, 20)})
    run = two.start(table())
    result = two.get(f"/runs/{run['id']}/test")["result"]
    assert any(HOSTED in note and "worth its price" in note for note in result["notes"]), result


def test_all_can_be_tested_again(two: Bench, table: Make) -> None:
    two.evaluation.set_categories(
        OPEN_STUDENT_ID, {MOTOR: (125, 150), HOUSE: (105, 130), TRAVEL: (18, 20)}
    )
    two.evaluation.set_categories(
        OPEN_TEACHER_ID, {MOTOR: (126, 150), HOUSE: (105, 130), TRAVEL: (4, 20)}
    )
    run = two.start(table())
    assert run["state"] == "paused", run["reason"]
    before = [one["test"]["run_id"] for one in two.get(f"/runs/{run['id']}/test")["teachers"]]
    two.evaluation.set_categories(
        OPEN_TEACHER_ID, {MOTOR: (149, 150), HOUSE: (129, 130), TRAVEL: (4, 20)}
    )
    after = two.post(f"/runs/{run['id']}/test-again")
    assert after["step"] == "answers"
    now = [one["test"]["run_id"] for one in two.get(f"/runs/{run['id']}/test")["teachers"]]
    assert set(before).isdisjoint(now)


# --- the answers ----------------------------------------------------------------------------


def test_each_row_names_the_teacher_that_answered(two: Bench, table: Make) -> None:
    run = two.start(table())
    two.jobs.run_all()
    now = two.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    assert by_teacher(two) == {OPEN_TEACHER_ID: 80, HOSTED_ID: 40}
    assert {call.purpose for call in two.llm.calls} == {Purpose.TEACHER}
    rows = list(two.datasets.iter_rows(now["dataset_version_id"]))
    assert {row.origin for row in rows} == {RowOrigin.TEACHER}
    for row in rows:
        assert row.teacher is not None
        question, said = row.messages[0].content or "", row.messages[-1].content or ""
        assert row.teacher.model_id == (HOSTED_ID if "a trip" in question else OPEN_TEACHER_ID)
        assert f"The model {row.teacher.model_id}" in said
    listed = two.get(f"/runs/{run['id']}/answers/list", kept="true", limit=200)["items"]
    assert Counter(one["teacher_id"] for one in listed) == {OPEN_TEACHER_ID: 80, HOSTED_ID: 40}


def test_they_answer_one_after_the_other(two: Bench, table: Make) -> None:
    """So a GPU with room for one of them is enough."""
    two.start(table())
    two.jobs.run_all()
    order = [call.request.model_id for call in two.llm.calls]
    assert order == [OPEN_TEACHER_ID] * 80 + [HOSTED_ID] * 40


def test_the_others_go_on_when_a_licence_is_withdrawn(two: Bench, table: Make) -> None:
    asked = 0

    def withdrawn(request: GenerateRequest) -> str:
        nonlocal asked
        asked += 1
        if asked == 10:  # The hosted one is the second, so make it the first to be asked.
            two.catalogue._approved.clear()
        return answer(request)

    two.llm.answer = withdrawn
    body = table(
        teacher_id=HOSTED_ID,
        teachers=[{"categories": [MOTOR], "teacher_id": OPEN_TEACHER_ID}],
    )
    two.evaluation.set_categories(
        HOSTED_ID, {MOTOR: (30, 150), HOUSE: (120, 130), TRAVEL: (19, 20)}
    )
    run = two.start(body)
    two.jobs.run_all()
    now = two.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("paused", "answers")
    assert now["reason"].startswith(f"Prompts wait for {HOSTED} for everything else.")
    assert "use the answers so far" in now["next_step"]
    done = by_teacher(two)
    assert done[OPEN_TEACHER_ID] == 60, "the other one has answered all of its prompts"
    assert done[HOSTED_ID] < 60

    two.catalogue.approve(HOSTED_ID)
    two.post(f"/runs/{run['id']}/go-on", {})
    two.jobs.run_all()
    assert two.get(f"/runs/{run['id']}")["step"] == "training"
    assert by_teacher(two) == {OPEN_TEACHER_ID: 60, HOSTED_ID: 60}, "nothing was asked twice"


def test_answers_that_contradict_each_other_are_listed(two: Bench, table: Make) -> None:
    lines = [f"{MOTOR},How many days does the check of claim kind {n} take?" for n in range(6)]
    lines += [f"{TRAVEL},How many days does a check of claim kind {n} take?" for n in range(6)]
    prompts = two.add_file("category,prompt\n" + "\n".join(lines), "prompts.csv")["id"]

    def days(request: GenerateRequest) -> str:
        question = request.messages[-1].content
        kind = int(question.split("kind ")[1].split()[0])
        extra = 5 if request.model_id == HOSTED_ID and kind in (1, 4) else 0
        return f"The check takes {10 + extra} working days, says the sample guide."

    two.llm.answer = days
    run = two.start(table(prompts))
    two.jobs.run_all()
    view = two.get(f"/runs/{run['id']}/answers")
    assert (view["kept"], view["rows"]["contradictions"]) == (12, 2)
    found = two.get(f"/runs/{run['id']}/answers/contradictions")
    assert found["count"] == 2
    for pair in found["items"]:
        assert (pair["first"]["teacher_id"], pair["second"]["teacher_id"]) == (
            OPEN_TEACHER_ID,
            HOSTED_ID,
        )
        assert "10 working days" in pair["first"]["answer"]
        assert "15 working days" in pair["second"]["answer"]
    row = two.row(run["id"])
    assert "working days" not in str(row.contradictions), "the texts are not kept twice"


def test_the_gate_names_every_teacher(two: Bench, table: Make) -> None:
    two.gates.set_gate(CLAIMS_PROJECT_ID, GateKind.TEACHER, is_on=True, reason="Sample.")
    run = two.start(table())
    two.jobs.run_all()
    assert not two.llm.calls
    (gate,) = two.gates.list_gates(project_id=CLAIMS_PROJECT_ID).items
    assert {OPEN, HOSTED} <= {one.name for one in gate.request.subjects}
    shown = {one.label: one.value for one in gate.request.evidence}
    assert shown[f"Part of {HOSTED}"] == f"40 about “{TRAVEL}”"
    two.gates.approve_all()
    assert two.get(f"/runs/{run['id']}")["state"] == "paused"


# --- the report -----------------------------------------------------------------------------


def test_the_result_and_the_cost_of_each_teacher_and_category(two: Bench, table: Make) -> None:
    run = two.start(table(compare_with_ordinary=False))
    two.jobs.run_all()
    now = two.get(f"/runs/{run['id']}")
    version = register(two, now["training_run_id"], 150)
    two.evaluation.set_categories(
        version.id, {MOTOR: (125, 150), HOUSE: (105, 130), TRAVEL: (12, 20)}
    )
    two.training._change(now["training_run_id"], state=TrainingState.SUCCEEDED)
    service().flow.advance(run["id"])
    view = report_of(two, run)
    assert view["report"]["is_final"], view
    assert column(view, "teacher")["score"]["passed"] == 279
    open_one, hosted = view["teachers"]
    assert (open_one["name"], hosted["name"]) == (OPEN, HOSTED)
    assert [one["category"] for one in hosted["categories"]] == [TRAVEL]
    (travel,) = hosted["categories"]
    assert (travel["prompts"], travel["answers"], travel["kept"]) == (40, 40, 40)
    assert (travel["teacher"]["passed"], travel["untuned"]["passed"]) == (19, 4)
    assert int(travel["output_tokens"]) > 0
    parts = {one["category"]: one for one in open_one["categories"]}
    assert set(parts) == {MOTOR, HOUSE, None}, "as in the test set"
    assert parts[MOTOR]["teacher"]["passed"] == 140
    assert (parts[HOUSE]["prompts"], parts[HOUSE]["teacher"]["passed"]) == (0, 120)
    assert (parts[None]["prompts"], parts[None]["teacher"]) == (20, None)
    names = {one["name"]: one["teacher_name"] for one in view["report"]["categories"]}
    assert names[TRAVEL] == HOSTED
    assert not any("the gap counts only" in note for note in view["report"]["notes"])


def test_the_report_says_that_the_gap_leaves_out_a_locked_category(two: Bench, table: Make) -> None:
    two.catalogue._approved.clear()
    run = two.start(table(compare_with_ordinary=False, test_general_skills=False))
    two.jobs.run_all()
    training = two.get(f"/runs/{run['id']}")["training_run_id"]
    version = register(two, training, 150)
    two.evaluation.set_categories(
        version.id, {MOTOR: (125, 150), HOUSE: (105, 130), TRAVEL: (12, 20)}
    )
    two.training._change(training, state=TrainingState.SUCCEEDED)
    service().flow.advance(run["id"])
    report = report_of(two, run)["report"]
    (note,) = [note for note in report["notes"] if "the gap counts only those" in note]
    assert note.startswith("The teachers answered for 280 of the 300 test cases")


def test_the_screens_show_what_the_engine_says(two: Bench, table: Make) -> None:
    """`fixtures/distill/several-teachers.json`: one whole run, with two answers that contradict
    each other and a third teacher that its licence locks."""
    lines = [f"{MOTOR},How many days does the check of claim kind {n} take?" for n in range(40)]
    lines += [f"{TRAVEL},How many days does a check of claim kind {n} take?" for n in range(30)]
    lines += [f"{HOUSE},Sample question {n} about a house?" for n in range(20)]
    prompts = two.add_file("category,prompt\n" + "\n".join(lines), "prompts.csv")

    def says(request: GenerateRequest) -> str:
        question = request.messages[-1].content
        if "a check of claim kind 7 " in question:
            return "The check takes 15 working days, says the sample guide."
        return f"The check takes 10 working days, says the sample guide about: {question}"

    two.llm.answer = says
    body = table(
        prompts["id"],
        teachers=[
            {"categories": [TRAVEL], "teacher_id": HOSTED_ID},
            {"categories": [HOUSE], "teacher_id": UNKNOWN_TERMS_ID},
        ],
        compare_with_ordinary=False,
        test_general_skills=False,
    )
    plan = two.plan(body)
    run = two.start(body)
    two.jobs.run_all()
    training = two.get(f"/runs/{run['id']}")["training_run_id"]
    version = register(two, training, 150)
    two.evaluation.set_categories(
        version.id, {MOTOR: (125, 150), HOUSE: (70, 130), TRAVEL: (12, 20)}
    )
    two.training._change(training, state=TrainingState.SUCCEEDED)
    service().flow.advance(run["id"])
    answers = two.get(f"/runs/{run['id']}/answers/list", why="teacher_locked", limit=1)["items"]
    found = {
        "prompts": prompts,
        "plan": plan,
        "run": two.get(f"/runs/{run['id']}"),
        "test": two.get(f"/runs/{run['id']}/test"),
        "answers": two.get(f"/runs/{run['id']}/answers"),
        "locked_answer": answers[0],
        "contradictions": two.get(f"/runs/{run['id']}/answers/contradictions"),
        "report": report_of(two, run),
    }
    assert found["run"]["state"] == "succeeded", found["run"]
    assert found["contradictions"]["count"] == 1
    compare(
        FIXTURES / "several-teachers.json",
        made_up(json.dumps(found, indent=2, ensure_ascii=False)) + "\n",
    )


def made_up(text: str) -> str:
    """IDs, times and digests are new ones at each run. The file has the same ones each time."""
    ids: dict[str, str] = {}

    def of(match: re.Match[str]) -> str:
        return ids.setdefault(match[0], f"01900000-0000-7000-8000-{0xD15700 + len(ids):012x}")

    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}", of, text)
    text = re.sub(r"20\d\d-\d\d-\d\dT[\d:.]+Z", "2026-12-25T09:00:00Z", text)
    return re.sub(r"sha256:[0-9a-f]{64}", f"sha256:{'5' * 64}", text)


# --- on-policy ------------------------------------------------------------------------------


@needs_the_trainer
def test_each_teacher_scores_in_its_own_stage(two: Bench, table: Make) -> None:
    third = make_model("sample-second-open", name="Sample Second Open 20B", parameters=20 * 10**9)
    two.catalogue.models[third.id] = third
    folder = two.catalogue._folders[OPEN_TEACHER_ID]
    two.catalogue.put_local_files(third.id, folder)
    for model in (OPEN_TEACHER_ID, OPEN_STUDENT_ID, third.id):
        give_words(two.catalogue, model)
    two.evaluation.set_categories(third.id, {MOTOR: (30, 150), HOUSE: (30, 130), TRAVEL: (19, 20)})
    lines = [{"categories": [TRAVEL], "teacher_id": third.id}]
    run = two.start(table(teachers=lines, method="on_policy"))
    two.jobs.run_all()
    now = two.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    assert not two.llm.calls
    spec = two.training.get_run(now["training_run_id"]).spec
    stages = spec.model_dump(mode="json")["stages"]
    assert [one["teacher"]["model"]["id"] for one in stages] == [OPEN_TEACHER_ID, third.id]
    versions = [one["dataset"]["version_id"] for one in stages]
    assert len(set(versions)) == 2
    asked = [
        {row.messages[0].content or "" for row in two.datasets.iter_rows(version)}
        for version in versions
    ]
    assert (len(asked[0]), len(asked[1])) == (80, 40)
    assert all("a trip" in text for text in asked[1])
