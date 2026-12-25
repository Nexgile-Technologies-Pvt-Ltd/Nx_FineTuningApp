"""Rows whose document was deleted, excluded or changed get a flag, and stay (SRC-5)."""

from __future__ import annotations

from nx_engine.contracts.registry import GateDecision, GateRequest
from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import DocumentState
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.sources import Line
from nx_engine.modules.datasets.documents import PassageState
from nx_engine.modules.datasets.service import LeftOutReason, RowFilter
from nx_engine.modules.datasets.sources_of import citation_of
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import PROJECT, chat, fill, passage


def _draft(world: World) -> tuple[str, list[str]]:
    """Three documents with two rows each, a row from a document nobody has, and one without."""
    chunks = fill(world, [f"Rule {n} applies." for n in range(6)])
    documents = {c.document_id: world.sources.get_document(c.document_id) for c in chunks}
    rows = [
        chat(f"Question {n}?", citations=(citation_of(c, documents[c.document_id]),))
        for n, c in enumerate(chunks)
    ]
    rows += [chat("From elsewhere?", citations=(passage("x", "1"),)), chat("Typed by hand?")]
    version = world.service.create_draft(project_id=PROJECT, name="Sample").id
    world.service.add_rows(version, rows)
    return version, list(documents)


def _flags(world: World, version: str) -> list[PassageState | None]:
    rows = [e.row for e in world.service.list_rows(version)]
    flags = world.service.documents.flags(rows)
    return [flags.get(row.row_id) for row in rows]


def test_a_flag_comes_and_goes_with_the_document(world: World) -> None:
    version, (first, second, third) = _draft(world)
    assert _flags(world, version) == [None] * 8
    assert world.service.documents.of_version(version).documents == ()
    assert world.service.list_rows(version, RowFilter(flagged=True)) == []

    world.sources.set_state(first, DocumentState.DELETED, "Gone at the source.")
    world.sources.set_state(second, DocumentState.EXCLUDED, "Kim took it out.")
    world.sources.add("SAMPLE rules 2.pdf", [Line("New.")], document_id=third, project_id=PROJECT)
    deleted, excluded, changed = (
        PassageState.DELETED,
        PassageState.EXCLUDED,
        PassageState.CHANGED,
    )
    assert _flags(world, version) == [
        *(deleted, deleted, excluded, excluded, changed, changed),
        *(None, None),
    ]
    # Nothing was removed.
    assert world.service.get_version(version).row_count == 8
    found = world.service.documents.of_version(version)
    assert found.row_count == 6
    assert [(d.document_id, d.state, d.row_count) for d in found.documents] == [
        (first, deleted, 2),
        (second, excluded, 2),
        (third, changed, 2),
    ]
    assert [d.note for d in found.documents] == [
        "This document was deleted at its source.",
        "Kim took it out.",
        "The document now has version 2.",
    ]
    page = world.service.list_rows(version, RowFilter(flagged=True), after=1, limit=3)
    assert [e.row.position for e in page] == [2, 3, 4]

    world.sources.set_state(first, DocumentState.READY)
    world.sources.set_state(second, DocumentState.READY)
    assert _flags(world, version) == [None] * 4 + [changed] * 2 + [None] * 2


def test_rows_that_are_left_out_do_not_count(world: World) -> None:
    version, (first, *_) = _draft(world)
    world.sources.set_state(first, DocumentState.DELETED)
    row = world.service.list_rows(version)[0].row
    world.service.leave_out(version, [row.row_id], LeftOutReason.BY_USER)
    assert world.service.documents.of_version(version).row_count == 1


def test_who_approves_a_dataset_sees_how_many_rows_have_a_flag(world: World) -> None:
    version, (first, *_) = _draft(world)
    world.freeze(version)
    asked = []

    class Gates(FakeGates):
        def require(self, request: GateRequest, *, actor: Actor | None = None) -> GateDecision:
            asked.append({e.label: (e.value, e.is_ok) for e in request.evidence})
            return super().require(request, actor=actor)

    world.gates = Gates()
    label = "Rows whose document was deleted, excluded or changed since"
    world.service.require_trainable(version)
    world.sources.set_state(first, DocumentState.DELETED)
    world.service.require_trainable(version)
    assert [found[label] for found in asked] == [("0", True), ("2", False)]
