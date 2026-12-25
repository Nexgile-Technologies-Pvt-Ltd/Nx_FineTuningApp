"""The check whether a passage supports the answer, with a made-up judge."""

from __future__ import annotations

import json
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import CheckResult, DatasetRow, ReviewState, VersionNotReadyError
from nx_engine.contracts.llm import GenerateRequest, ResultStatus
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.modules.datasets.facts import FactState
from nx_engine.modules.datasets.pairs import PairSettings
from nx_engine.modules.datasets.runs import Run, RunState
from nx_engine.modules.datasets.service import LeftOutReason, ModelNotAllowedError
from nx_engine.modules.datasets.support import (
    Accuracy,
    NothingToCheckError,
    SupportDetails,
    SupportSettings,
)
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite, fill

SAMPLE = json.loads(
    (Path(__file__).parents[5] / "fixtures/datasets/support.json").read_text(encoding="utf-8")
)
LIMIT = "A branch may approve a claim of up to 5,000 euros. The excess is 250 euros."
DEADLINE = "A larger claim goes to the regional office within 14 days."
JUDGE = SupportSettings(model_id=OPEN_STUDENT_ID)


def verdict(word: str, sentence: str = "", reason: str = "A made-up reason.") -> str:
    return json.dumps({"sentence": sentence, "reason": reason, "verdict": word})


def between(request: GenerateRequest, name: str) -> str:
    """The text between the marks with this name."""
    text = request.messages[-1].content
    return text.split(f"[{name} ", 1)[1].split("]\n", 1)[1].split(f"\n[end of {name} ")[0]


def draft(world: World, *pairs: tuple[str, str, list[int]]) -> str:
    """A draft with rows that cite LIMIT (0) and DEADLINE (1)."""
    chunks = fill(world, [LIMIT, DEADLINE], each=1)
    world.service.runs.waits = (0.0,)
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    world.service.add_rows(
        version,
        [
            chat(question, answer, citations=tuple(cite(chunks[i]) for i in cited))
            for question, answer, cited in pairs
        ],
    )
    return version


def check(world: World, version: str, settings: SupportSettings = JUDGE) -> Run:
    return world.service.runs.wait(world.service.support.start(version, settings).id)


def result(world: World, version: str, place: int = 0) -> tuple[DatasetRow, SupportDetails]:
    entry = world.service.list_rows(version)[place]
    details = world.service.trails.details(version, entry.row.row_id)
    assert details.support is not None
    return details.row, details.support


GOOD = ("What may a branch approve?", "Up to 5,000 euros.", [0])


def test_a_supported_answer_passes_with_its_sentence(world: World) -> None:
    version = draft(world, GOOD)
    world.llm.answer = lambda _: verdict(
        "supported", "a branch may approve a claim of up to 5,000 euros"
    )
    run = check(world, version)
    assert (run.state, run.made) == (RunState.SUCCEEDED, 1)
    row, found = result(world, version)
    assert (row.check, found.result) == (CheckResult.PASSED, CheckResult.PASSED)
    assert found.reason == "A made-up reason."
    assert found.sentence == "a branch may approve a claim of up to 5,000 euros"
    assert found.chunk_id == row.citations[0].chunk_id
    assert found.judge is not None
    assert (found.judge.model_id, found.judge.prompt_version) == (OPEN_STUDENT_ID, "support-1")
    assert not found.own_work
    assert world.service.get_version(version).rows_by_check == {CheckResult.PASSED: 1}


@pytest.mark.parametrize("word", ["not_supported", "partly_supported"])
def test_an_answer_without_support_goes_to_the_rejected_list(world: World, word: str) -> None:
    version = draft(world, GOOD, ("Who pays?", "The customer pays all.", [0]))
    world.llm.answer = lambda r: (
        verdict(word, reason="Nobody says who pays.")
        if "pays" in between(r, "question")
        else verdict("supported", LIMIT)
    )
    check(world, version)
    assert [e.left_out for e in world.service.list_rows(version)] == [
        None,
        LeftOutReason.NOT_SUPPORTED,
    ]
    row, found = result(world, version, 1)
    assert (row.check, found.reason) == (CheckResult.FAILED, "Nobody says who pays.")
    assert world.service.get_version(version).row_count == 1
    status = world.service.support.status(version)
    assert (status.results, status.rejected) == ({CheckResult.PASSED: 1}, 1)

    # A person can take it back, and the next check does not reject it again.
    world.service.put_back(version, [row.row_id])
    check(world, version, JUDGE.model_copy(update={"again": True}))
    entry = world.service.list_rows(version)[1]
    assert (entry.left_out, entry.row.check) == (None, CheckResult.FAILED)
    # That is no review: nobody compared the row with a rubric.
    assert entry.row.review is ReviewState.UNREVIEWED


