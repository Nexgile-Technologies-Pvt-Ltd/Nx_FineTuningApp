"""The real `sources` and the real `datasets` together (SRC-6, DAT-12). Somebody loses access to a
document in SharePoint after models could learn from it: every dataset and version that used it is
marked. The tests of each module use a stand-in of the other one.
ALL DATA IS MADE UP, and the SharePoint is a stand-in, not a real one."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from nx_engine.contracts.datasets import (
    Citation,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
)
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.sources import TOPIC_DOCUMENT_CHANGED
from nx_engine.core import db, events, registry
from nx_engine.core.ids import new_id
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.sources.tests.company import note_waits
from nx_engine.modules.sources.tests.test_access_sharepoint import CLAIMS, HR, Office


@pytest.fixture
def office(monkeypatch: pytest.MonkeyPatch) -> Iterator[Office]:
    office = Office()
    note_waits(office, monkeypatch)
    yield office


@pytest.fixture
def world(workspace: db.Database, office: Office, monkeypatch: pytest.MonkeyPatch) -> World:
    registry.current().provide(Registry, FakeRegistry(samples=False))
    world = World(workspace)
    world.sources = office.world.service  # type: ignore[assignment]
    # Both modules need the same clock, and the stand-in SharePoint has one of its own.
    monkeypatch.setattr(world.service, "now", office.world.clock)
    return world


def row_from(office: Office, path: str) -> NewRow:
    document = office.document(path)
    passage = Citation(
        chunk_id=new_id(),
        chunk_digest="c" * 64,
        document_id=document.id,
        document_name=path,
        document_version=str(document.version),
        document_digest=document.digest,
        folder="",
        page=1,
        heading=None,
    )
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=f"SAMPLE: What says {path}?"),
            Message(role="assistant", content="SAMPLE: A made-up answer."),
        ),
        origin=RowOrigin.PERSON,
        citations=(passage,),
    )


def frozen(world: World, *rows: NewRow, name: str | None = None, after: str | None = None) -> str:
    draft = world.service.create_draft(
        project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, name=name, parent_version_id=after
    ).id
    world.service.add_rows(draft, rows)
    return world.freeze(draft).id


def marked(world: World, *versions: str) -> list[tuple[str, ...]]:
    return [world.service.check_audience(it, CLAIMS_LINE_ID).narrowed for it in versions]


def test_every_dataset_and_version_that_used_the_document_is_marked(
    world: World, office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = office.remote
    for name in ("a.txt", "b.txt"):
        remote.share(remote.add(None, name, name.encode()), CLAIMS, HR)
    source = office.connect()
    office.sync(source)
    first = frozen(world, row_from(office, "a.txt"), name="Sample")
    second = frozen(world, row_from(office, "b.txt"), after=first)
    other = frozen(world, row_from(office, "a.txt"), row_from(office, "b.txt"), name="Another")
    without = frozen(world, row_from(office, "b.txt"), name="Without it")
    assert marked(world, first, second, other, without) == [()] * 4

    office.world.events.published.clear()
    remote.share(next(it for it in remote.items.values() if it.name == "a.txt").id, CLAIMS)
    office.sync(source)
    told: set[tuple[str, str]] = set()
    monkeypatch.setattr(
        world.service, "tell", lambda version, _, action: told.add((version.id, action))
    )
    now = office.world.clock()
    world.service.audiences.on_documents(
        [
            events.Event(id=n, topic=topic, data=dict(data), at=now)
            for n, (topic, data) in enumerate(office.world.events.published)
            if topic == TOPIC_DOCUMENT_CHANGED
        ]
    )

    assert marked(world, first, second, other, without) == [("a.txt",)] * 3 + [()]
    assert told == {(it, "audience_narrowed") for it in (first, second, other)}
