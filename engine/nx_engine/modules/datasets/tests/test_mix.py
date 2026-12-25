"""Thin categories, questions without an answer in the documents, and refusals (DAT-4, DAT-5)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    ExportFormat,
    NewRow,
    RowOrigin,
    RowPurpose,
    Split,
    VersionNotReadyError,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.modules.datasets.fill import (
    MadeUpSettings,
    NothingToFillError,
    Target,
    UnansweredSettings,
    share_out,
    wording,
)
from nx_engine.modules.datasets.lookup import CLOSEST, decide_answered
from nx_engine.modules.datasets.mix import (
    CategoryMix,
    CategoryState,
    MixSettings,
    NoReasonError,
    RefusalTopic,
    room,
)
from nx_engine.modules.datasets.prompts import Answered
from nx_engine.modules.datasets.refusals import RefusalSettings
from nx_engine.modules.datasets.review import NewDecision, ReviewDecision
from nx_engine.modules.datasets.runs import Run, RunState
from nx_engine.modules.datasets.service import (
    LeftOutReason,
    ModelNotAllowedError,
    RowFilter,
)
from nx_engine.modules.datasets.split_service import SplitNotPossibleError
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite
from sqlalchemy import event, text

SAMPLE = json.loads(
    (Path(__file__).parents[5] / "fixtures/datasets/categories.json").read_text(encoding="utf-8")
)
THIN, EMPTY = "Business travel", "Data protection"
JUDGE = SupportSettings(model_id=OPEN_STUDENT_ID)
MADE_UP = MadeUpSettings(model_id=OPEN_TEACHER_ID)
ASK = UnansweredSettings(model_id=OPEN_TEACHER_ID, count=4)


def company(world: World, passages: Sequence[dict[str, str]] = SAMPLE["passages"]) -> list[Chunk]:
    """The made-up documents of `fixtures/`."""
    documents = list(dict.fromkeys(p["document"] for p in passages))
    chunks = [
        make_chunk(
            p["text"],
            id=p["id"],
            project_id=PROJECT,
            document_id=f"document-{documents.index(p['document'])}",
            document_name=p["document"],
            ordinal=index,
            category_id=p["category"].lower().replace(" ", "-"),
            category_name=p["category"],
            language="en",
        )
        for index, p in enumerate(passages)
    ]
    world.curation = FakeCuration(chunks)
    return chunks


def real(chunk: Chunk, number: int = 0, **changes: Any) -> NewRow:
    question = f"What does rule {chunk.id} say, number {number}?"
    return chat(
        question, chunk.text, category=chunk.category_name, citations=(cite(chunk),), **changes
    )


def draft(world: World, *rows: NewRow, settings: MixSettings | None = None) -> str:
    world.service.runs.waits = (0.0,)
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="SAMPLE").id
    if rows:
        world.service.add_rows(version, rows)
    if settings is not None:
        world.service.mixes.set_plan(version, settings)
    return version


def wait(world: World, run: Run | None) -> Run:
    assert run is not None
    done = world.service.runs.wait(run.id)
    assert done.state is RunState.SUCCEEDED, done.reason
    return done


def inside(world: World, version: str, purpose: RowPurpose | None = None) -> list[DatasetRow]:
    rows = world.service.iter_rows(version)
    return [row for row in rows if purpose is None or row.purpose is purpose]


def between(request: GenerateRequest, name: str) -> str:
    text = request.messages[-1].content
    return text.split(f"[{name} ", 1)[1].split("]\n", 1)[1].split(f"\n[end of {name} ")[0]


def category(world: World, version: str, name: str) -> CategoryMix:
    return next(c for c in world.service.mixes.mix(version).categories if c.name == name)


def writes_pairs() -> Callable[[GenerateRequest], str]:
    """A teacher that writes as many new pairs as it is asked for."""
    count = 0

    def answer(request: GenerateRequest) -> str:
        nonlocal count
        wanted = int(request.messages[-1].content.split("Write up to ")[1].split()[0])
        text = between(request, "passage")
        pairs = []
        for _ in range(wanted):
            count += 1
            pairs.append({"question": f"Case {count}: what applies?", "answer": text})
        return json.dumps({"pairs": pairs})

    return answer


# What a version should have


def test_the_view_says_what_each_category_misses(world: World) -> None:
    chunks = company(world)
    version = draft(
        world,
        *(real(c) for c in chunks),
        settings=MixSettings(goal=2, goals=SAMPLE["goals"]),
    )
    found = {c.name: c for c in world.service.mixes.mix(version).categories}
    assert set(found) == {c.category_name for c in chunks} | {EMPTY}
    water = found["Water damage"]
    assert (water.documents, water.passages, water.rows, water.missing) == (2, 7, 7, 0)
    assert water.state is CategoryState.ENOUGH
    travel = found[THIN]
    assert (travel.documents, travel.rows, travel.goal, travel.missing) == (1, 2, 12, 10)
    assert travel.state is CategoryState.SHORT
    assert found[EMPTY].state is CategoryState.NO_DOCUMENTS


def test_the_plan_belongs_to_the_line_and_each_change_is_a_new_version(world: World) -> None:
    company(world)
    version = draft(world)
    first = world.service.mixes.mix(version).plan
    assert (first.version, first.created_by, first.created_at) == (1, "The app", None)
    settings = MixSettings(goal=7)
    assert world.service.mixes.set_plan(version, settings).version == 2
    assert world.service.mixes.set_plan(version, settings).version == 2
    other = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Another").id
    assert world.service.mixes.mix(other).plan.settings == settings
    assert [e.action for e in world.audit.entries].count("datasets.mix_changed") == 1


@pytest.mark.parametrize(
    "wrong",
    [
        {"goals": {" ": 3}},
        {"goals": {"Travel": -1}},
        {"refusals": [{"topic": "Taxes", "answer": " "}]},
        {"refusals": [{"topic": "Taxes", "answer": "No."}, {"topic": "taxes", "answer": "No."}]},
        {"most_refusals": 101},
    ],
)
def test_a_plan_that_makes_no_sense_is_refused(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        MixSettings.model_validate(wrong)


# Made-up rows


def test_made_up_rows_fill_a_category_up_to_its_goal(world: World) -> None:
    chunks = company(world)
    version = draft(
        world, *(real(c) for c in chunks), settings=MixSettings(goal=1, goals={THIN: 12})
    )
    world.llm.answer = writes_pairs()
    done = wait(world, world.service.made_up.start(version, MADE_UP))
    assert done.made == 10
    made_up = [row for row in inside(world, version) if row.synthetic]
    assert len(made_up) == 10
    for row in made_up:
        assert row.category == THIN
        assert row.citations[0].chunk_id in {c.id for c in chunks if c.category_name == THIN}
        assert row.teacher is not None
        assert row.teacher.model_id == OPEN_TEACHER_ID
        assert row.teacher.prompt_version == "made-up-1"
        assert row.check is CheckResult.NOT_CHECKED
    assert {call.purpose for call in world.llm.calls} == {Purpose.TEACHER}
    found = category(world, version, THIN)
    assert (found.rows, found.made_up, found.state) == (12, 10, CategoryState.ENOUGH)
    with pytest.raises(NothingToFillError):
        world.service.made_up.start(version, MADE_UP)


def test_the_mark_of_a_made_up_row_is_everywhere_and_stays(world: World) -> None:
    chunks = company(world)
    version = draft(world, real(chunks[0]), settings=MixSettings(goal=1, goals={THIN: 1}))
    world.llm.answer = writes_pairs()
    wait(
        world,
        world.service.made_up.start(version, MADE_UP.model_copy(update={"categories": (THIN,)})),
    )
    (row,) = [row for row in inside(world, version) if row.synthetic]
    # An edit does not make it real.
    world.service.edit_row(version, row.row_id, category="Burglary")
    # The table and its filter
    (entry,) = world.service.list_rows(version, RowFilter(synthetic=True))
    assert entry.row.synthetic
    # The trail
    written = world.service.trails.details(version, row.row_id).written
    assert written.startswith("Made up by the model")
    # Every export: in the row where the format has a field, and in the description always.
    export = world.service.export(version, ExportFormat.ROWS)
    assert export.description["synthetic_rows"] == {"train.jsonl": [2]}
    with world.service.open_export(export.files[0].digest) as file:
        assert [json.loads(line)["synthetic"] for line in file] == [False, True]
    openai = world.service.export(version, ExportFormat.CHAT)
    assert openai.description["synthetic_rows"] == {"train.jsonl": [2]}
    # And the next version
    frozen = world.freeze(version)
    after = world.service.create_draft(project_id=PROJECT, parent_version_id=frozen.id)
    assert after.synthetic_count == 1


def test_a_category_without_a_document_gets_nothing(world: World) -> None:
    company(world)
    version = draft(world, settings=MixSettings(goal=0, goals={EMPTY: 10}))
    world.llm.answer = writes_pairs()
    with pytest.raises(NothingToFillError) as error:
        world.service.made_up.start(version, MADE_UP)
    assert f"“{EMPTY}”: there is no document" in error.value.detail
    assert "Add documents" in error.value.next_step
    assert not world.llm.calls
    # Beside a category that can be filled, it is only named.
    world.service.mixes.set_plan(version, MixSettings(goal=0, goals={EMPTY: 10, THIN: 3}))
    preview = world.service.made_up.preview(version, MADE_UP)
    assert any(EMPTY in warning for warning in preview.warnings)
    assert {p.chunk.category_name for p in preview.passages} == {THIN}
    assert world.service.get_version(version).row_count == 0


def test_few_passages_cannot_reach_a_high_goal(world: World) -> None:
    company(world)
    version = draft(world, settings=MixSettings(goal=0, goals={THIN: 100}))
    world.llm.answer = writes_pairs()
    preview = world.service.made_up.preview(version, MADE_UP)
    (warning,) = [w for w in preview.warnings if THIN in w]
    assert "2 passages can give 20 more at most" in warning
    assert wait(world, world.service.made_up.start(version, MADE_UP)).made == 20
    assert world.service.mixes.mix(version).counts.made_up == 20


def test_the_teacher_sees_what_was_asked_before_and_nothing_comes_twice(world: World) -> None:
    chunks = company(world)
    first = next(c for c in chunks if c.category_name == THIN)
    version = draft(world, real(first), settings=MixSettings(goal=0, goals={THIN: 3}))
    question = inside(world, version)[0].messages[0].content
    said = json.dumps({"pairs": [{"question": f" {question} ", "answer": "Yes."}]})
    world.llm.answer = lambda _: said
    done = wait(world, world.service.made_up.start(version, MADE_UP))
    asked = [m for call in world.llm.calls for m in [call.request.messages[-1].content]]
    assert any(f"- {question}" in text for text in asked)
    assert (done.made, world.service.get_version(version).row_count) == (0, 1)


def test_the_gate_comes_before_a_run(world: World) -> None:
    company(world)
    version = draft(world, settings=MixSettings(goals={THIN: 3}))
    for start in (
        lambda: world.service.made_up.start(version, MadeUpSettings(model_id=LOCKED_TEACHER_ID)),
        lambda: world.service.unanswered.start(
            version, UnansweredSettings(model_id=LOCKED_TEACHER_ID)
        ),
        lambda: world.service.refusals.start(version, RefusalSettings(model_id=LOCKED_TEACHER_ID)),
    ):
        with pytest.raises(ModelNotAllowedError):
            start()
    assert not world.llm.calls


def test_rows_are_shared_out_over_all_passages() -> None:
    targets = share_out(12, [("a", 10), ("b", 10), ("c", 1)], 5)
    given = Counter[str]()
    for target in targets:
        assert 1 <= target.count <= 5
        given[target.chunk_id] += target.count
    assert (sum(given.values()), given["c"]) == (12, 1)
    assert min(given["a"], given["b"]) >= 5
    assert sum(t.count for t in share_out(100, [("a", 7), ("b", 0)], 5)) == 7
    assert share_out(3, [], 5) == []
    target = Target(chunk_id="with\na line", count=3, round=2)
    assert Target.from_text(target.to_text()) == target


# How many are made up


def test_a_share_above_the_limit_gives_a_warning(world: World) -> None:
    chunks = company(world)
    rows = [real(c) for c in chunks[:4]] + [real(c, synthetic=True) for c in chunks[4:8]]
    version = draft(world, *rows)
    assert not any("made up" in w for w in world.service.mixes.mix(version).warnings)
    world.service.add_rows(version, [real(chunks[8], synthetic=True)])
    warnings = world.service.mixes.mix(version).warnings
    assert any("56% of the rows are made up" in w and "at most 50%" in w for w in warnings)
    world.service.mixes.set_plan(version, MixSettings(most_made_up=60))
    assert not any("made up" in w for w in world.service.mixes.mix(version).warnings)


def test_real_documents_push_made_up_rows_out_first(world: World) -> None:
    chunks = company(world, SAMPLE["passages"][:10])
    burglary = [c for c in chunks if c.category_name == "Burglary"]
    settings = MixSettings(goal=4)
    rows = [real(burglary[0])] + [real(burglary[0], n, synthetic=True) for n in range(1, 4)]
    version = draft(world, *rows, settings=settings)
    assert category(world, version, "Burglary").state is CategoryState.ENOUGH
    accepted, passed = (row.row_id for row in inside(world, version)[1:3])
    # A person trusts the first made-up row. It goes last.
    world.service.reviews.decide(
        version,
        accepted,
        NewDecision(decision=ReviewDecision.ACCEPT, seconds=1.0),
    )

    # A new document comes in.
    new = make_chunk(
        "SAMPLE: A lost key is not a burglary.",
        id="new",
        project_id=PROJECT,
        document_id="document-new",
        document_name="SAMPLE new.pdf",
        category_id="burglary",
        category_name="Burglary",
    )
    world.curation = FakeCuration([*chunks, new])
    (warning,) = [w for w in world.service.mixes.mix(version).warnings if "Burglary" in w]
    assert "1 document that no row comes from" in warning
    assert "take made-up rows out first" in warning

    world.service.add_rows(version, [real(new, n) for n in range(2)])
    found = category(world, version, "Burglary")
    assert (found.rows, found.spare, found.state) == (6, 2, CategoryState.TOO_MANY_MADE_UP)
    assert not any("no row comes from" in w for w in world.service.mixes.mix(version).warnings)
    assert world.service.mixes.take_out(version, category="Burglary", count=found.spare) == 2
    left = [row for row in inside(world, version) if row.synthetic]
    assert [row.row_id for row in left] == [accepted]
    assert passed not in {row.row_id for row in left}
    # Nothing is lost.
    out = world.service.list_rows(version, RowFilter(left_out=True))
    assert {entry.left_out for entry in out} == {LeftOutReason.BY_USER}


# Made-up rows and the test data


def test_made_up_rows_stay_out_of_the_test_data(world: World) -> None:
    chunks = company(world)
    travel = [c for c in chunks if c.category_name == THIN]
    rows = [real(c, n) for c in chunks for n in range(2)]
    rows += [real(c, n, synthetic=True) for c in travel for n in range(10, 14)]
    version = draft(world, *rows)
    for seed in range(12):
        world.service.splits.split(version, seed=seed, start_over=True)
        sides = {row.split for row in inside(world, version) if row.synthetic}
        assert Split.TEST not in sides
        assert world.service.get_version(version).rows_by_split[Split.TEST] > 0
    assert world.service.mixes.mix(version).counts.made_up_in_test == 0


def test_no_row_is_made_up_from_a_test_document(world: World) -> None:
    chunks = company(world)
    travel = [c for c in chunks if c.category_name == THIN]
    version = draft(
        world,
        *(real(c, split=Split.TEST) for c in travel),
        settings=MixSettings(goal=0, goals={THIN: 20}),
    )
    assert category(world, version, THIN).state is CategoryState.NO_TRAINING_DOCUMENTS
    with pytest.raises(NothingToFillError) as error:
        world.service.made_up.start(version, MADE_UP)
    assert "validation or the test side" in error.value.detail


def test_a_made_up_test_row_stops_the_freeze_until_a_person_allows_it(world: World) -> None:
    chunks = company(world)
    version = draft(world, real(chunks[0]), real(chunks[7], synthetic=True, split=Split.TEST))
    with pytest.raises(VersionNotReadyError) as error:
        world.freeze(version)
    assert "1 made-up row is in the test data" in error.value.detail
    with pytest.raises(NoReasonError):
        world.service.mixes.allow_in_test(version, "  ")
    world.service.mixes.allow_in_test(version, "There is no real question yet.")
    world.service.mixes.allow_in_test(version, None)
    with pytest.raises(VersionNotReadyError):
        world.freeze(version)
    world.service.mixes.allow_in_test(version, "There is no real question yet.")
    frozen = world.freeze(version)
    # The reports show both.
    assert (frozen.synthetic_in_test, frozen.synthetic_in_test_reason) == (
        1,
        "There is no real question yet.",
    )
    evidence = {e.label: e for e in world.service._question(frozen).evidence}
    shown = evidence["Made-up rows in the test data"]
    assert "There is no real question yet." in shown.value
    assert not shown.is_ok
    actions = [e.action for e in world.audit.entries]
    assert actions.count("datasets.made_up_test_rows_allowed") == 2
    assert actions.count("datasets.made_up_test_rows_forbidden") == 1


def test_made_up_test_rows_can_be_taken_out_instead(world: World) -> None:
    chunks = company(world)
    version = draft(
        world,
        real(chunks[0]),
        real(chunks[1], synthetic=True),
        real(chunks[7], synthetic=True, split=Split.TEST),
    )
    assert world.service.mixes.take_out(version, only_test=True) == 1
    assert world.freeze(version).synthetic_count == 1


def test_a_split_needs_one_document_without_made_up_rows(world: World) -> None:
    chunks = company(world)
    first = {c.document_id: c for c in reversed(chunks)}.values()
    version = draft(world, *(real(c, synthetic=True) for c in first))
    with pytest.raises(SplitNotPossibleError) as error:
        world.service.splits.split(version)
    assert "Every document has made-up rows" in error.value.detail
    world.service.mixes.allow_in_test(version, "Only to try the app.")
    assert world.service.splits.split(version).rows[Split.TEST] > 0


# Not in the documents


def asks(questions: Sequence[dict[str, Any]]) -> Callable[[GenerateRequest], str]:
    """A teacher that writes the questions of the sample for the passage that it gets."""
    text_of = {p["id"]: p["text"] for p in SAMPLE["passages"]}

    def answer(request: GenerateRequest) -> str:
        text = between(request, "passage")
        found = [q for q in questions if text_of[q["written_for"]] == text]
        return json.dumps(
            {"questions": [{"question": q["question"], "words": q["words"]} for q in found]}
        )

    return answer


def supported(request: GenerateRequest) -> str:
    """What a judge says about an ordinary answer."""
    sentence = between(request, "passage 1").split(". ")[0]
    return json.dumps({"sentence": sentence, "reason": "It says so.", "verdict": "supported"})


def is_ordinary(request: GenerateRequest) -> bool:
    return request.context is not None and request.context.prompt_version == "support-1"


def judge(request: GenerateRequest) -> str:
    """Knows the labels, and finds the answer only in the passages that it gets."""
    if is_ordinary(request):
        return supported(request)
    text_of = {p["id"]: p["text"] for p in SAMPLE["passages"]}
    question = between(request, "question")
    known = next(q for q in SAMPLE["questions"] if q["question"] == question)
    prompt = request.messages[-1].content
    where = known["answered_in"]
    if where is None or text_of[where] not in prompt:
        return json.dumps({"sentence": "", "reason": "Not there.", "verdict": "not_answered"})
    sentence = text_of[where].split(". ")[0]
    return json.dumps({"sentence": sentence, "reason": "It is there.", "verdict": "answered"})


def unanswered(world: World, *, count: int = 100) -> str:
    """A draft with 30 answers and the questions of the sample, not checked yet."""
    chunks = company(world)
    version = draft(
        world,
        *(real(c, n) for c in chunks for n in range(2)),
        settings=MixSettings(most_unanswered=50),
    )
    world.llm.answer = asks(SAMPLE["questions"])
    settings = UnansweredSettings(model_id=OPEN_TEACHER_ID, count=count)
    wait(world, world.service.unanswered.start(version, settings))
    return version


def test_a_question_without_an_answer_names_its_passage_and_its_teacher(world: World) -> None:
    version = unanswered(world)
    rows = inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)
    assert {row.messages[0].content for row in rows} == {q["question"] for q in SAMPLE["questions"]}
    for row in rows:
        assert row.messages[1].content == "The documents do not say this."
        assert len(row.citations) == 1
        assert row.teacher is not None
        assert row.teacher.prompt_version == "unanswered-1"
        # It says something about the documents, and fills no category.
        assert not row.synthetic


def test_a_question_that_another_document_answers_is_removed(world: World) -> None:
    version = unanswered(world)
    with pytest.raises(VersionNotReadyError) as error:
        world.service.freeze(version)
    assert "not checked against the documents" in error.value.detail
    world.llm.answer = judge
    wait(world, world.service.support.start(version, SupportSettings(model_id=OPEN_STUDENT_ID)))
    kept = {row.messages[0].content for row in inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)}
    assert kept == {q["question"] for q in SAMPLE["questions"] if q["answered_in"] is None}
    out = {
        str(entry.row.messages[0].content): entry
        for entry in world.service.list_rows(version, RowFilter(left_out=True), limit=100)
        if entry.row.purpose is RowPurpose.NOT_IN_DOCUMENTS
    }
    for question in SAMPLE["questions"]:
        if question["answered_in"] is None:
            continue
        entry = out[question["question"]]
        assert entry.left_out == LeftOutReason.ANSWERED
        support = world.service.trails.details(version, entry.row.row_id).support
        assert support is not None
        # It says where the answer stands, and where it was looked for.
        assert support.chunk_id == question["answered_in"]
        assert support.looked is not None
        assert (support.looked.passages, support.looked.documents) == (20, 6)
        assert 1 < len(support.looked.closest) <= CLOSEST
        assert support.looked.closest[0].chunk_id == question["written_for"]


def test_all_judge_calls_ask_for_the_right_permission(world: World) -> None:
    version = unanswered(world)
    before = len(world.llm.calls)
    world.llm.answer = judge
    wait(world, world.service.support.start(version, JUDGE))
    purposes = {call.purpose for call in world.llm.calls[before:]}
    assert purposes == {Purpose.JUDGE_SHAPING}


def test_without_a_judge_a_person_decides(world: World) -> None:
    version = unanswered(world)
    wait(world, world.service.support.start(version, SupportSettings()))
    rows = inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)
    assert {row.check for row in rows} == {CheckResult.REVIEW}
    with pytest.raises(VersionNotReadyError) as error:
        world.freeze(version)
    assert "neither a judge nor a person" in error.value.detail
    for row in rows:
        world.service.reviews.decide(
            version, row.row_id, NewDecision(decision=ReviewDecision.ACCEPT, seconds=1.0)
        )
    assert world.freeze(version).rows_by_purpose[RowPurpose.NOT_IN_DOCUMENTS] == len(rows)


def test_a_later_document_with_the_answer_removes_the_question(world: World) -> None:
    version = unanswered(world)
    world.llm.answer = judge
    wait(world, world.service.support.start(version, JUDGE))
    assert world.service.mixes.mix(version).to_look_for_again == 0
    known = {row.row_id for row in inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)}
    before = len(world.llm.calls)

    question = SAMPLE["questions"][1]["question"]
    text = "SAMPLE: In Berlin, the hotel limit is 160 euros a night."
    new = make_chunk(
        text,
        id="new",
        project_id=PROJECT,
        document_id="document-new",
        document_name="SAMPLE new.pdf",
    )
    old = world.curation
    world.curation = FakeCuration([*(old.get_chunk(p["id"]) for p in SAMPLE["passages"]), new])
    assert world.service.mixes.mix(version).to_look_for_again == len(known)

    def reads(request: GenerateRequest) -> str:
        assert not is_ordinary(request)
        there = text in request.messages[-1].content and between(request, "question") == question
        verdict = "answered" if there else "not_answered"
        return json.dumps(
            {"sentence": text if there else "", "reason": "Said so.", "verdict": verdict}
        )

    world.llm.answer = reads
    # The freeze notices it, whatever the page showed.
    with pytest.raises(VersionNotReadyError) as error:
        world.service.freeze(version)
    assert f"{len(known)} rows were not checked against the documents" in error.value.detail
    wait(world, world.service.support.start(version, JUDGE))
    left = {row.messages[0].content for row in inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)}
    assert question not in left
    assert len(left) == len(known) - 1
    # Only questions with another list of closest passages were judged again.
    assert 0 < len(world.llm.calls) - before < len(known)


def test_an_edited_question_is_looked_for_again(world: World) -> None:
    version = unanswered(world)
    world.llm.answer = judge
    wait(world, world.service.support.start(version, JUDGE))
    row = inside(world, version, RowPurpose.NOT_IN_DOCUMENTS)[0]
    said = json.dumps({"sentence": "", "reason": "No.", "verdict": "not_answered"})
    world.llm.answer = lambda _: said
    edited = replace(row.messages[0], content="Which hotel limit applies in Bremen?")
    world.service.edit_row(version, row.row_id, messages=(edited, row.messages[1]))
    assert world.service.support.status(version).waiting == 1
    wait(world, world.service.support.start(version, JUDGE))
    support = world.service.trails.details(version, row.row_id).support
    assert support is not None
    assert support.looked is not None
    assert between(world.llm.calls[-1].request, "question") == edited.content


@pytest.mark.parametrize(
    ("verdict", "has_sentence", "result"),
    [
        (None, False, CheckResult.REVIEW),
        (Answered.ANSWERED, True, CheckResult.FAILED),
        (Answered.PARTLY, True, CheckResult.FAILED),
        (Answered.ANSWERED, False, CheckResult.REVIEW),
        (Answered.NOT_ANSWERED, False, CheckResult.PASSED),
        (Answered.UNCLEAR, False, CheckResult.UNSURE),
    ],
)
def test_what_the_judge_says_decides(
    verdict: Answered | None, has_sentence: bool, result: CheckResult
) -> None:
    found, reason = decide_answered(verdict, has_sentence=has_sentence)
    assert found is result
    assert reason


def test_the_limit_for_unanswered_questions_holds(world: World) -> None:
    chunks = company(world)
    version = draft(world, *(real(c) for c in chunks), settings=MixSettings(most_unanswered=10))
    count = 0

    def many(request: GenerateRequest) -> str:
        nonlocal count
        out = []
        for _ in range(2):
            count += 1
            out.append({"question": f"What about case {count}?", "words": ["case"]})
        return json.dumps({"questions": out})

    world.llm.answer = many
    settings = UnansweredSettings(model_id=OPEN_TEACHER_ID, count=50)
    preview = world.service.unanswered.preview(version, settings)
    assert any("Only 2 questions" in warning for warning in preview.warnings)
    wait(world, world.service.unanswered.start(version, settings))
    assert world.service.mixes.mix(version).counts.unanswered == 2
    with pytest.raises(NothingToFillError):
        world.service.unanswered.start(version, settings)


def test_the_words_for_a_missing_answer_are_the_users_or_fit_the_language() -> None:
    assert wording((), "de-AT", "Was?") == "Dazu steht in den Dokumenten nichts."
    assert (
        wording((), "sv", "Vad?") == wording((), None, "Vad?") == "The documents do not say this."
    )
    chosen = ("I do not know.", "That is not in our rules.")
    assert wording(chosen, "de", "Was?") == wording(chosen, "de", "Was?")
    assert {wording(chosen, "en", f"What about {n}?") for n in range(30)} == set(chosen)


# Refusals

TAXES = RefusalTopic(
    topic="Advice on private taxes",
    answer="I cannot help with private taxes. Please ask a tax adviser.",
    examples=("Can I deduct my home office?", "How do I pay less tax?"),
)


def writes_messages() -> Callable[[GenerateRequest], str]:
    count = 0

    def answer(request: GenerateRequest) -> str:
        nonlocal count
        wanted = int(request.messages[-1].content.split("Write ")[1].split()[0])
        out = []
        for _ in range(wanted):
            count += 1
            out.append({"message": f"Tax question number {count}, please?"})
        return json.dumps({"messages": out})

    return answer


def test_refusals_come_from_the_list_of_the_user(world: World) -> None:
    chunks = company(world)
    rows = [real(c, n) for c in chunks for n in range(10)]
    version = draft(world, *rows, settings=MixSettings(refusals=(TAXES,)))
    result = world.service.refusals.start(version, RefusalSettings())
    assert (result.added, result.run) == (2, None)
    world.llm.answer = writes_messages()
    settings = RefusalSettings(model_id=OPEN_TEACHER_ID, per_topic=8)
    result = world.service.refusals.start(version, settings)
    assert result.added == 0
    assert wait(world, result.run).made == 6
    refusals = inside(world, version, RowPurpose.REFUSAL)
    assert len(refusals) == 8
    assert {row.messages[1].content for row in refusals} == {TAXES.answer}
    typed = [row for row in refusals if row.origin is RowOrigin.PERSON]
    assert [row.messages[0].content for row in typed] == list(TAXES.examples)
    assert all(row.written_by for row in typed)
    written = [row for row in refusals if row.origin is RowOrigin.TEACHER]
    assert {row.teacher and row.teacher.prompt_version for row in written} == {"refusals-2"}
    # The teacher sees the examples, and every entry has its rows now.
    assert TAXES.examples[0] in between(
        world.llm.calls[0].request, "messages that are there already"
    )
    with pytest.raises(NothingToFillError):
        world.service.refusals.start(version, settings)


def test_too_many_refusals_are_not_written_and_not_frozen(world: World) -> None:
    chunks = company(world)
    version = draft(world, *(real(c, n) for c in chunks for n in range(2)))
    with pytest.raises(NothingToFillError) as error:
        world.service.refusals.start(version, RefusalSettings())
    assert "list" in error.value.detail
    world.service.mixes.set_plan(version, MixSettings(refusals=(TAXES,)))
    world.llm.answer = writes_messages()
    settings = RefusalSettings(model_id=OPEN_TEACHER_ID, per_topic=50)
    preview = world.service.refusals.preview(version, settings)
    assert preview.examples == 2
    assert any("Only 2 rows are added" in warning for warning in preview.warnings)
    result = world.service.refusals.start(version, settings)
    assert (result.added, result.run) == (2, None)
    # 5% of 42 rows. An import can still bring more.
    more = [
        chat(f"Another {n}?", TAXES.answer, purpose=RowPurpose.REFUSAL, origin=RowOrigin.IMPORT)
        for n in range(5)
    ]
    world.service.add_rows(version, more)
    with pytest.raises(VersionNotReadyError) as refused:
        world.freeze(version)
    assert "15% of the rows are refusals, and the limit is 5%" in refused.value.detail
    world.service.mixes.set_plan(version, MixSettings(refusals=(TAXES,), most_refusals=20))
    assert world.freeze(version).rows_by_purpose[RowPurpose.REFUSAL] == 7


def test_an_entry_that_left_the_list_gives_no_more_rows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = company(world)
    version = draft(
        world,
        *(real(c, n) for c in chunks for n in range(10)),
        settings=MixSettings(refusals=(TAXES.model_copy(update={"examples": ()}),)),
    )
    with monkeypatch.context() as patch:
        # The run waits until the list has changed.
        patch.setattr(world.service.runs, "_begin", lambda _: None)
        settings = RefusalSettings(model_id=OPEN_TEACHER_ID)
        run = world.service.refusals.start(version, settings).run
    assert run is not None
    world.service.mixes.set_plan(version, MixSettings())
    world.service.runs.go_on()
    done = wait(world, run)
    assert (done.made, done.failed) == (0, done.total)
    assert "not in the list any more" in world.service.runs.failures(run.id)[0][1]


@pytest.mark.parametrize(
    ("others", "most", "fits"), [(95, 5, 5), (94, 5, 4), (0, 5, 0), (10, 0, 0)]
)
def test_the_room_for_a_kind_of_row(others: int, most: int, fits: int) -> None:
    assert room(others, most) == fits
    assert room(others, 100) > 1_000_000


def test_everything_goes_away_with_the_version(world: World) -> None:
    version = unanswered(world)
    world.llm.answer = judge
    wait(world, world.service.support.start(version, JUDGE))
    world.service.mixes.allow_in_test(version, "Only to try the app.")
    world.service.delete_version(version)
    with world.session() as session:
        for table in ("datasets_search", "datasets_made_up_in_test", "datasets_row"):
            assert session.scalar(text(f"SELECT count(*) FROM {table}")) == 0


def test_the_rows_are_counted_again_only_after_a_change(world: World) -> None:
    """With millions of rows (NFR-8), one count takes seconds, and each screen asks for several."""
    service, version = world.service, unanswered(world)
    counts: list[str] = []

    def note(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        # Who accepted a question without an answer is asked each time, and only when there is one.
        if "count(*)" in statement and "datasets_row" in statement and ".review" not in statement:
            counts.append(statement)

    def look() -> tuple[Any, ...]:
        mix, overview = service.mixes.mix(version), service.get_version(version)
        answers = sum(c.rows for c in mix.categories)
        return overview.row_count, mix.counts, answers, len(service.blockers_of(version))

    event.listen(world.engine, "before_cursor_execute", note)
    first = look()
    assert counts, "nothing was counted, so this test proves nothing"
    counts.clear()
    assert look() == first
    assert not counts
    out = service.list_rows(version, RowFilter(purpose=RowPurpose.NOT_IN_DOCUMENTS))[0]
    service.leave_out(version, [out.row.row_id], LeftOutReason.BY_USER)
    rows, mix, answers, _ = look()
    assert (rows, mix.rows, mix.unanswered, answers) == (
        first[0] - 1,
        first[1].rows - 1,
        first[1].unanswered - 1,
        first[2],
    )