def test_a_number_without_a_source_never_passes(world: World) -> None:
    version = draft(world, ("What may a branch approve?", "Up to 6,000 euros.", [0]))
    world.llm.answer = lambda _: verdict("supported", LIMIT)
    check(world, version)
    row, found = result(world, version)
    assert row.check is CheckResult.REVIEW
    assert "“6,000” is not in the passage." in found.reason


def test_a_right_calculation_goes_to_a_person(world: World) -> None:
    version = draft(world, ("What do I get for 5,000 euros?", "4,750 euros.", [0]))
    world.llm.answer = lambda _: verdict("supported", LIMIT)
    check(world, version)
    row, found = result(world, version)
    assert row.check is CheckResult.REVIEW
    assert found.findings[0].state is FactState.CALCULATED
    assert "5000 − 250" in found.reason
    assert world.service.get_version(version).row_count == 1


def test_an_answer_can_need_two_passages(world: World) -> None:
    answer = "Up to 5,000 euros, and otherwise the regional office decides within 14 days."
    version = draft(world, ("Who decides?", answer, [0, 1]))
    world.llm.answer = lambda _: verdict("supported", DEADLINE)
    check(world, version)
    row, found = result(world, version)
    assert (row.check, found.findings) == (CheckResult.PASSED, ())
    assert found.chunk_id == row.citations[1].chunk_id
    request = world.llm.calls[0].request
    assert (between(request, "passage 1"), between(request, "passage 2")) == (LIMIT, DEADLINE)


def test_the_prompt_asks_for_support_and_not_for_truth(world: World) -> None:
    version = draft(world, GOOD)
    check(world, version)
    (call,) = world.llm.calls
    assert call.purpose is Purpose.JUDGE_SHAPING
    assert "Do not judge whether the passages are right or up to date." in (
        call.request.messages[0].content
    )


def test_a_judge_that_wrote_the_row_is_named(world: World) -> None:
    fill(world, [LIMIT])
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    made = world.service.pairs.start(version, PairSettings(model_id=OPEN_TEACHER_ID))
    world.service.runs.wait(made.id)
    check(world, version, SupportSettings(model_id=OPEN_TEACHER_ID))
    _, found = result(world, version)
    assert found.own_work


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (ResultStatus.INVALID, "asked form"),
        (ResultStatus.EMPTY, "empty answer"),
        (ResultStatus.CUT, "longer than the limit"),
        (ResultStatus.REFUSED, ""),
        (verdict("unclear", reason="It can be read in two ways."), "two ways"),
        (verdict("supported", "A sentence that nobody wrote."), "in no passage"),
        (verdict("supported", ""), "in no passage"),
    ],
)
def test_no_clear_result_is_unsure_and_never_passed(
    world: World, answer: ResultStatus | str, words: str
) -> None:
    version = draft(world, GOOD)
    if isinstance(answer, ResultStatus):
        world.llm.next_results(answer)
    else:
        world.llm.answer = lambda _: answer
    run = check(world, version)
    assert run.state is RunState.SUCCEEDED
    row, found = result(world, version)
    assert row.check is CheckResult.UNSURE
    assert words in found.reason


