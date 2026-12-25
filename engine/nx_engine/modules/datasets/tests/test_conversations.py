"""Rows that resemble a conversation of an agent that is for testing (TRC-6). All texts are made up."""

from __future__ import annotations

from typing import Never

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.traces import CaseSide, Traces
from nx_engine.core import registry
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.traces import FakeTraces, make_trace
from nx_engine.modules.datasets import conversations
from nx_engine.modules.datasets.store import LeftOutReason
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import chat

STORM = "SAMPLE: Which papers does a storm claim need?"
HAIL = "SAMPLE: How long does a hail claim take?"
OTHER = "SAMPLE: Who pays for a rented car?"


@pytest.fixture(autouse=True)
def traces(world: World) -> FakeTraces:
    """One conversation is for testing, and another one for training."""
    found = FakeTraces([make_trace("storm", STORM), make_trace("hail", HAIL)])
    found.use_for(["storm"], CaseSide.TESTING, used_by="SAMPLE tests")
    found.use_for(["hail"], CaseSide.TRAINING, used_by="SAMPLE rows")
    registry.current().provide(Traces, found)
    return found


def draft(world: World, *rows: NewRow) -> str:
    version = world.service.create_draft(name="Sample", project_id=CLAIMS_PROJECT_ID).id
    world.service.add_rows(version, rows)
    return version


def asked(world: World, version: str) -> set[str]:
    return {row.messages[0].content or "" for row in world.service.iter_rows(version)}


def test_a_copy_of_a_conversation_for_testing_does_not_go_into_the_version(world: World) -> None:
    talk = NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=STORM.upper()),
            Message(role="assistant", content="The form."),
            Message(role="user", content="And then?"),
            Message(role="assistant", content="Photos."),
        ),
        origin=RowOrigin.PERSON,
    )
    version = draft(world, talk, chat(HAIL), chat(OTHER), chat(STORM, split=Split.TEST))
    result = world.service.freeze_or_find(version)
    assert result.for_testing == 1
    # The row for the test of this version may stay, because no model learns from it.
    assert asked(world, version) == {HAIL, OTHER, STORM}
    assert result.version.row_count == 3
    (entry,) = [it for it in world.service.list_rows(version) if it.left_out]
    assert entry.left_out == LeftOutReason.FOR_TESTING
    assert "datasets.rows_left_out" in [entry.action for entry in world.audit.entries]


def test_a_person_cannot_keep_it_and_can_ask_something_else(world: World) -> None:
    version = draft(world, chat(STORM), chat(OTHER))
    assert conversations.leave_out(world.service, version) == 1
    (row,) = [it.row for it in world.service.list_rows(version) if it.left_out]
    world.service.put_back(version, [row.row_id])
    assert conversations.leave_out(world.service, version) == 1, "the use is for good"
    changed = (Message(role="user", content="SAMPLE: Who reads the form?"), *row.messages[1:])
    world.service.edit_row(version, row.row_id, messages=changed)
    world.service.put_back(version, [row.row_id])
    assert world.service.freeze_or_find(version).for_testing == 0
    assert asked(world, version) == {"SAMPLE: Who reads the form?", OTHER}


class NoTraces(FakeTraces):
    def sides_like(self, *_: object) -> Never:
        raise registry.ModuleNotAvailableError("traces")


def test_without_the_module_for_traces_every_row_stays(world: World) -> None:
    registry.current().provide(Traces, NoTraces())
    assert world.service.freeze_or_find(draft(world, chat(STORM))).for_testing == 0


def test_the_answer_says_how_many_rows_were_left_out(world: World, client: TestClient) -> None:
    version = draft(world, chat(STORM), chat(OTHER))
    answer = client.post(f"/api/v1/datasets/versions/{version}/freeze").json()
    assert (answer["left_out_for_testing"], answer["version"]["row_count"]) == (1, 1)
    assert answer["version"]["state"] == "frozen"
