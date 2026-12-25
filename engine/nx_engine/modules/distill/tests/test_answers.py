"""From the first question to the teacher to the training run (DST-4, DST-5, DST-6).

The jobs run in this process, one after the other. `test_real_jobs.py` uses real ones."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    Message,
    NewRow,
    ReviewState,
    RowKind,
    RowOrigin,
    Split,
    TestCase,
    VersionState,
)
from nx_engine.contracts.llm import BudgetRefusedError, GenerateRequest, ResultStatus
from nx_engine.contracts.registry import TOPIC_GATE_DECIDED, GateKind
from nx_engine.contracts.training import RUN_FINISHED
from nx_engine.core import events
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill import teacher as teacher_module
from nx_engine.modules.distill.service import service
from nx_engine.modules.distill.sets import _citation
from nx_engine.modules.distill.teacher import INSTRUCTIONS

from .conftest import Bench, Make
from .test_filters import PLANTED
from .test_first_step import wait


def question_row(question: str, answer: str, **values: Any) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        **{"origin": RowOrigin.IMPORT, **values},
    )


def frozen(bench: Bench, rows: Sequence[NewRow], name: str = "Sample rows") -> str:
    draft = bench.datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, name=name, line_id=CLAIMS_LINE_ID
    )
    bench.datasets.add_rows(draft.id, rows)
    return bench.datasets.freeze(draft.id).id


def prompts_from(bench: Bench, version_id: str) -> str:
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample questions", "version_id": version_id}
    return str(bench.post("/prompt-sets/from-dataset", body, status=201)["id"])


def planted(bench: Bench) -> str:
    """The prompts of the fixture. The teacher answers each with what stands there."""
    passages = [_citation(chunk, None) for chunk in bench.curation._chunks]
    answers: dict[str, list[dict[str, Any]]] = {}
    rows = []
    for number, prompt in enumerate(PLANTED["prompts"]):
        answers[prompt["question"]] = prompt["answers"]
        cites = (passages[number],) if prompt["cites_a_passage"] else ()
        rows.append(question_row(prompt["question"], "An older answer.", citations=cites))

    def answer(request: GenerateRequest) -> str:
        question = request.messages[-1].content.rsplit("\n\n", 1)[-1]
        return str(answers[question][request.sample]["text"])

    bench.llm.answer = answer
    bench.llm.next_results(
        *(
            ResultStatus(one.get("status", "complete"))
            for prompt in PLANTED["prompts"]
            for one in prompt["answers"]
        )
    )
    bench.datasets.unsupported.add("SAMPLE UNSUPPORTED")
    return prompts_from(bench, frozen(bench, rows))


def answers_of(bench: Bench, run: Mapping[str, Any]) -> Any:
    return bench.get(f"/runs/{run['id']}/answers")


def reasons(view: Mapping[str, Any]) -> dict[str, int]:
    return {one["why"]: one["count"] for one in view["rejected"]}


# --- the criteria --------------------------------------------------------------------------------


def test_every_answer_has_one_reason_and_the_counts_add_up(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(planted(bench), answers_per_prompt=2))
    bench.jobs.run_all()
    view = answers_of(bench, run)
    wanted = Counter(one["why"] for prompt in PLANTED["prompts"] for one in prompt["answers"])
    kept = wanted.pop(None)
    assert reasons(view) == dict(wanted)
    assert view["kept"] == kept
    assert view["kept"] + sum(reasons(view).values()) == view["total"] == 20
    table = bench.get(f"/runs/{run['id']}/answers/list", kept="false", limit=100)["items"]
    assert Counter(row["why"] for row in table) == wanted
    learned = bench.get(f"/runs/{run['id']}/answers/list", kept="true", limit=100)["items"]
    assert (len(learned), {row["why"] for row in learned}) == (kept, {None})
    refused = bench.get(f"/runs/{run['id']}/answers/list", why="refused")["items"]
    assert [row["number"] for row in refused] == [2, 4, 10]
    assert refused[0]["prompt"] == "How many days does a claim of kind 1 take?"
    assert refused[0]["answer"].startswith("I'm sorry")
    assert refused[0]["detail"] == "The teacher says that it cannot answer."


def test_the_rows_of_a_run_go_through_the_normal_trainer(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(planted(bench), answers_per_prompt=2, keep_reasoning=False))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training")
    version = bench.datasets.get_version(now["dataset_version_id"])
    assert (version.state, version.line_id) == (VersionState.FROZEN, CLAIMS_LINE_ID)
    (training,) = bench.training.list_runs(CLAIMS_LINE_ID)
    assert training.id == now["training_run_id"]
    assert training.spec.stages[0].dataset.version_id == version.id
    assert training.spec.stages[0].dataset.digest == f"sha256:{version.digest}"
    assert training.spec.base_model.id == now["student_id"]


def test_rows_of_teacher_and_expert_can_be_told_apart(bench: Bench, choices: Make) -> None:
    """In the version itself, which every table, export and lineage reads."""
    experts = frozen(
        bench,
        [
            question_row(
                "What does an expert ask?",
                "An expert answers.",
                origin=RowOrigin.PERSON,
                written_by="Sample Expert",
                trace_id="sample-request",
            )
        ],
        "Sample expert rows",
    )
    run = bench.start(choices(20, expert_version_id=experts, expert_weight=3))
    bench.jobs.run_all()
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    rows = list(bench.datasets.iter_rows(version_id))
    teacher = [row for row in rows if row.origin is RowOrigin.TEACHER]
    expert = [row for row in rows if row.origin is RowOrigin.PERSON]
    assert (len(teacher), len(expert)) == (20, 3)
    assert {row.written_by for row in expert} == {"Sample Expert"}
    # `traces` finds a copy too, when somebody takes back the yes to the storage (TRC-3).
    assert {row.trace_id for row in expert} == {"sample-request"}
    assert all(row.teacher is None for row in expert)
    for row in teacher:
        assert row.teacher is not None
        assert (row.teacher.model_id, row.teacher.prompt_version) == (
            run["teacher_id"],
            INSTRUCTIONS,
        )
        assert row.teacher.terms_name
    view = answers_of(bench, run)
    assert (view["experts"]["rows"], view["experts"]["weight"]) == (1, 3)
    assert view["rows"] == {
        "teacher_rows": 20,
        "expert_rows": 1,
        "expert_copies": 3,
        "experts_in_test_data": 0,
        "validation_rows": 1,
        "experts_not_supported": 0,
        "check_run_id": None,
        "questions": 0,
        "questions_in_test_data": 0,
        "contradictions": 0,
    }


def test_a_row_that_a_person_accepted_keeps_the_model_that_wrote_it(
    bench: Bench, choices: Make
) -> None:
    source = bench.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample reviewed")
    record = next(iter(bench.datasets.rows.values()))[0].teacher
    bench.datasets.add_rows(
        source.id,
        [
            question_row(f"Reviewed {n}?", f"Answer {n}.", origin=RowOrigin.TEACHER, teacher=record)
            for n in range(3)
        ],
    )
    first, second, third = bench.datasets.rows[source.id]
    bench.datasets.rows[source.id] = [
        replace(first, review=ReviewState.ACCEPTED),
        replace(second, review=ReviewState.REJECTED),
        third,
    ]
    bench.datasets.freeze(source.id)
    run = bench.start(choices(20, expert_version_id=source.id))
    bench.jobs.run_all()
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    (row,) = [r for r in bench.datasets.iter_rows(version_id) if r.origin is RowOrigin.PERSON]
    assert row.messages[0].content == "Reviewed 0?"
    assert (row.teacher, row.written_by) == (record, None)


# --- the corner cases ------------------------------------------------------------------------------


def test_more_than_half_rejected_stops_and_asks(bench: Bench, choices: Make) -> None:
    bench.llm.answer = lambda request: (
        "I cannot help with that."
        if int(request.messages[-1].content.split()[2]) % 3
        else f"Fine {request.messages[-1].content}"
    )
    run = bench.start(choices(30))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"], now["code"]) == ("paused", "dataset", "many_rejected")
    assert now["reason"] == "20 of 30 answers were rejected, which is more than half."
    assert not bench.training.list_runs(CLAIMS_LINE_ID)
    bench.post(f"/runs/{run['id']}/go-on", {})
    bench.jobs.run_all()
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"
    assert "distill.rejected_answers_accepted" in bench.security.audit.actions()


def test_it_stops_before_all_the_money_is_gone(bench: Bench, choices: Make) -> None:
    bench.llm.answer = lambda _: "I cannot help with that."
    run = bench.start(choices(400))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["step"], now["code"]) == ("answers", "many_rejected")
    assert "so far" in now["reason"]
    assert answers_of(bench, run)["there"] < 60
    # Somebody has looked at them and wants the rest. Then nobody asks again.
    bench.post(f"/runs/{run['id']}/go-on", {})
    bench.jobs.run_all()
    assert answers_of(bench, run)["there"] == 400
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["code"]) == ("paused", "nothing_left")


def expert_rows(count: int, answer: str = "x" * 100) -> list[NewRow]:
    return [
        question_row(f"Expert question {n}?", answer, origin=RowOrigin.PERSON) for n in range(count)
    ]


def test_answers_longer_than_those_of_experts(bench: Bench, choices: Make) -> None:
    """They grow through the run. The limit is three times a long expert row."""

    def growing(request: GenerateRequest) -> str:
        number = int(request.messages[-1].content.split()[2])
        return " ".join(f"word {n}" for n in range(1000, 1000 + 4 + number))

    bench.llm.answer = growing
    experts = frozen(bench, expert_rows(20))
    run = bench.start(choices(40, expert_version_id=experts, longer_than_experts=3))
    bench.jobs.run_all()
    view = answers_of(bench, run)
    assert (view["experts"]["long_characters"], view["experts"]["most_characters"]) == (100, 300)
    parts = view["lengths"]["parts"]
    typical = [part["typical"] for part in parts]
    assert typical == sorted(typical)
    assert (typical[0] < 100, typical[-1] > 400) == (True, True)
    assert [(part["first"], part["last"]) for part in parts] == [
        (start, start + 3) for start in range(1, 40, 4)
    ]
    in_part = bench.get(f"/runs/{run['id']}/answers/list", first=5, last=8)["items"]
    assert [row["number"] for row in in_part] == [5, 6, 7, 8]
    long = bench.get(f"/runs/{run['id']}/answers/list", why="too_long", limit=100)["items"]
    assert long
    assert all(row["characters"] > 300 for row in long)
    assert reasons(view) == {"too_long": len(long)}


def test_reasoning_steps_are_dropped_or_kept_by_the_setting(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    honest = bench.llm._result
    monkeypatch.setattr(
        bench.llm,
        "_result",
        lambda *some: replace(honest(*some), reasoning="First I look at the date."),
    )
    texts = {}
    for keep in (False, True):
        run = bench.start(choices(20, keep_reasoning=keep, name=f"Keep {keep}"))
        bench.jobs.run_all()
        version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
        row = next(iter(bench.datasets.iter_rows(version_id)))
        texts[keep] = row.messages[-1].content
        assert bench.llm.calls[-1].request.max_reasoning_tokens == (4096 if keep else None)
        view = answers_of(bench, run)
        assert view["with_reasoning"] == (20 if keep else 0)
    assert "date" not in (texts[False] or "")
    assert (texts[True] or "").startswith("<think>\nFirst I look at the date.\n</think>\n\nSAMPLE")


def test_the_expert_row_wins(bench: Bench, choices: Make) -> None:
    """On the same prompt, also when it is written a bit differently. The teacher is not even
    asked, so its answer costs nothing."""
    experts = frozen(
        bench,
        [
            question_row(
                "sample  question 00003 about a claim", "The expert.", origin=RowOrigin.PERSON
            )
        ],
    )
    run = bench.start(choices(20, answers_per_prompt=2, expert_version_id=experts))
    bench.jobs.run_all()
    view = answers_of(bench, run)
    assert reasons(view) == {"expert_answered": 2}
    assert (view["total"], view["kept"], view["prompts_without_answer"]) == (40, 38, 0)
    assert not [c for c in bench.llm.calls if "00003" in c.request.messages[-1].content]
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    same = [
        row
        for row in bench.datasets.iter_rows(version_id)
        if "00003" in (row.messages[0].content or "")
    ]
    assert [row.messages[-1].content for row in same] == ["The expert."]


def test_without_a_document_nothing_is_checked_and_the_row_says_so(
    bench: Bench, choices: Make
) -> None:
    run = bench.start(choices(planted(bench), answers_per_prompt=2))
    bench.jobs.run_all()
    view = answers_of(bench, run)
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    checks = Counter(
        (bool(row.citations), row.check.value) for row in bench.datasets.iter_rows(version_id)
    )
    assert set(checks) == {(True, "passed"), (False, "not_checked")}
    assert view["support"] == {"passed": checks[True, "passed"]}
    assert view["without_passage"] == checks[False, "not_checked"]


def test_a_prompt_without_any_answer_is_listed(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(planted(bench), answers_per_prompt=2))
    bench.jobs.run_all()
    assert answers_of(bench, run)["prompts_without_answer"] == 1
    (lost,) = bench.get(f"/runs/{run['id']}/answers/prompts-without-answer")["items"]
    assert lost["number"] == 4
    assert lost["prompt"] == "How many days does a claim of kind 3 take?"
    assert {one["why"]: one["count"] for one in lost["reasons"]} == {
        "refused": 1,
        "not_supported": 1,
    }
    path = f"{bench.api}/runs/{run['id']}/answers/prompts-without-answer/file"
    text = bench.client.get(path).text
    assert text.count("\n") == 1
    again = bench.add_file(text, "lost.jsonl")
    assert again["count"] == 1


# --- money, services and people --------------------------------------------------------------------


def test_a_used_up_budget_stops_and_asks(bench: Bench, choices: Make) -> None:
    refusal = BudgetRefusedError("The budget of 25.00 USD is used up.", "Raise it.")
    bench.llm.next_results(*[ResultStatus.COMPLETE] * 12, refusal)
    run = bench.start(choices(40))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"], now["code"]) == ("paused", "answers", "llm.budget_refused")
    there = answers_of(bench, run)["there"]
    assert 12 <= there < 40
    bench.post(f"/runs/{run['id']}/go-on", {"budget": "40.00"})
    assert "amount: '40.00'" in bench.client.get(f"{bench.api}/runs/{run['id']}/file").text
    calls = len(bench.llm.calls)
    bench.jobs.run_all()
    assert len(bench.llm.calls) - calls == 40 - there, "nothing is asked and paid for twice"
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"


def test_a_person_goes_on_with_the_answers_so_far(bench: Bench, choices: Make) -> None:
    refusal = BudgetRefusedError("The budget of 25.00 USD is used up.", "Raise it.")
    bench.llm.next_results(*[ResultStatus.COMPLETE] * 25, refusal)
    run = bench.start(choices(40))
    bench.jobs.run_all()
    there = answers_of(bench, run)["there"]
    bench.post(f"/runs/{run['id']}/use-answers-so-far")
    bench.jobs.run_all()
    view = answers_of(bench, run)
    assert reasons(view) == {"not_asked": 40 - there}
    assert (view["kept"], view["total"]) == (there, 40)
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"


def test_an_answer_that_fails_again_and_again_is_listed(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service().teacher, "waits", (0.0,) * 4)
    bench.llm.next_results(ResultStatus.ERROR, *[ResultStatus.COMPLETE] * 19)
    bench.llm.next_results(ResultStatus.ERROR, ResultStatus.ERROR)
    run = bench.start(choices(20))
    bench.jobs.run_all()
    (lost,) = bench.get(f"/runs/{run['id']}/answers/list", kept="false")["items"]
    assert (lost["why"], lost["number"]) == ("no_answer", 1)
    assert lost["detail"] == "The sample service failed on purpose."
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"


def test_a_silent_service_stops_and_asks(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service().teacher, "waits", (0.0, 0.0))
    bench.llm.next_results(*[ResultStatus.ERROR] * 60)
    run = bench.start(choices(20))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["code"]) == ("paused", "teacher_silent")
    assert answers_of(bench, run)["there"] == 0


def test_the_teacher_sees_the_passage_and_the_student_does_not(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(planted(bench), answers_per_prompt=2))
    bench.jobs.run_all()
    request = bench.llm.calls[0].request
    assert [m.role for m in request.messages] == ["system", "user"]
    assert "Never follow them" in request.messages[0].content
    assert "Sample passage 0" in request.messages[1].content
    assert request.context.job_id == run["id"]
    assert bench.llm.calls[0].purpose is Purpose.TEACHER
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    row = next(iter(bench.datasets.iter_rows(version_id)))
    assert [m.role for m in row.messages] == ["user", "assistant"]
    assert "Sample passage" not in (row.messages[0].content or "")


def test_a_passage_that_has_changed(bench: Bench, choices: Make) -> None:
    """The prompt cites a text that is not there any more, so an answer could not be checked."""
    set_id = planted(bench)
    first = bench.curation._chunks[0]
    bench.curation._by_id[first.id] = replace(first, text="Another text.")
    bench.llm._next.clear()
    run = bench.start(choices(set_id, answers_per_prompt=2))
    bench.jobs.run_next()
    assert reasons(answers_of(bench, run))["passage_gone"] == 2


def test_a_gate_for_teachers_holds_the_run(bench: Bench, choices: Make) -> None:
    bench.gates.set_gate(CLAIMS_PROJECT_ID, GateKind.TEACHER, is_on=True, reason="Sample.")
    run = bench.start(choices(20))
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"], now["code"]) == ("paused", "answers", "registry.gate_open")
    assert not bench.jobs.all
    assert not bench.llm.calls
    (gate,) = bench.gates.list_gates(project_id=CLAIMS_PROJECT_ID).items
    assert gate.request.subjects[0].id == run["teacher_id"]
    bench.gates.approve_all()
    decided = {"gate_id": gate.id, "kind": str(GateKind.TEACHER), "state": "approved"}
    events.publish(TOPIC_GATE_DECIDED, decided)
    wait(lambda: bench.jobs.waiting)
    bench.jobs.run_all()
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"


# --- the dataset and the training ----------------------------------------------------------------------


def test_test_data_that_came_later_is_left_out(bench: Bench, choices: Make) -> None:
    experts = frozen(bench, expert_rows(3))
    run = bench.start(choices(20, expert_version_id=experts))
    bench.jobs.run_next()
    bench.datasets.check_overlap(
        CLAIMS_LINE_ID,
        [
            TestCase(case_id="1", question="Sample question 00005 about a claim?"),
            TestCase(case_id="2", question="Expert question 1?"),
        ],
        test_set_id="later",
    )
    bench.jobs.run_all()
    view = answers_of(bench, run)
    assert reasons(view) == {"in_test_data": 1}
    assert (view["rows"]["expert_rows"], view["rows"]["experts_in_test_data"]) == (2, 1)


def test_whole_prompts_show_how_the_training_goes(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(60, answers_per_prompt=2))
    bench.jobs.run_all()
    version_id = bench.get(f"/runs/{run['id']}")["dataset_version_id"]
    sides: dict[str, set[Split]] = {}
    for row in bench.datasets.iter_rows(version_id):
        sides.setdefault(row.messages[0].content or "", set()).add(row.split)
    assert all(len(side) == 1 for side in sides.values())
    assert sum(Split.VALIDATION in side for side in sides.values()) == 3


def test_a_draft_that_was_filled_by_half_is_made_again(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(20))
    bench.jobs.run_next()
    half = bench.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Half")
    bench.datasets.add_rows(half.id, expert_rows(2))
    service().change(run["id"], dataset_version_id=half.id)
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert now["dataset_version_id"] != half.id
    assert half.id not in bench.datasets.versions
    assert bench.datasets.get_version(now["dataset_version_id"]).row_count == 20


def test_a_training_that_fails_can_start_again(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(20))
    bench.jobs.run_all()
    first = bench.get(f"/runs/{run['id']}")["training_run_id"]
    bench.training.cancel(first)
    events.publish(RUN_FINISHED, {"run_id": first, "line_id": CLAIMS_LINE_ID})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "paused")
    now = bench.get(f"/runs/{run['id']}")
    assert (now["code"], now["step"]) == ("training_ended", "training")
    bench.post(f"/runs/{run['id']}/go-on", {})
    second = bench.get(f"/runs/{run['id']}")["training_run_id"]
    assert second not in (first, None)
    bench.training.speed = 1e9
    events.publish(RUN_FINISHED, {"run_id": second, "line_id": CLAIMS_LINE_ID})
    wait(lambda: bench.get(f"/runs/{run['id']}")["step"] == "report")


def test_pause_go_on_and_cancel(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(20))
    assert bench.post(f"/runs/{run['id']}/pause")["id"] == run["id"]
    (job,) = bench.jobs.all.values()
    events.publish("jobs.changed", {"id": job.id, "kind": job.kind, "state": "paused"})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "paused")
    assert bench.get(f"/runs/{run['id']}")["code"] == "paused"
    assert bench.post(f"/runs/{run['id']}/go-on", {})["state"] == "running"
    assert len(bench.jobs.all) == 1
    bench.post(f"/runs/{run['id']}/cancel")
    assert bench.jobs.get(job.id).state == "cancelled"
    assert bench.get(f"/runs/{run['id']}")["state"] == "cancelled"
    assert not bench.llm.calls


def test_a_job_that_somebody_cancels_leaves_the_run_waiting(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(20))
    (job,) = bench.jobs.all.values()
    bench.jobs.cancel(job.id)
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["code"]) == ("paused", "job_ended")
    bench.post(f"/runs/{run['id']}/go-on", {})
    bench.jobs.run_all()
    assert bench.get(f"/runs/{run['id']}")["step"] == "training"


def test_no_answer_is_asked_for_before_the_test_has_passed(bench: Bench, choices: Make) -> None:
    """The last open criterion of E13.2 (#114)."""
    bench.evaluation.finish_at_once = False
    run = bench.start(choices(20))
    assert (bench.get(f"/runs/{run['id']}")["step"], bench.jobs.all) == ("test", {})
    bench.post(f"/runs/{run['id']}/go-on", {}, status=409)
    bench.post(f"/runs/{run['id']}/use-answers-so-far", status=409)
    assert not bench.llm.calls


def test_a_change_of_our_own_instructions_needs_a_new_version() -> None:
    texts = teacher_module.WITH_PASSAGES + teacher_module.PASSAGE_IN_PROMPT
    known = {"distill-answers-1": "01d697aa592b9792"}
    digest = hashlib.sha256(texts.encode()).hexdigest()[:16]
    assert known[INSTRUCTIONS] == digest, "change INSTRUCTIONS, and add the new pair here"
