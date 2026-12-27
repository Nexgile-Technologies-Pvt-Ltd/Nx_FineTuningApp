"""The test of the teacher and the untuned student comes first, and can stop the run (DST-2).

`test_gap.py` has the rules. Here is what a run does with them."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from nx_engine.contracts.distill import Distill, DistilTestOutcome, load_distil_file
from nx_engine.contracts.evaluation import (
    RUN_FINISHED_TOPIC,
    RunState,
    SubjectKind,
    SubjectNotUsableError,
    TestSetKind,
)
from nx_engine.contracts.fit import Fit, Override, OverrideReason, Verdict
from nx_engine.core import events, registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill import service as module

from .conftest import Bench, Make
from .stand_ins import HOSTED_ID

DECISION = {
    "approver": "Sample Person",
    "kind": "privacy",
    "reason": "Sample: the data has to stay in the house.",
}


def in_days(days: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def too_small(bench: Bench) -> None:
    """82% and 78% of 600: no clear gap, and enough cases to say so."""
    bench.score(OPEN_TEACHER_ID, 492, 600)
    bench.score(OPEN_STUDENT_ID, 480, 600)


def wait(what: Any, *, seconds: float = 60) -> None:
    until = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < until, f"it did not happen in {seconds} seconds"
        time.sleep(0.01)


def test_both_answer_the_same_test_set_before_the_teacher_works(
    bench: Bench, choices: Make
) -> None:
    run = bench.start(choices())
    assert (run["state"], run["step"]) == ("running", "answers")
    teacher, student = bench.evaluation.runs.values()
    assert (teacher.subject.model_id, student.subject.model_id) == (
        OPEN_TEACHER_ID,
        OPEN_STUDENT_ID,
    )
    assert (teacher.test_set_id, teacher.test_set_version) == (
        student.test_set_id,
        student.test_set_version,
    )
    assert not teacher.included_blind, "the blind cases are for the student at the end"
    test = bench.get(f"/runs/{run['id']}/test")
    assert test["result"]["outcome"] == "passed"
    assert test["result"]["gap"]["points"] == 35
    assert (test["can_test_again"], test["can_be_overruled"]) == (False, False)
    assert "distill.test_passed" in bench.security.audit.actions()


def test_a_teacher_behind_a_connection_is_tested_as_one(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    bench.start(choices(teacher_id=HOSTED_ID))
    teacher, student = bench.evaluation.runs.values()
    assert (teacher.subject.kind, student.subject.kind) == (
        SubjectKind.HOSTED_MODEL,
        SubjectKind.STOCK_MODEL,
    )


def test_nothing_is_asked_of_the_teacher_while_the_tests_run(bench: Bench, choices: Make) -> None:
    """The run waits in its first step, and goes on by itself when both tests have ended."""
    bench.evaluation.finish_at_once = False
    run = bench.start(choices())
    assert (run["state"], run["step"]) == ("running", "test")
    test = bench.get(f"/runs/{run['id']}/test")
    assert (test["teacher"]["state"], test["student"]["state"], test["result"]) == (
        "queued",
        "queued",
        None,
    )
    for place, one in enumerate(list(bench.evaluation.runs)):
        assert bench.get(f"/runs/{run['id']}")["step"] == "test"
        assert not bench.llm.calls
        bench.evaluation.finish(one)
        events.publish(RUN_FINISHED_TOPIC, {"run_id": one, "line_id": CLAIMS_LINE_ID})
        if place == 1:
            wait(lambda: bench.get(f"/runs/{run['id']}")["step"] == "answers")


def test_a_run_goes_on_after_the_app_was_closed(bench: Bench, choices: Make) -> None:
    """Both tests ended while nobody listened."""
    bench.evaluation.finish_at_once = False
    run = bench.start(choices())
    for one in list(bench.evaluation.runs):
        bench.evaluation.finish(one)
    assert bench.get(f"/runs/{run['id']}")["step"] == "test"
    module.stop()
    module.start()
    assert bench.get(f"/runs/{run['id']}")["step"] == "answers"
    assert len(bench.evaluation.runs) == 2, "nothing was tested twice"


def test_a_gap_that_is_too_small_stops_the_run(bench: Bench, choices: Make) -> None:
    too_small(bench)
    run = bench.start(choices())
    assert (run["state"], run["step"], run["code"]) == ("paused", "test", "gap_too_small")
    result = bench.get(f"/runs/{run['id']}/test")["result"]
    assert (result["teacher"]["passed"], result["student"]["passed"]) == (492, 480)
    assert (result["gap"]["points"], result["teacher"]["cases"]) == (2, 600)
    assert "492 of 600" in result["detail"]
    assert "480 of 600" in result["detail"]
    assert not bench.llm.calls


def test_the_minimum_gap_is_a_choice(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(minimum_gap=40))
    assert run["code"] == "gap_too_small"
    text = bench.client.get(f"{bench.api}/runs/{run['id']}/file").text
    assert load_distil_file(text).distillation.minimum_gap == 40


def test_a_student_that_is_good_enough_ends_with_the_verdict(bench: Bench, choices: Make) -> None:
    bench.score(OPEN_TEACHER_ID, 200)
    bench.score(OPEN_STUDENT_ID, 190)
    run = bench.start(choices())
    assert (run["state"], run["code"]) == ("paused", "student_good_enough")
    result = bench.get(f"/runs/{run['id']}/test")["result"]
    assert result["verdict"] == "use_smaller_model"


def test_a_teacher_that_fails_ends_the_run(bench: Bench, choices: Make) -> None:
    """Nobody can overrule it, and nobody can test the same models again in this run."""
    bench.score(OPEN_TEACHER_ID, 130)
    bench.score(OPEN_STUDENT_ID, 60)
    run = bench.start(choices())
    assert (run["state"], run["code"]) == ("failed", "teacher_fails")
    assert run["ended_at"]
    body = DECISION | {"ends_on": in_days(5)}
    refused = bench.post(f"/runs/{run['id']}/overrule", body, status=409)
    assert refused["code"] == "distill.run_state"
    assert bench.post(f"/runs/{run['id']}/test-again", status=409)["code"] == "distill.run_state"


def test_not_enough_cases_and_a_second_test_with_more(bench: Bench, choices: Make) -> None:
    bench.score(OPEN_TEACHER_ID, 18, 20)
    bench.score(OPEN_STUDENT_ID, 15, 20)
    run = bench.start(choices())
    assert run["code"] == "not_enough_cases"
    assert "Add about" in run["next_step"]

    bench.score(OPEN_TEACHER_ID, 180)
    bench.score(OPEN_STUDENT_ID, 110)
    again = bench.post(f"/runs/{run['id']}/test-again")
    assert (again["state"], again["step"]) == ("running", "answers")
    assert len(bench.evaluation.runs) == 4
    assert "distill.tested_again" in bench.security.audit.actions()


# --- overrides, with the rules of #64 --------------------------------------------


@pytest.mark.parametrize(
    ("change", "days", "code"),
    [
        ({"approver": "  "}, 30, "distill.override_name_needed"),
        ({"reason": " "}, 30, "distill.override_reason_needed"),
        ({}, -1, "distill.override_end_invalid"),
        ({}, 91, "distill.override_end_invalid"),
    ],
)
def test_an_override_needs_a_name_a_reason_and_a_day(
    bench: Bench, choices: Make, change: dict[str, str], days: int, code: str
) -> None:
    too_small(bench)
    run = bench.start(choices())
    # The date is made here and not in the list above: the tests can run over midnight.
    body = DECISION | {"ends_on": in_days(days)} | change
    assert bench.post(f"/runs/{run['id']}/overrule", body, status=422)["code"] == code
    assert bench.get(f"/runs/{run['id']}")["state"] == "paused"
    assert bench.get("/overrides", line_id=CLAIMS_LINE_ID) == []


def test_an_override_lets_the_run_go_on_and_is_recorded(bench: Bench, choices: Make) -> None:
    too_small(bench)
    run = bench.start(choices())
    after = bench.post(f"/runs/{run['id']}/overrule", DECISION | {"ends_on": in_days(30)})
    assert (after["state"], after["step"], after["reason"]) == ("running", "answers", None)

    test = bench.get(f"/runs/{run['id']}/test")
    assert test["result"]["outcome"] == "gap_too_small", "the result stays as it was"
    assert (test["overruled"]["approver"], test["overruled"]["counts_now"]) == (
        "Sample Person",
        True,
    )
    entry = next(
        one for one in bench.security.audit.entries if one.action == "distill.override_recorded"
    )
    assert entry.details["overrules"] == "gap_too_small"
    assert entry.details["approver"] == "Sample Person"
    (saved,) = registry.get(Distill).overrides(CLAIMS_LINE_ID)
    assert (saved.overrules, saved.run_id) == (DistilTestOutcome.GAP_TOO_SMALL, run["id"])


def test_an_override_counts_for_later_runs_until_it_ends(bench: Bench, choices: Make) -> None:
    too_small(bench)
    first = bench.start(choices())
    bench.post(f"/runs/{first['id']}/overrule", DECISION | {"ends_on": in_days(30)})

    body = choices(seed=2)
    assert any("Sample Person has overruled" in one for one in bench.plan(body)["warnings"])
    second = bench.start(body)
    assert second["step"] == "answers"

    # Against another "no" it does not count.
    bench.score(OPEN_TEACHER_ID, 18, 20)
    bench.score(OPEN_STUDENT_ID, 15, 20)
    assert bench.start(choices(seed=3))["code"] == "not_enough_cases"

    # On the day after its last one, new runs stop again, and the running ones go on.
    too_small(bench)
    decisions = module.service().decisions
    decisions.now = lambda: datetime.now(UTC) + timedelta(days=31)
    assert bench.start(choices(seed=4))["code"] == "gap_too_small"
    assert bench.get(f"/runs/{second['id']}")["step"] == "answers"
    (kept,) = bench.get("/overrides", line_id=CLAIMS_LINE_ID)
    assert not kept["counts_now"]


def test_an_override_can_end_early_and_ends_when_the_test_says_yes(
    bench: Bench, choices: Make
) -> None:
    too_small(bench)
    first = bench.start(choices())
    bench.post(f"/runs/{first['id']}/overrule", DECISION | {"ends_on": in_days(30)})
    (one,) = bench.get("/overrides", line_id=CLAIMS_LINE_ID)
    ended = bench.post(f"/overrides/{one['id']}/end", {"reason": "Sample: a new plan."})
    assert (ended["counts_now"], ended["closed_because"]) == (False, "Sample: a new plan.")
    refused = bench.post(f"/overrides/{one['id']}/end", {"reason": "Again."}, status=409)
    assert refused["code"] == "distill.override_over"

    second = bench.start(choices(seed=2))
    bench.post(f"/runs/{second['id']}/overrule", DECISION | {"ends_on": in_days(30)})
    bench.score(OPEN_TEACHER_ID, 180)
    bench.score(OPEN_STUDENT_ID, 110)
    bench.start(choices(seed=3))
    newest = bench.get("/overrides", line_id=CLAIMS_LINE_ID)[0]
    assert newest["closed_because"] == "A later test found that the teacher is clearly better."


def test_who_overruled_the_same_answer_in_the_fit_check_is_not_asked_again(
    bench: Bench, choices: Make
) -> None:
    class Overruled(FakeFit):
        def overrides(self, line_id: str) -> tuple[Override, ...]:
            return (
                Override(
                    id="01900000-0000-7000-8000-00000000f017",
                    line_id=line_id,
                    overrules=Verdict.USE_SMALLER_MODEL,
                    approver="Sample Person",
                    kind=OverrideReason.CONTROL,
                    reason="Sample: we need our own model.",
                    created_at=datetime(2026, 12, 1, tzinfo=UTC),
                    ends_on=date(2027, 1, 31),
                ),
            )

        def active_override(self, line_id: str) -> Override | None:
            return self.overrides(line_id)[0]

    registry.current().provide(Fit, Overruled())
    bench.score(OPEN_TEACHER_ID, 200)
    bench.score(OPEN_STUDENT_ID, 190)
    run = bench.start(choices())
    assert run["step"] == "answers"
    overruled = bench.get(f"/runs/{run['id']}/test")["overruled"]
    assert (overruled["from_fit_check"], overruled["counts_now"]) == (True, True)


# --- some categories only ------------------------------------------------------------


def with_categories(bench: Bench, choices: Make) -> dict[str, Any]:
    """The teacher is far better in “Motor”, and worse in “Travel”."""
    bench.evaluation.set_categories(OPEN_TEACHER_ID, {"Motor": (190, 200), "Travel": (165, 200)})
    bench.evaluation.set_categories(OPEN_STUDENT_ID, {"Motor": (110, 200), "Travel": (190, 200)})
    lines = [f"motor,Sample question {n} about a car?" for n in range(150)]
    lines += [f"travel,Sample question {n} about a trip?" for n in range(120)]
    added = bench.add_file("category,prompt\n" + "\n".join(lines), "prompts.csv")
    return bench.start(choices(added["id"]))


def test_the_run_can_go_on_with_the_categories_that_are_worth_it(
    bench: Bench, choices: Make
) -> None:
    run = with_categories(bench, choices)
    assert (run["state"], run["code"], run["prompts"]) == ("paused", "some_categories", 270)
    assert bench.get(f"/runs/{run['id']}/test")["result"]["offer"] == ["Motor"]

    refused = bench.post(f"/runs/{run['id']}/categories", {"categories": ["Travel"]}, status=409)
    assert refused["code"] == "distill.category_not_offered"
    after = bench.post(f"/runs/{run['id']}/categories", {"categories": ["Motor"]})
    assert (after["step"], after["prompts"]) == ("answers", 150)
    assert after["estimate"]["training"]["rows"] == 150

    # The run file says it too, so the same run can be started again from the file.
    text = bench.client.get(f"{bench.api}/runs/{run['id']}/file").text
    spec = load_distil_file(text)
    assert spec.distillation.prompts.categories == ("Motor",)
    places = module.service().prompts.chosen(
        spec.distillation.prompts.set_id, spec.distillation.prompts.use, 42, ["Motor"]
    )
    assert places == list(range(150))
    entry = bench.security.audit.entries[-1]
    assert (entry.action, entry.details["prompts"]) == ("distill.run_narrowed", 150)


def test_the_run_can_go_on_with_all_categories(bench: Bench, choices: Make) -> None:
    run = with_categories(bench, choices)
    after = bench.post(f"/runs/{run['id']}/overrule", DECISION | {"ends_on": in_days(1)})
    assert (after["step"], after["prompts"]) == ("answers", 270)


def test_a_file_with_categories_that_no_prompt_has(bench: Bench, choices: Make) -> None:
    text = bench.plan(choices())["run_file"].replace("categories: []", "categories: [Motor]")
    refused = bench.post(
        "/runs/from-file",
        {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": text},
        status=409,
    )
    assert refused["code"] == "distill.no_prompt_in_categories"


# --- what can go wrong ------------------------------------------------------------------


def test_a_teacher_that_is_also_the_judge(bench: Bench, choices: Make) -> None:
    bench.evaluation.judge_with(CLAIMS_TEST_SET_ID, OPEN_TEACHER_ID)
    body = choices()
    assert any("also a judge" in one for one in bench.plan(body)["warnings"])
    run = bench.start(body)
    (note,) = bench.get(f"/runs/{run['id']}/test")["result"]["notes"]
    assert "may be too high" in note

    bench.evaluation.judge_with(CLAIMS_TEST_SET_ID, HOSTED_ID)
    assert not any("also a judge" in one for one in bench.plan(body)["warnings"])

    bench.evaluation.grading_problem = "Sample: a person decides about each answer."
    assert bench.plan(body)["can_start"]


def test_a_test_that_fails_can_be_done_again(bench: Bench, choices: Make) -> None:
    bench.evaluation.finish_at_once = False
    run = bench.start(choices())
    first = next(iter(bench.evaluation.runs))
    bench.evaluation.finish(first, failure_reason="Sample: the server stopped.")
    module.service().flow.advance(run["id"])
    stopped = bench.get(f"/runs/{run['id']}")
    assert (stopped["state"], stopped["code"]) == ("paused", "test_failed")
    assert "Sample: the server stopped." in stopped["reason"]
    assert not bench.get(f"/runs/{run['id']}/test")["can_be_overruled"]
    refused = bench.post(
        f"/runs/{run['id']}/overrule", DECISION | {"ends_on": in_days(1)}, status=409
    )
    assert refused["code"] == "distill.nothing_to_overrule"

    bench.evaluation.finish_at_once = True
    assert bench.post(f"/runs/{run['id']}/test-again")["step"] == "answers"


def test_a_model_that_cannot_be_tested_stops_the_run_with_the_reason(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise SubjectNotUsableError("Sample: this model cannot be tested.")

    monkeypatch.setattr(bench.evaluation, "run", refuse)
    run = bench.start(choices())
    assert (run["state"], run["reason"]) == ("paused", "Sample: this model cannot be tested.")


def test_a_cancel_stops_both_tests(bench: Bench, choices: Make) -> None:
    bench.evaluation.finish_at_once = False
    run = bench.start(choices())
    bench.post(f"/runs/{run['id']}/cancel")
    assert {one.state for one in bench.evaluation.runs.values()} == {RunState.CANCELLED}
    module.service().flow.advance(run["id"])
    assert bench.get(f"/runs/{run['id']}")["state"] == "cancelled"


def test_only_a_test_set_for_quality_counts(bench: Bench, choices: Make) -> None:
    old = bench.evaluation.test_sets[CLAIMS_TEST_SET_ID]
    bench.evaluation.test_sets[CLAIMS_TEST_SET_ID] = replace(old, kind=TestSetKind.SAFETY)
    assert bench.plan(choices())["test_set_id"] != CLAIMS_TEST_SET_ID
