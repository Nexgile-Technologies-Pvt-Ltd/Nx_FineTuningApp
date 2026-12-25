"""The last part of a sync: who may see each document now (SRC-6).

It opens no file, and a change of permissions alone makes no document new. When the source does
not answer, the documents keep what was known, and the source says so.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import batched

from sqlalchemy import select

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.access import AccessBook, AccessChange, Given, give
from nx_engine.modules.sources.connectors.base import ConnectionProblemError, Connector
from nx_engine.modules.sources.connectors.permissions import Permissions, TellsPermissions
from nx_engine.modules.sources.models import DocumentRow, SourceRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.sharing import give_by_hand

_AT_ONCE = 200


@dataclass(slots=True)
class Outcome:
    changes: list[AccessChange] = field(default_factory=list)
    is_complete: bool = True
    """``False`` when somebody stopped it."""


class AccessSync:
    def __init__(
        self,
        ports: Ports,
        source: SourceRow,
        connector: Connector,
        should_stop: Callable[[], bool],
    ) -> None:
        self._ports = ports
        self._source = source
        self._connector = connector
        self._should_stop = should_stop
        self._now = ports.now()
        self._book = AccessBook(source, self._now)
        self._outcome = Outcome()

    def run(self) -> Outcome:
        if isinstance(self._connector, TellsPermissions):
            self._ask(self._connector)
        with self._ports.session() as session:
            self._outcome.changes += give_by_hand(session, self._source.id, self._now)
        return self._outcome

    def _ask(self, connector: TellsPermissions) -> None:
        wanted, documents = self._load()
        problem: ConnectionProblemError | None = None
        try:
            for some in self._stoppable(connector.list_permissions(wanted)):
                self._save(some, documents)
            if self._outcome.is_complete:
                self._look_up(connector)
        except ConnectionProblemError as error:
            problem = error
        self._note(problem)

    def _load(self) -> tuple[dict[str, str], Mapping[str, list[str]]]:
        """The files to ask for by their ID at the source, and the documents that each of them
        brought. A file in an archive is seen by whoever sees the archive."""
        columns = (
            DocumentRow.id,
            DocumentRow.item_id,
            DocumentRow.path,
            DocumentRow.archive_id,
        )
        found = select(*columns).where(
            DocumentRow.source_id == self._source.id,
            DocumentRow.state != DocumentState.DELETED,
            DocumentRow.digest.is_not(None),
            DocumentRow.item_id != "",
        )
        with self._ports.read_session() as session:
            rows = session.execute(found).all()
        archives = {row.id: row.item_id for row in rows if row.archive_id is None}
        documents = defaultdict(list)
        for row in rows:
            item = row.item_id if row.archive_id is None else archives.get(row.archive_id)
            if item is not None:
                documents[item].append(row.id)
        wanted = {row.item_id: row.path for row in rows if row.archive_id is None}
        return wanted, documents

    def _stoppable(
        self, found: Iterator[tuple[str, Permissions]]
    ) -> Iterator[tuple[tuple[str, Permissions], ...]]:
        for some in batched(found, _AT_ONCE):
            yield some
            if self._should_stop():
                self._outcome.is_complete = False
                return

    def _save(
        self, some: tuple[tuple[str, Permissions], ...], documents: Mapping[str, list[str]]
    ) -> None:
        given: dict[str, Given] = {}
        with self._ports.session() as session:
            by_hand = session.get_one(SourceRow, self._source.id).sharing.get("access_id")
            for item, permissions in some:
                if permissions.problem is not None:
                    said = permissions.problem
                    now = Given(by_hand, f"{said.message} {said.next_step}")
                else:
                    now = Given(self._book.keep(session, permissions.gates))
                given |= dict.fromkeys(documents.get(item, ()), now)
            self._outcome.changes += give(session, given, self._now)

    def _look_up(self, connector: TellsPermissions) -> None:
        people = list(self._book.seen.values())
        for some in batched(connector.look_up(people), _AT_ONCE):
            with self._ports.session() as session:
                for who, known in some:
                    self._book.learn(session, who, known)

    def _note(self, problem: ConnectionProblemError | None) -> None:
        with self._ports.session() as session:
            source = session.get_one(SourceRow, self._source.id)
            if problem is not None:
                said = {"message": problem.detail, "next_step": problem.next_step}
                source.sharing = {**source.sharing, "problem": said}
            elif self._outcome.is_complete:
                at = self._now.isoformat()
                source.sharing = {**source.sharing, "problem": None, "checked_at": at}