def test_a_judge_that_keeps_failing_on_one_row_leaves_it_unsure(world: World) -> None:
    version = draft(world, GOOD, ("Who decides?", "The branch.", [0]))
    generate = world.llm.generate

    def failing(request: GenerateRequest, *args: Any, **more: Any) -> Any:
        if between(request, "question") == "Who decides?":
            world.llm.next_results(ResultStatus.ERROR)
        return generate(request, *args, **more)

    world.llm.generate = failing  # type: ignore[method-assign]
    world.llm.answer = lambda _: verdict("supported", LIMIT)
    run = check(world, version)
    assert (run.state, run.failed) == (RunState.SUCCEEDED, 1)
    assert [e.row.check for e in world.service.list_rows(version)] == [
        CheckResult.PASSED,
        CheckResult.UNSURE,
    ]


def test_without_a_judge_only_the_rules_look(world: World) -> None:
    version = draft(
        world,
        GOOD,
        ("What may a branch approve?", "Up to 6,000 euros.", [0]),
        ("How much is paid?", "4,750 euros.", [0]),
    )
    check(world, version, SupportSettings())
    assert [e.row.check for e in world.service.list_rows(version)] == [
        CheckResult.UNSURE,
        CheckResult.FAILED,
        CheckResult.REVIEW,
    ]
    assert world.llm.calls == []


def test_a_judge_needs_the_same_permission_as_a_teacher(world: World) -> None:
    version = draft(world, GOOD)
    with pytest.raises(ModelNotAllowedError):
        world.service.support.start(version, SupportSettings(model_id=LOCKED_TEACHER_ID))
    assert world.llm.calls == []


def test_every_row_with_a_passage_has_a_result_before_the_freeze(world: World) -> None:
    version = draft(world, GOOD)
    # Nothing can be checked where no passage is cited.
    world.service.add_rows(version, [chat("Who wrote this?", "A person.")])
    with pytest.raises(VersionNotReadyError, match="1 row was not checked"):
        world.service.freeze(version)
    world.llm.answer = lambda _: verdict("supported", LIMIT)
    check(world, version)
    status = world.service.support.status(version)
    assert (status.waiting, status.without_passage) == (0, 1)
    world.service.freeze(version)
    with pytest.raises(NothingToCheckError):
        fresh = world.service.create_draft(project_id=PROJECT, parent_version_id=version).id
        world.service.support.start(fresh, JUDGE)


def test_an_edited_answer_is_checked_again(world: World) -> None:
    version = draft(world, ("What may a branch approve?", "Up to 6,000 euros.", [0]))
    check(world, version, SupportSettings())
    (entry,) = world.service.list_rows(version)
    assert entry.left_out == LeftOutReason.NOT_SUPPORTED
    # Another category says nothing about the answer.
    world.service.edit_row(version, entry.row.row_id, category="Claims")
    (entry,) = world.service.list_rows(version)
    assert (entry.left_out, entry.row.check) == (LeftOutReason.NOT_SUPPORTED, CheckResult.FAILED)
    world.service.edit_row(version, entry.row.row_id, messages=chat(*GOOD[:2]).messages)
    (entry,) = world.service.list_rows(version)
    assert (entry.left_out, entry.row.check) == (None, CheckResult.NOT_CHECKED)
    assert world.service.trails.details(version, entry.row.row_id).support is None


def test_an_edit_during_the_check_keeps_the_new_text_unchecked(world: World) -> None:
    version = draft(world, GOOD)
    (entry,) = world.service.list_rows(version)
    entered, go = threading.Event(), threading.Event()

    def slow(_: GenerateRequest) -> str:
        entered.set()
        go.wait(10)
        return verdict("supported", LIMIT)

    world.llm.answer = slow
    run = world.service.support.start(version, JUDGE)
    assert entered.wait(10)
    world.service.edit_row(
        version, entry.row.row_id, messages=chat("Who pays?", "Nobody.").messages
    )
    go.set()
    world.service.runs.wait(run.id)
    assert world.service.list_rows(version)[0].row.check is CheckResult.NOT_CHECKED


def test_a_frozen_version_keeps_the_reason_it_was_frozen_with(world: World) -> None:
    version = draft(world, GOOD)
    world.llm.answer = lambda _: verdict("supported", LIMIT, "The first reason.")
    check(world, version)
    world.service.freeze(version)
    later = world.service.create_draft(project_id=PROJECT, parent_version_id=version).id
    world.llm.answer = lambda _: verdict("not_supported", reason="The second reason.")
    check(world, later, JUDGE.model_copy(update={"again": True}))
    assert result(world, version)[1].reason == "The first reason."
    assert result(world, later)[1].reason == "The second reason."


