"""A made-up source in memory, where everybody who changes a file is known by name."""

from __future__ import annotations

import io
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, ClassVar

from sqlalchemy import select

from nx_engine.contracts.sources import DocumentFilter, DocumentState
from nx_engine.modules.sources.connectors.base import Person, ReadStream, Scan, SourceItem
from nx_engine.modules.sources.models import DocumentRow, HeldRow, SyncRow
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.tests.standins import World

ANA = Person("ana-1", "Ana Novak")
BEN = Person("ben-2", "Ben Ito")
STRANGER = Person("x-9", "Sam Doe")

EVERYTHING = tuple(DocumentState)


@dataclass
class _File:
    data: bytes
    person: Person | None
    version: int
    at: datetime
    id: str


class ShelfConnector:
    kind: ClassVar[str] = "local_folder"

    def __init__(self, shelf: Shelf) -> None:
        self._shelf = shelf

    def check(self) -> None:
        pass

    def list_items(self) -> Iterator[SourceItem]:
        for path, file in list(self._shelf.files.items()):
            yield SourceItem(
                id=file.id,
                path=path,
                size=len(file.data),
                version=str(file.version),
                version_label=f"{file.version}.0",
                modified_at=file.at,
                author="Ana Novak",
                changed_by=file.person,
            )

    def list_changes(self, marker: str | None) -> Scan:
        self._shelf.markers.append(marker)
        scan = Scan(self.list_items())
        scan.marker = "somewhere"
        return scan

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        return next((found for found in self.list_items() if found.id == item.id), None)

    def open_item(self, item: SourceItem) -> AbstractContextManager[ReadStream]:
        return nullcontext(io.BytesIO(self._shelf.files[item.path].data))

    def close(self) -> None:
        pass


@dataclass
class Shelf:
    world: World = field(default_factory=World)
    files: dict[str, _File] = field(default_factory=dict)
    markers: list[str | None] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.source_id = self.world.add_source(name="Claims").id
        self.service = self.world.service
        self.service.connections.open = lambda *a, **k: ShelfConnector(self)  # type: ignore[method-assign]
        self._count = 0

    # The people at the source

    def put(self, path: str, text: str | bytes, person: Person | None = ANA) -> None:
        self._count += 1
        before = self.files.get(path)
        self.files[path] = _File(
            text if isinstance(text, bytes) else text.encode(),
            person,
            self._count,
            self.world.clock.time,
            before.id if before else f"id-{self._count}",
        )

    def put_many(self, count: int, folder: str, person: Person | None = ANA) -> list[str]:
        paths = [f"{folder}/{number:03}.txt" for number in range(count)]
        for path in paths:
            self.put(path, page_about(path), person)
        return paths

    def move(self, path: str, to: str) -> None:
        self.files[to] = self.files.pop(path)

    def next_day(self, days: int = 1) -> None:
        self.world.clock.time += timedelta(days=days)

    # The app

    def sync(self) -> SyncRow:
        """And everything that follows from it."""
        sync_id = self.service.run_sync({"source_id": self.source_id})
        self.world.work()
        report = self.service.get_sync(sync_id)
        assert report.state == "finished", report.error
        return report

    def start_with(self, count: int = 30, people: Iterable[Person | None] = (ANA, BEN)) -> None:
        """The first sync, with some documents of each of these people."""
        chosen = list(people)
        for number in range(count):
            path = f"start/{number:03}.txt"
            self.put(path, page_about(path), chosen[number % len(chosen)])
        self.sync()
        self.world.events.published.clear()
        self.next_day()

    def document(self, path: str) -> DocumentRow:
        with self.world.session() as session:
            return session.scalars(
                select(DocumentRow).where(DocumentRow.path == path).order_by(DocumentRow.id.desc())
            ).all()[0]

    def text(self, path: str) -> str:
        return self.service.get_text(self.document(path).id).text

    def paths(self, *states: DocumentState) -> list[str]:
        found: list[str] = []
        cursor = None
        while True:
            page = self.service.list_documents(
                DocumentFilter(states=states), cursor=cursor, limit=200
            )
            found += [document.path for document in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return sorted(found)

    @property
    def ready(self) -> list[str]:
        """What `curation` can see: it asks for documents that are ready."""
        return self.paths(DocumentState.READY)

    def held(self, *, decided: bool = False) -> dict[str, HeldRow]:
        found: dict[str, HeldRow] = {}
        cursor = None
        while True:
            some, cursor = self.service.holding.documents(
                "project-1", decided=decided, cursor=cursor, limit=200
            )
            found |= {one.version.path: one.held for one in some}
            if cursor is None:
                return found

    def reasons(self, path: str) -> set[str]:
        return set(self.held()[path].reasons)

    def rules(self) -> Any:
        return self.service.holding.settings(self.source_id).rules

    def change_rules(self, **rules: Any) -> None:
        self.service.update_source(self.source_id, rules=Rules(**rules))

    def announced(self) -> list[tuple[str, str]]:
        """What the other parts of the app heard about documents."""
        names = {}
        with self.world.session() as session:
            for row in session.scalars(select(DocumentRow)):
                names[row.id] = row.path
        return [
            (str(data["kind"]), names[str(data["document_id"])])
            for topic, data in self.world.events.published
            if topic == "sources.document.changed"
        ]


def page_about(name: str, words: int = 80) -> str:
    """A made-up text with words that no other page has."""
    return f"About {name}\n" + " ".join(f"{name}-word{number}" for number in range(words))
