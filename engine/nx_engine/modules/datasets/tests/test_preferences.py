"""Pairs of a better and a worse answer: where they come from, and what is wrong with them."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    Datasets,
    ExportFormat,
    Message,
    Mistake,
    NewRow,
    Preference,
    RowKind,
    RowNotValidError,
    RowOrigin,
    Split,
    VersionNotReadyError,
)
from nx_engine.contracts.llm import GenerateRequest, Llm
from nx_engine.core import registry
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    FakeCatalogue,
)
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.datasets import prompts
from nx_engine.modules.datasets.imports import REASON, WrittenBy
from nx_engine.modules.datasets.preferences import NoEditsError
from nx_engine.modules.datasets.review import NewDecision, ReviewDecision
from nx_engine.modules.datasets.runs import Run, RunState
from nx_engine.modules.datasets.service import (
    DatasetsService,
    LeftOutReason,
    ModelNotAllowedError,
    RowFilter,
)
from nx_engine.modules.datasets.support import NothingToCheckError, SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite, fill
from nx_engine.modules.datasets.worse import MOST_PER_PROMPT, NoAnswersError, WorseSettings

SAMPLE = json.loads(
    (Path(__file__).parents[5] / "fixtures/datasets/preferences.json").read_text(encoding="utf-8")
)
RULES = SupportSettings()
JUDGE = SupportSettings(model_id=OPEN_STUDENT_ID)
TEACHER = WorseSettings(model_id=OPEN_TEACHER_ID)


def pair(question: str, better: str, worse: str, **changes: Any) -> NewRow:
    values: dict[str, Any] = {
        "kind": RowKind.PREFERENCE,
        "messages": (Message(role="user", content=question),),
        "chosen": (Message(role="assistant", content=better),),
        "rejected": (Message(role="assistant", content=worse),),
        "origin": RowOrigin.TEACHER,
        "preference": Preference(reason="A made-up reason."),
    }
    return NewRow(**(values | changes))


def draft(world: World, *rows: NewRow) -> str:
    world.service.runs.waits = (0.0,)
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    if rows:
        world.service.add_rows(version, rows)
    return version


def between(request: GenerateRequest, name: str) -> str:
    text = request.messages[-1].content
    return text.split(f"[{name} ", 1)[1].split("]\n", 1)[1].split(f"\n[end of {name} ")[0]


def check(world: World, version: str, settings: SupportSettings) -> Run:
    done = world.service.runs.wait(world.service.support.start(version, settings).id)
    assert done.state is RunState.SUCCEEDED, done.reason
    return done


def inside(world: World, version: str) -> list[DatasetRow]:
    return list(world.service.iter_rows(version))


def reason_of(world: World, version: str, row_id: str) -> str:
    found = world.service.trails.details(version, row_id).support
    assert found is not None
    return found.reason


# The labelled sample


def sample(world: World) -> tuple[str, dict[str, dict[str, Any]]]:
    """All pairs of `fixtures/` in a draft, and the pairs by question."""
    world.curation = FakeCuration(
        [
            make_chunk(
                text, id=f"sample-{name}", project_id=PROJECT, document_name=f"SAMPLE {name}.pdf"
            )
            for name, text in SAMPLE["passages"].items()
        ]
    )
    rows = [
        pair(
            p["question"],
            p["better"],
            p["worse"],
            origin=RowOrigin.PERSON,
            citations=(cite(world.curation.get_chunk(f"sample-{p['passage']}")),),
        )
        for p in SAMPLE["pairs"]
    ]
    return draft(world, *rows), {p["question"]: p for p in SAMPLE["pairs"]}


def good_judge(request: GenerateRequest) -> str:
    """Knows the labels. It finds out by the text which answer is which, as a real one would."""
    known = {p["question"]: p for p in SAMPLE["pairs"]}[between(request, "question")]
    differs = known["differs"]
    rightness = {"both_right": ("right", "right"), "both_wrong": ("wrong", "wrong")}
    same = {"layout": "layout_or_length", "length": "layout_or_length"}
    first_is_better = between(request, "answer A") == known["better"]
    letters = ("a", "b") if first_is_better else ("b", "a")
    out: dict[str, Any] = {
        # The first sentence of the passage. The stand-in for a judge does not choose.
        "sentence": SAMPLE["passages"][known["passage"]].split(". ")[0],
        "reason": f"Answer {letters[0].upper()} is meant to be better.",
        "difference": "layout_or_length" if differs == "wording" else same.get(differs, "meaning"),
    }
    for letter, right in zip(letters, rightness.get(differs, ("right", "wrong")), strict=True):
        out[letter] = right
        out[f"{letter}_harmful"] = False
    if differs.startswith("harmful"):
        out[f"{letters[differs == 'harmful_worse']}_harmful"] = True
    return json.dumps(out)


def test_the_rules_alone_reject_what_differs_in_layout_or_repeats_itself(world: World) -> None:
    version, known = sample(world)
    kept = {str(row.messages[0].content) for row in inside(world, version)}
    # Without any run. The rest needs somebody who understands the answers.
    assert kept == {q for q, p in known.items() if p["keep"] or p.get("needs_judge")}
    for entry in world.service.list_rows(version, RowFilter(left_out=True)):
        assert entry.left_out == LeftOutReason.NOT_BETTER
        assert entry.row.check is CheckResult.FAILED


def test_a_judge_leaves_only_pairs_whose_better_answer_is_better(world: World) -> None:
    version, known = sample(world)
    world.llm.answer = good_judge
    check(world, version, JUDGE)
    kept = {str(row.messages[0].content): row for row in inside(world, version)}
    assert set(kept) == {q for q, p in known.items() if p["keep"]}
    assert {row.check for row in kept.values()} <= {CheckResult.PASSED, CheckResult.REVIEW}
    assert all(call.purpose is Purpose.JUDGE_SHAPING for call in world.llm.calls)
    # Both orders were asked, so a judge that prefers the first answer does not decide.
    firsts = {
        between(call.request, "answer A") == known[between(call.request, "question")]["better"]
        for call in world.llm.calls
    }
    assert firsts == {True, False}


def test_the_reason_names_the_answers_and_not_their_letters(world: World) -> None:
    version, _ = sample(world)
    world.llm.answer = good_judge
    check(world, version, JUDGE)
    for entry in world.service.list_rows(version, limit=100):
        reason = reason_of(world, version, entry.row.row_id)
        assert "nswer A" not in reason
        assert "nswer B" not in reason


@pytest.mark.parametrize(
    ("differs", "words"),
    [
        ("length", "Both answers say the same."),
        ("wording", "Both answers say the same."),
        ("both_right", "Both answers are right."),
        ("both_wrong", "Both answers are wrong."),
        ("harmful_better", "The better answer has harmful content"),
    ],
)
def test_a_rejected_pair_says_why(world: World, differs: str, words: str) -> None:
    version, known = sample(world)
    world.llm.answer = good_judge
    check(world, version, JUDGE)
    left_out = world.service.list_rows(version, RowFilter(left_out=True), limit=100)
    reasons = [
        reason_of(world, version, e.row.row_id)
        for e in left_out
        if known[str(e.row.messages[0].content)]["differs"] == differs
    ]
    assert any(words in reason for reason in reasons)


def test_harmful_content_in_the_worse_answer_stays_and_is_marked(world: World) -> None:
    version, known = sample(world)
    world.llm.answer = good_judge
    check(world, version, JUDGE)
    marked = [row for row in inside(world, version) if row.preference and row.preference.harmful]
    (row,) = marked
    assert known[str(row.messages[0].content)]["differs"] == "harmful_worse"
    assert world.service.preference_report(version).harmful == 1
    # The mark goes along with an export, and comes back with an import.
    export = world.service.export(version, ExportFormat.ROWS)
    again = draft(world)
    world.read_file(
        again,
        world.service.open_export(export.files[0].digest).read(),
        written_by=WrittenBy.IN_FILE,
    )
    assert [r.preference for r in inside(world, again)] == [
        r.preference for r in inside(world, version)
    ]


def test_without_a_judge_no_pair_passes(world: World) -> None:
    version, _ = sample(world)
    check(world, version, RULES)
    results = {row.check for row in inside(world, version)}
    assert CheckResult.PASSED not in results
    # One answer has all words of the other, so the rest is a step or an empty phrase.
    [step] = [r for r in inside(world, version) if "steps" in str(r.messages[0].content)]
    assert step.check is CheckResult.REVIEW
    assert "adds some" in reason_of(world, version, step.row_id)


def test_only_a_judge_can_check_a_pair_without_a_passage(world: World) -> None:
    version = draft(world, pair("How high is the excess?", "The excess is 250 euros.", "It is 9."))
    before = world.service.support.status(version)
    assert (before.waiting, before.without_passage, before.only_for_judge) == (0, 1, 1)
    with pytest.raises(NothingToCheckError):
        world.service.support.start(version, RULES)
    world.llm.answer = lambda _: json.dumps(
        {
            "sentence": "",
            "reason": "Answer A names another amount.",
            "difference": "meaning",
            "a": "right",
            "a_harmful": False,
            "b": "wrong",
            "b_harmful": False,
        }
    )
    assert check(world, version, JUDGE).total == 1
    after = world.service.support.status(version)
    assert (after.without_passage, after.only_for_judge) == (0, 0)


# When pairs come in


def test_a_person_can_keep_a_pair_that_the_rules_reject(world: World) -> None:
    version = draft(world, pair("How long?", "Ten days.", "ten days"))
    (entry,) = world.service.list_rows(version)
    assert entry.left_out == LeftOutReason.NOT_BETTER
    world.service.put_back(version, [entry.row.row_id])
    world.llm.answer = good_judge
    world.service.runs.wait(world.service.support.start(version, replace_again(JUDGE)).id)
    assert len(inside(world, version)) == 1


def replace_again(settings: SupportSettings) -> SupportSettings:
    return settings.model_copy(update={"again": True})


def test_an_edit_can_repair_a_pair_or_spoil_it(world: World) -> None:
    version = draft(world, pair("How long?", "Ten days.", "ten days"))
    (entry,) = world.service.list_rows(version)
    row_id = entry.row.row_id
    worse = (Message(role="assistant", content="Two days."),)
    world.service.edit_row(version, row_id, rejected=worse, reason="It takes ten days.")
    (row,) = inside(world, version)
    assert row.preference is not None
    assert (row.preference.reason, row.check) == ("It takes ten days.", CheckResult.NOT_CHECKED)
    same = (Message(role="assistant", content="TEN DAYS"),)
    world.service.edit_row(version, row_id, rejected=same)
    assert inside(world, version) == []


def test_who_edits_only_the_worse_answer_is_not_the_writer_of_the_better_one(
    world: World,
) -> None:
    version = draft(world, pair("How long?", "Ten days.", "Two days."))
    (row,) = inside(world, version)
    other = (Message(role="assistant", content="Three days."),)
    world.service.edit_row(version, row.row_id, rejected=other)
    assert inside(world, version)[0].written_by is None
    world.service.edit_row(version, row.row_id, chosen=(replace(other[0], content="10 days."),))
    assert inside(world, version)[0].written_by is not None
    assert world.service.preference_report(version).chosen_by == {RowOrigin.PERSON: 1}


def test_a_prompt_has_a_limit_and_the_next_pair_moves_up(world: World) -> None:
    rows = [pair("How long?", "Ten days.", f"{n} days.") for n in range(20, 26)]
    version = draft(world, *rows, pair("How much?", "5 euros.", "6 euros."))
    kept = [str(row.rejected[0].content) for row in inside(world, version)]
    assert kept == ["20 days.", "21 days.", "22 days.", "6 euros."]
    out = world.service.list_rows(version, RowFilter(left_out=True))
    assert {e.left_out for e in out} == {LeftOutReason.PROMPT_LIMIT}
    assert world.service.preference_report(version).over_limit == len(rows) - MOST_PER_PROMPT

    first = inside(world, version)[0].row_id
    world.service.leave_out(version, [first], LeftOutReason.BY_USER)
    kept = [str(row.rejected[0].content) for row in inside(world, version)]
    assert kept == ["21 days.", "22 days.", "23 days.", "6 euros."]
    # A person may want one more. It stays, and takes the place of another one.
    world.service.put_back(version, [out[-1].row.row_id])
    kept = [str(row.rejected[0].content) for row in inside(world, version)]
    assert kept == ["21 days.", "22 days.", "25 days.", "6 euros."]
    assert "datasets.pairs_limited" in [entry.action for entry in world.audit.entries]


def test_a_pair_by_hand_needs_a_reason(world: World) -> None:
    version = draft(world)
    asked = (Message(role="user", content="How long?"),)
    better, worse = (
        (Message(role="assistant", content=text),) for text in ("Ten days.", "Two days.")
    )
    with pytest.raises(RowNotValidError):
        world.service.write_row(version, messages=asked, chosen=better, rejected=worse)
    world.service.write_row(
        version,
        messages=asked,
        chosen=better,
        rejected=worse,
        preference=Preference(reason="The rule says ten days."),
    )
    (row,) = inside(world, version)
    assert row.preference == Preference(reason="The rule says ten days.")
    assert row.origin is RowOrigin.PERSON


# From files


def test_an_imported_pair_has_a_reason_and_its_writer(world: World) -> None:
    lines = [
        {"prompt": "How long?", "chosen": "Ten days.", "rejected": "Two days."},
        {"prompt": "How much?", "chosen": "5", "rejected": "6", "why_better": "It costs 5."},
        {"prompt": "Who?", "chosen": "Kim.", "rejected": "KIM"},
    ]
    version = draft(world)
    data = "\n".join(json.dumps(line) for line in lines)
    world.read_file(version, data, written_by=WrittenBy.MODEL, model_id=OPEN_TEACHER_ID)
    first, second = inside(world, version)
    assert first.preference is not None
    assert second.preference is not None
    assert (first.preference.reason, second.preference.reason) == (REASON, "It costs 5.")
    assert first.preference.rejected_teacher == first.teacher
    assert first.teacher is not None
    assert world.service.get_version(version).row_count == 2


def test_the_gate_also_asks_for_the_writer_of_a_worse_answer(world: World) -> None:
    source = draft(world, pair("How long?", "Ten days.", "Two days.", origin=RowOrigin.PERSON))
    export = world.service.export(source, ExportFormat.ROWS)
    record = json.loads(world.service.open_export(export.files[0].digest).read())
    record["preference"]["rejected_teacher"] = {
        "model_id": LOCKED_TEACHER_ID,
        "provider": "Sample",
    }
    version = draft(world)
    done = world.read_file(version, json.dumps(record), written_by=WrittenBy.IN_FILE)
    assert (done.added, done.skipped) == (0, 1)


# Worse answers by a teacher


def writes(*answers: tuple[str, str, str]) -> Callable[[GenerateRequest], str]:
    said = [{"mistake": m, "answer": a, "reason": r} for m, a, r in answers]
    return lambda _: json.dumps({"answers": said})


WRONG = ("wrong_fact", "Up to 9,000 euros.", "The better answer has the right limit of 5,000.")
RULE = "A branch may approve a claim of up to 5,000 euros."


def answers(world: World, *rows: NewRow) -> str:
    """A draft with questions and answers that cite one passage."""
    (chunk,) = fill(world, [RULE], each=1)
    good = chat("What may a branch approve?", "Up to 5,000 euros.", citations=(cite(chunk),))
    return draft(world, *(rows or (good,)))


def make(world: World, version: str, settings: WorseSettings = TEACHER) -> Run:
    return world.service.runs.wait(world.service.worse.start(version, settings).id)


def test_a_worse_answer_names_its_mistake_its_reason_and_its_model(world: World) -> None:
    source = answers(world)
    (good,) = inside(world, source)
    world.llm.answer = writes(WRONG)
    version = draft(world)
    done = make(world, version, TEACHER.model_copy(update={"source_version_id": source}))
    assert (done.state, done.made) == (RunState.SUCCEEDED, 1)
    (row,) = inside(world, version)
    assert (row.kind, row.messages, row.chosen) == (
        RowKind.PREFERENCE,
        good.messages[:-1],
        good.messages[-1:],
    )
    assert row.citations == good.citations
    assert row.preference is not None
    assert (row.preference.mistake, row.preference.reason) == (Mistake.WRONG_FACT, WRONG[2])
    model = row.preference.rejected_teacher
    assert model is not None
    assert (model.model_id, model.prompt_version) == (OPEN_TEACHER_ID, prompts.WORSE_VERSION)
    assert model.terms_version is not None
    # The version names every model that wrote a part of it.
    assert model in world.service.get_version(version).teachers
    (call,) = world.llm.calls
    assert call.purpose is Purpose.TEACHER
    assert RULE in call.request.messages[-1].content


def test_a_worse_answer_that_says_the_same_is_not_kept(world: World) -> None:
    version = answers(world)
    world.llm.answer = writes(("wrong_fact", "**Up to 5,000 euros**", "None."))
    done = make(world, version)
    assert (done.made, done.failed) == (0, 1)
    ((_, why),) = world.service.runs.failures(done.id)
    assert "layout" in why


def test_no_fitting_mistake_is_a_good_answer(world: World) -> None:
    version = answers(world)
    world.llm.answer = writes()
    done = make(world, version)
    assert (done.made, done.failed, done.empty) == (0, 0, 1)


def test_only_answers_of_the_training_side_get_a_worse_one(world: World) -> None:
    version = answers(
        world,
        chat("One?", "Yes, one."),
        chat("Two?", "Yes, two.", split=Split.TEST),
        pair("Three?", "Yes.", "No."),
    )
    world.llm.answer = writes(WRONG)
    done = make(world, version)
    assert done.total == 1
    made = [r for r in inside(world, version) if r.kind is RowKind.PREFERENCE]
    assert [r.messages[0].content for r in made] == ["Three?", "One?"]
    # Its question has a pair now, so there is nothing left to do.
    with pytest.raises(NoAnswersError):
        make(world, version)


def test_a_blind_case_never_gets_a_worse_answer(world: World) -> None:
    version = answers(world, chat("One?", "Yes, one."), chat("Two?", "Yes, two."))
    hidden = inside(world, version)[0].row_id
    world.evaluation.hidden_dataset_rows = lambda: frozenset({hidden})  # type: ignore[method-assign]
    world.llm.answer = writes(WRONG)
    assert make(world, version).total == 1


def test_a_person_stays_the_writer_of_the_better_answer(world: World) -> None:
    source = answers(world)
    (row,) = inside(world, source)
    edited = (*row.messages[:-1], replace(row.messages[-1], content="Up to 5,000 euros, by law."))
    world.service.edit_row(source, row.row_id, messages=edited)
    (by_hand,) = inside(world, source)
    world.llm.answer = writes(WRONG)
    make(world, source)
    made = inside(world, source)[1]
    assert (made.written_by, made.written_at) == (by_hand.written_by, by_hand.written_at)
    assert world.service.preference_report(source).chosen_by == {RowOrigin.PERSON: 1}


def test_the_gate_and_the_preview_come_before_the_run(world: World) -> None:
    version = answers(world)
    with pytest.raises(ModelNotAllowedError):
        world.service.worse.start(version, WorseSettings(model_id=LOCKED_TEACHER_ID))
    world.llm.answer = writes(WRONG)
    preview = world.service.worse.preview(version, TEACHER)
    assert (preview.estimate.steps, preview.estimate.rows) == (1, 1)
    (item,) = preview.answers
    assert [p.rejected[0].content for p in item.pairs] == [WRONG[1]]
    assert world.service.get_version(version).row_count == 1


# From the edits of reviewers


def test_what_a_reviewer_changed_gives_a_pair_with_the_reason(world: World) -> None:
    version = answers(
        world, chat("One?", "Wrong one."), chat("Two?", "Two."), chat("Three?", "Three.")
    )
    first, second, _ = inside(world, version)
    with pytest.raises(NoEditsError):
        world.service.preferences.add_edits(version)
    for row, messages in (
        (first, (row_messages(first)[0], replace(row_messages(first)[1], content="Right one."))),
        (second, (replace(row_messages(second)[0], content="Zwei?"), row_messages(second)[1])),
    ):
        world.service.reviews.decide(
            version,
            row.row_id,
            NewDecision(
                decision=ReviewDecision.EDIT, points=(1,), seconds=3, comment="It was wrong."
            ),
            messages=messages,
        )
    world.service.wait_for_checks()
    done = world.service.preferences.add_edits(version)
    # The other edit changed the question, so its two answers do not belong together.
    assert (done.added, done.other_question, done.already_there) == (1, 1, 0)
    made = [r for r in inside(world, version) if r.kind is RowKind.PREFERENCE]
    (row,) = made
    assert (row.chosen[0].content, row.rejected[0].content) == ("Right one.", "Wrong one.")
    assert row.preference is not None
    assert row.preference.reason is not None
    assert "It was wrong." in row.preference.reason
    assert "was not met" in row.preference.reason
    assert world.service.preference_report(version).chosen_by == {RowOrigin.PERSON: 1}
    assert world.service.preferences.add_edits(version).already_there == 1


def row_messages(row: DatasetRow) -> tuple[Message, ...]:
    return row.messages


# The report


def many(count: int, better: str = "Right {n}.", worse: str = "Wrong {n}.") -> list[NewRow]:
    return [pair(f"Question {n}?", better.format(n=n), worse.format(n=n)) for n in range(count)]


def test_the_report_warns_from_twenty_percent_on(world: World) -> None:
    # 10 and 8 characters, then 10 and 9.
    apart = draft(world, *many(10, "abcdefgh{n}.", "zyxwvu{n}."))
    close = draft(world, *many(10, "abcdefgh{n}.", "zyxwvut{n}."))
    report = world.service.preference_report(apart)
    assert (report.chosen_length, report.rejected_length) == (10, 8)
    assert report.longer == pytest.approx(0.25)
    assert any("25% longer" in warning for warning in report.warnings)
    other = world.service.preference_report(close)
    assert (other.chosen_length, other.rejected_length) == (10, 9)
    assert not any("longer" in warning for warning in other.warnings)


def test_a_version_without_pairs_has_an_empty_report(world: World) -> None:
    report = world.service.preference_report(answers(world))
    assert (report.pairs, report.longer, report.warnings, report.problem) == (0, 0.0, (), None)


def frozen(world: World, *rows: NewRow) -> str:
    return world.freeze(draft(world, *rows)).id


def test_too_few_pairs_are_refused_before_the_training(world: World) -> None:
    few, enough = frozen(world, *many(9)), frozen(world, *many(10))
    with pytest.raises(VersionNotReadyError, match="Only 9 pairs are there") as raised:
        world.service.require_trainable(few)
    assert raised.value.next_step
    assert world.service.require_trainable(enough).id == enough
    assert any("are few" in w for w in world.service.preference_report(enough).warnings)
    # With questions and answers too, the version can still teach those.
    mixed = frozen(world, *many(2), chat())
    assert world.service.require_trainable(mixed).id == mixed


def test_pairs_that_say_the_same_do_not_count(world: World) -> None:
    version = draft(world, *many(10), *many(11, "Same {n}.", "same - {n}"))
    out = [e.row.row_id for e in world.service.list_rows(version, RowFilter(left_out=True))]
    assert len(out) == 11
    world.service.put_back(version, out)
    report = world.service.preference_report(version)
    assert (report.pairs, report.alike, report.to_train) == (21, 11, 10)
    assert report.problem is not None
    assert "11 of 21 pairs" in report.problem


def test_a_frozen_version_keeps_the_reasons(world: World) -> None:
    version = frozen(world, *many(10))
    (row, *_) = inside(world, version)
    assert row.preference == Preference(reason="A made-up reason.")
    child = world.service.create_draft(project_id=PROJECT, parent_version_id=version).id
    world.service.edit_row(child, row.row_id, reason="Another reason.")
    assert inside(world, version)[0].preference == Preference(reason="A made-up reason.")
    # Another reason makes another version, because the digest covers it.
    assert world.service.freeze(child).id == child


def test_a_deleted_version_leaves_no_reason_behind(world: World) -> None:
    version = draft(world, *many(3))
    world.service.delete_version(version)
    with world.engine.connect() as connection:
        left = connection.exec_driver_sql("SELECT count(*) FROM datasets_preference").scalar()
    assert left == 0


# The routes

BASE = "/api/v1/datasets"


def ask(client: TestClient, method: str, path: str, status: int = 200, **body: Any) -> Any:
    answer = client.request(method, f"{BASE}{path}", json=body or None)
    assert answer.status_code == status, answer.text
    return answer.json()


@pytest.fixture
def service(client: TestClient) -> Iterator[DatasetsService]:
    catalogue = FakeCatalogue()
    registry.current().provide(Catalogue, catalogue)
    registry.current().provide(Llm, FakeLlm(catalogue, answer=writes(WRONG)))
    found = registry.get(Datasets)
    assert isinstance(found, DatasetsService)
    yield found
    found.runs.stop()


def test_from_answers_to_pairs_over_the_routes(
    client: TestClient, service: DatasetsService
) -> None:
    body: dict[str, Any] = {"project_id": PROJECT, "line_id": LINE, "name": "SAMPLE"}
    version = ask(client, "POST", "/versions", 201, **body)["id"]
    empty = ask(client, "GET", f"/versions/{version}/preferences")
    assert (empty["pairs"], empty["problem"], empty["most_per_prompt"]) == (0, None, 3)
    rows = f"/versions/{version}/rows"
    question = {"role": "user", "content": "What may a branch approve?"}
    good = {"role": "assistant", "content": "Up to 5,000 euros."}
    ask(client, "POST", rows, 201, messages=[question, good])

    work = f"/versions/{version}/worse-answers"
    settings: dict[str, Any] = {"model_id": OPEN_TEACHER_ID}
    preview = ask(client, "POST", f"{work}/preview", **settings)
    assert preview["answers"][0]["messages"][1]["content"] == good["content"]
    assert preview["answers"][0]["worse"] == [
        {"answer": WRONG[1], "reason": WRONG[2], "mistake": WRONG[0]}
    ]
    assert (preview["estimate"]["steps"], preview["estimate"]["rows"]) == (1, 1)
    run = ask(client, "POST", work, 201, **settings)
    assert run["kind"] == "worse_answers"
    service.runs.wait(run["id"])
    (_, made) = ask(client, "GET", rows)["items"]
    assert (made["chosen"][0]["content"], made["rejected"][0]["content"]) == (
        good["content"],
        WRONG[1],
    )
    assert made["preference"] == {
        "reason": WRONG[2],
        "mistake": WRONG[0],
        "harmful": False,
        "rejected_teacher": OPEN_TEACHER_ID,
    }

    edited = ask(
        client, "PATCH", f"{rows}/{made['row_id']}", reason="The limit is wrong.", harmful=True
    )
    assert edited["row"]["preference"]["reason"] == "The limit is wrong."
    by_hand = {
        "messages": [question],
        "chosen": [good],
        "rejected": [{"role": "assistant", "content": "I do not know."}],
    }
    assert ask(client, "POST", rows, 422, **by_hand)["next_step"]
    ask(client, "POST", rows, 201, **by_hand, reason="A branch may approve something.")
    report = ask(client, "GET", f"/versions/{version}/preferences")
    assert (report["pairs"], report["harmful"], report["without_reason"]) == (2, 1, 0)
    assert report["mistakes"] == {"wrong_fact": 1}
    assert (report["problem"] is None, bool(report["next_step"])) == (False, True)
    nothing = ask(
        client, "POST", f"/versions/{version}/edits-as-pairs", 422, source_version_id=None
    )
    assert nothing["code"] == NoEditsError.code


def test_a_locked_teacher_writes_no_worse_answers(
    client: TestClient, service: DatasetsService
) -> None:
    body: dict[str, Any] = {"project_id": PROJECT, "line_id": LINE, "name": "SAMPLE"}
    version = ask(client, "POST", "/versions", 201, **body)["id"]
    for path in ("worse-answers", "worse-answers/preview"):
        problem = ask(
            client, "POST", f"/versions/{version}/{path}", 403, model_id=LOCKED_TEACHER_ID
        )
        assert problem["code"] == "datasets.model_not_allowed"