def test_a_passage_that_is_gone_leaves_the_row_unsure(world: World) -> None:
    version = draft(world, GOOD)
    world.curation = type(world.curation)([])
    check(world, version)
    row, found = result(world, version)
    assert row.check is CheckResult.UNSURE
    assert "not stored any more" in found.reason


def labelled(world: World, judge: str) -> tuple[str, Counter[tuple[str, CheckResult]]]:
    """Check the labelled sample of `fixtures/`. The judge is perfect, or says yes to all."""
    chunks = dict(
        zip(SAMPLE["passages"], fill(world, list(SAMPLE["passages"].values()), each=1), strict=True)
    )
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    pairs = SAMPLE["pairs"]
    world.service.add_rows(
        version,
        [chat(p["question"], p["answer"], citations=(cite(chunks[p["passage"]]),)) for p in pairs],
    )
    labels = {(p["question"], p["answer"]): p["label"] for p in pairs}

    def answer(request: GenerateRequest) -> str:
        word = labels[between(request, "question"), between(request, "answer")]
        return verdict("supported" if judge == "yes" else word, between(request, "passage 1"))

    world.llm.answer = answer
    check(world, version, JUDGE if judge else SupportSettings())
    counts: Counter[tuple[str, CheckResult]] = Counter()
    for entry in world.service.list_rows(version, limit=100):
        row = entry.row
        text = (row.messages[0].content or "", row.messages[1].content or "")
        counts[labels[text], row.check] += 1
    return version, counts


def test_the_counts_of_the_rules_alone_on_the_labelled_sample(world: World) -> None:
    """These counts are in docs/decisions/E11.3.md. Change both together."""
    _, counts = labelled(world, "")
    assert counts == {
        ("supported", CheckResult.UNSURE): 14,
        ("supported", CheckResult.REVIEW): 2,
        ("partly_supported", CheckResult.REVIEW): 3,
        ("partly_supported", CheckResult.UNSURE): 3,
        ("partly_supported", CheckResult.FAILED): 1,
        ("not_supported", CheckResult.FAILED): 6,
        ("not_supported", CheckResult.REVIEW): 1,
        ("not_supported", CheckResult.UNSURE): 2,
    }


def test_the_rules_stop_a_judge_that_says_yes_to_everything(world: World) -> None:
    _, counts = labelled(world, "yes")
    assert counts == {
        ("supported", CheckResult.PASSED): 14,
        ("supported", CheckResult.REVIEW): 2,
        ("partly_supported", CheckResult.PASSED): 3,
        ("partly_supported", CheckResult.REVIEW): 4,
        ("not_supported", CheckResult.PASSED): 2,
        ("not_supported", CheckResult.REVIEW): 7,
    }


def test_the_screen_shows_how_often_the_check_was_right(world: World) -> None:
    version, _ = labelled(world, "perfect")
    support = world.service.support
    labels = {(p["question"], p["answer"]): p["label"] == "supported" for p in SAMPLE["pairs"]}
    first = support.sample(version, size=9)
    assert len(first) == 9
    assert {type(row).__name__ for row in first} == {"SampleRow"}
    # About the same number of each result, although most rows passed.
    results = Counter(
        e.row.check
        for e in world.service.list_rows(version, limit=100)
        if e.row.row_id in {row.row_id for row in first}
    )
    assert len(results) == 3
    for row in support.sample(version, size=100):
        assert row.passages[0] in SAMPLE["passages"].values()
        support.label(version, row.row_id, supported=labels[row.question, row.answer])
    assert support.sample(version) == []
    assert support.status(version).accuracy == Accuracy(
        right=30, wrong=0, unsure=2, passed_without_support=0, failed_with_support=0
    )
    wrong = next(e.row for e in world.service.list_rows(version) if e.row.check == "passed")
    support.label(version, wrong.row_id, supported=False)
    accuracy = support.status(version).accuracy
    assert (accuracy.right, accuracy.wrong, accuracy.passed_without_support) == (29, 1, 1)
