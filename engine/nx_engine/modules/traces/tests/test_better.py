"""Better answers, their review, and the way into a dataset (TRC-4). ALL DATA IS MADE UP."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from nx_engine.contracts.datasets import (
    DatasetRow,
    RowKind,
    RowOrigin,
    VersionState,
)
from nx_engine.contracts.traces import CaseSide, Opinion, TraceNotFoundError, Withdrawal
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.modules.traces.better import (
    BetterAnswerError,
    BetterAnswerNotFoundError,
    BetterAnswerUsedError,
    BetterState,
)
from nx_engine.modules.traces.feedback import NewFeedback
from nx_engine.modules.traces.models import BetterRow, TraceRow
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    CAR,
    MINUTE,
    PROJECT,
    ROOF,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World
from nx_engine.modules.traces.to_dataset import (
    DatasetWish,
    DraftNotUsableError,
    NothingLeftBehindError,
    NothingToAddError,
    WhyNotAdded,
)

NEW = "The claim form, photos and the bill of the roofer."
CHAT = DatasetWish(kind=RowKind.CHAT, name="From traces")
PAIRS = DatasetWish(kind=RowKind.PREFERENCE, name="Pairs from traces")


@pytest.fixture
def world() -> World:
    return World.with_agents()


def store(world: World, question: str = ROOF, at: int = 0, **values: Any) -> str:
    moment = START + at * MINUTE
    take(world.traces, request(question, question, at=moment, **values))
    found = world.traces.list_traces().items
    return next(it.id for it in found if it.at == moment)


def rows_of(world: World, version_id: str) -> Sequence[DatasetRow]:
    return list(world.datasets.iter_rows(version_id))


# Writing and deciding


def test_the_first_answer_never_changes(world: World) -> None:
    trace_id = store(world, version_id="version-7")

    def first() -> tuple[Any, ...]:
        with world.ports.read_session() as session:
            row = session.get_one(TraceRow, trace_id)
            return row.answer, row.messages, row.state

    before = first()
    better = world.traces.better.write(trace_id, f" {NEW} ")
    assert (better.text, better.state, better.written_by) == (
        NEW,
        BetterState.WAITING,
        "Local user",
    )
    assert first() == before
    world.traces.better.decide(better.id, BetterState.ACCEPTED)
    assert first() == before
    world.traces.to_dataset.add(PROJECT, PAIRS)
    assert first() == before
    trace = world.traces.get_trace(trace_id)
    assert trace.answer_text == "The claim form and photos."
    assert trace.opinion is Opinion.BAD, "whoever takes a better one has decided"


def test_one_answer_is_accepted(world: World) -> None:
    trace_id = store(world)
    first = world.traces.better.write(trace_id, "One", accept=True)
    second = world.traces.better.write(trace_id, "Two", accept=True)
    states = {it.id: (it.state, it.reason) for it in world.traces.better.of_trace(trace_id)}
    assert states == {
        first.id: ("rejected", "Another answer was accepted."),
        second.id: ("accepted", None),
    }
    world.traces.better.decide(second.id, BetterState.WAITING)
    [_, back] = sorted(world.traces.better.of_trace(trace_id), key=lambda it: it.made_at)[-2:]
    assert {it.state for it in world.traces.better.of_trace(trace_id)} == {"waiting", "rejected"}
    assert world.traces.better.count_to_review(PROJECT) == 1
    assert back.trace_id == trace_id


def test_one_that_a_judge_found_worse_needs_a_reason(world: World) -> None:
    trace_id = store(world)
    better = world.traces.better.write(trace_id, NEW)
    with world.ports.session() as session:
        session.get_one(BetterRow, better.id).is_worse = True
    with pytest.raises(BetterAnswerError, match="worse"):
        world.traces.better.decide(better.id, BetterState.ACCEPTED, "  ")
    assert world.traces.to_dataset.ready(PROJECT) == 0
    row = world.traces.better.decide(better.id, BetterState.ACCEPTED, "The judge\nis wrong.")
    assert (row.state, row.reason) == ("accepted", "The judge is wrong.")
    assert world.traces.to_dataset.ready(PROJECT) == 1


def test_an_answer_that_a_person_writes_is_cleaned(world: World) -> None:
    trace_id = store(world)
    better = world.traces.better.write(trace_id, "Ask Mara Beispiel, ada@example.com.")
    assert better.text == "Ask [PERSON], [EMAIL]."
    with pytest.raises(BetterAnswerError, match="empty"):
        world.traces.better.write(trace_id, " \n ")


def test_what_is_gone(world: World) -> None:
    trace_id = store(world)
    better = world.traces.better.write(trace_id, NEW)
    world.traces.delete_trace(trace_id)
    with pytest.raises(BetterAnswerNotFoundError):
        world.traces.better.decide(better.id, BetterState.ACCEPTED)
    with pytest.raises(TraceNotFoundError):
        world.traces.better.write(trace_id, NEW)


def test_the_review_has_pages(world: World) -> None:
    ids = [store(world, f"Question {n}", n) for n in range(5)]
    for trace_id in ids:
        world.traces.better.write(trace_id, NEW)
    found = []
    cursor = None
    while True:
        items, cursor = world.traces.better.to_review(PROJECT, cursor=cursor, limit=2)
        found += [it.trace.id for it in items]
        if cursor is None:
            break
    assert found == ids[::-1]


# Into a dataset


def test_a_chat_row_has_the_whole_talk_and_learns_the_new_answer_only(world: World) -> None:
    said = [
        {"role": "system", "content": "You help with claims."},
        {"role": "user", "content": ROOF},
        {"role": "assistant", "content": "Up to 5,000 euros."},
        {"role": "user", "content": "And which papers do you need?"},
    ]
    trace_id = store(world, request={"model": "auto", "messages": said}, task="claims")
    world.traces.better.write(trace_id, NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    assert (done.rows, done.left_out, done.dataset_name) == (1, {}, "From traces")
    [row] = rows_of(world, done.version_id)
    assert [(it.role, it.content, it.learn) for it in row.messages] == [
        ("system", "You help with claims.", True),
        ("user", ROOF, True),
        ("assistant", "Up to 5,000 euros.", False),
        ("user", "And which papers do you need?", True),
        ("assistant", NEW, True),
    ]
    assert (row.origin, row.written_by, row.category) == (RowOrigin.PERSON, "Local user", "claims")
    assert world.datasets.get_version(done.version_id).state is VersionState.DRAFT
    trace = world.traces.get_trace(trace_id)
    assert trace.side is CaseSide.TRAINING
    assert "traces.better_answers_added" in world.actions()

    [used] = world.traces.better.of_trace(trace_id)
    assert (used.dataset_version_id, used.dataset_name) == (done.version_id, "From traces")
    with pytest.raises(BetterAnswerUsedError):
        world.traces.better.decide(used.id, BetterState.REJECTED)
    with pytest.raises(BetterAnswerUsedError):
        world.traces.better.write(trace_id, "Another one", accept=True)
    with pytest.raises(NothingToAddError):
        world.traces.to_dataset.add(PROJECT, CHAT)


def test_a_pair_has_the_first_answer_as_the_worse_one(world: World) -> None:
    trace_id = store(world, version_id="version-7")
    feedback = NewFeedback(trace_id=trace_id, given_by="anna", better_answer=NEW)
    better_id = world.traces.feedback.give(feedback, "key").better_id
    assert better_id is not None
    world.traces.better.decide(better_id, BetterState.ACCEPTED, "It forgot the bill.")
    [row] = rows_of(world, world.traces.to_dataset.add(PROJECT, PAIRS).version_id)
    assert [it.content for it in row.messages] == [ROOF]
    assert [it.content for it in row.chosen] == [NEW]
    assert [it.content for it in row.rejected] == ["The claim form and photos."]
    assert row.written_by == "anna"
    assert row.preference is not None
    assert row.preference.reason == "It forgot the bill."


def test_a_model_that_may_not_teach_gives_no_pairs(world: World) -> None:
    """A pair for training holds the first answer, so the licence gate decides about its model."""
    world.catalogue.block("vendor-model")
    teacher = world.catalogue.default_teacher(project_id=PROJECT)
    assert teacher is not None
    allowed = teacher.id
    for number, model in enumerate(("vendor-model", "nobody-knows-it", allowed)):
        trace_id = store(world, f"Question {number}", number, model=model)
        world.traces.better.write(trace_id, NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, PAIRS)
    assert (done.rows, done.left_out) == (1, {WhyNotAdded.MODEL_NOT_ALLOWED: 2})
    [row] = rows_of(world, done.version_id)
    assert row.preference is not None
    assert row.preference.rejected_teacher is not None
    assert row.preference.rejected_teacher.model_id == allowed
    assert world.traces.to_dataset.add(PROJECT, CHAT).rows == 2, "the new answer alone is fine"


def test_what_a_dataset_cannot_hold(world: World) -> None:
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    asked = {"role": "user", "content": [{"type": "text", "text": "What is this?"}, picture]}
    with_picture = store(world, "One", request={"model": "auto", "messages": [asked]})
    without_answer = store(world, "Two", 1, answer=None, error_code="busy")
    for trace_id in (with_picture, without_answer):
        world.traces.better.write(trace_id, NEW, accept=True)
    with pytest.raises(NothingToAddError, match="2 with a picture"):
        world.traces.to_dataset.add(PROJECT, PAIRS)
    assert world.traces.get_trace(with_picture).side is CaseSide.FREE, "nothing was used"
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    assert (done.rows, done.left_out) == (1, {WhyNotAdded.NO_ROW: 1})


def test_calls_of_tools_stay_in_the_row(world: World) -> None:
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "find", "arguments": '{"claim": "A-1"}'},
    }
    said = [
        {"role": "user", "content": ROOF},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": "open"},
    ]
    tools = [{"type": "function", "function": {"name": "find", "parameters": {}}}]
    trace_id = store(world, request={"model": "auto", "messages": said, "tools": tools})
    world.traces.better.write(trace_id, NEW, accept=True)
    [row] = rows_of(world, world.traces.to_dataset.add(PROJECT, CHAT).version_id)
    _, asked, result, new = row.messages
    assert (asked.content, asked.learn) == (None, False)
    [found] = asked.tool_calls
    assert (found.id, found.name, found.arguments) == ("c1", "find", '{"claim": "A-1"}')
    assert (result.role, result.content, result.tool_call_id) == ("tool", "open", "c1")
    assert new.content == NEW
    assert row.tools is not None
    assert '"find"' in row.tools


def test_a_case_for_testing_never_gets_in(world: World) -> None:
    roof = store(world, ROOF)
    copy = store(world, f"{ROOF}!", 1, conversation_digest="another talk")
    car = store(world, CAR, 2)
    for trace_id in (copy, car):
        world.traces.better.write(trace_id, NEW, accept=True)
    world.traces.use_for([roof], CaseSide.TESTING, used_by="test set 1")
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    assert (done.rows, done.left_out) == (1, {WhyNotAdded.FOR_TESTING: 1})
    [row] = rows_of(world, done.version_id)
    assert row.messages[0].content == CAR


def test_a_near_copy_that_nobody_has_compared_yet(world: World) -> None:
    """The list still says that it is free."""
    roof = store(world, ROOF)
    world.traces.use_for([roof], CaseSide.TESTING, used_by="test set 1")
    copy = store(world, f"{ROOF}!", 1, conversation_digest="another talk")
    world.traces.better.write(copy, NEW, accept=True)
    assert world.traces.get_trace(copy).side is CaseSide.FREE
    before = len(world.datasets.versions)
    with pytest.raises(NothingToAddError, match="1 for testing"):
        world.traces.to_dataset.add(PROJECT, CHAT)
    assert len(world.datasets.versions) == before, "no empty dataset begins"


def test_a_draft_that_is_there(world: World) -> None:
    draft = world.datasets.create_draft(project_id=PROJECT, name="Mine")
    world.traces.better.write(store(world), NEW, accept=True)
    for wrong in ("never-seen", next(iter(_frozen(world.datasets)))):
        with pytest.raises(DraftNotUsableError):
            world.traces.to_dataset.add(PROJECT, DatasetWish(kind=RowKind.CHAT, version_id=wrong))
    done = world.traces.to_dataset.add(PROJECT, DatasetWish(kind=RowKind.CHAT, version_id=draft.id))
    assert (done.version_id, done.dataset_name, done.rows) == (draft.id, "Mine", 1)


def test_a_dataset_that_was_deleted_gives_its_answers_back(world: World) -> None:
    world.traces.better.write(store(world), NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    assert world.traces.to_dataset.ready(PROJECT) == 0
    world.datasets.delete_version(done.version_id)
    assert world.traces.to_dataset.ready(PROJECT) == 1
    assert world.traces.to_dataset.add(PROJECT, CHAT).rows == 1


def test_a_later_version_can_have_the_answers_of_a_deleted_one(world: World) -> None:
    world.traces.better.write(store(world), NEW, accept=True)
    first = world.traces.to_dataset.add(PROJECT, CHAT).version_id
    later = world.datasets.create_draft(project_id=PROJECT, parent_version_id=first).id
    world.datasets.delete_version(first)
    assert world.traces.to_dataset.ready(PROJECT) == 0, "else the same row goes in twice"
    world.datasets.delete_version(later)
    assert world.traces.to_dataset.ready(PROJECT) == 1


def test_a_yes_that_is_taken_back_after_that(world: World) -> None:
    trace_id = store(world, conversation_digest="c1", user_digest="u1")
    world.traces.better.write(trace_id, NEW, accept=True)
    world.traces.better.write(store(world, CAR, 1), NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    later = world.datasets.create_draft(project_id=PROJECT, parent_version_id=done.version_id)
    assert world.traces.to_dataset.left_behind(PROJECT) == []
    world.traces.forgetting.withdraw(
        Withdrawal(agent_id=AGENT, project_id=PROJECT, user_digest="u1")
    )
    left = {it.version.id: it for it in world.traces.to_dataset.left_behind(PROJECT)}
    assert set(left) == {done.version_id, later.id}, "a later version took the row over"
    row_of_it = next(
        it for it in rows_of(world, done.version_id) if it.row_id in left[done.version_id].row_ids
    )
    assert row_of_it.trace_id == trace_id
    assert row_of_it.messages[0].content == ROOF

    clean = world.traces.to_dataset.without_deleted(PROJECT, done.version_id)
    assert [it.messages[0].content for it in rows_of(world, clean.id)] == [CAR]
    assert len(rows_of(world, done.version_id)) == 2, "only a person decides about the old one"
    assert "traces.version_without_deleted" in world.actions()
    with pytest.raises(NothingLeftBehindError):
        world.traces.to_dataset.without_deleted(PROJECT, clean.id)

    world.traces.to_dataset.settle_left_behind(PROJECT, done.version_id)
    assert [it.version.id for it in world.traces.to_dataset.left_behind(PROJECT)] == [later.id]
    assert "traces.dataset_checked" in world.actions()


def test_a_decision_counts_only_for_what_was_deleted_until_then(world: World) -> None:
    first, second = store(world), store(world, CAR, 1)
    for trace_id in (first, second):
        world.traces.better.write(trace_id, NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    world.traces.delete_trace(first)
    world.traces.to_dataset.settle_left_behind(PROJECT, done.version_id)
    world.time += MINUTE
    world.traces.delete_trace(second)
    [left] = world.traces.to_dataset.left_behind(PROJECT)
    assert len(left.row_ids) == 1


def test_a_deleted_dataset_has_nothing_left_in_it(world: World) -> None:
    trace_id = store(world)
    world.traces.better.write(trace_id, NEW, accept=True)
    done = world.traces.to_dataset.add(PROJECT, CHAT)
    world.traces.delete_trace(trace_id)
    world.datasets.delete_version(done.version_id)
    assert world.traces.to_dataset.left_behind(PROJECT) == []


def _frozen(datasets: FakeDatasets) -> list[str]:
    return [it.id for it in datasets.versions.values() if it.state is VersionState.FROZEN]
