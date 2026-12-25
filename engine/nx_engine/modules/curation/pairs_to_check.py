"""Finds the training pairs that were made from a chunk, and those to look at again after a change by hand.

`datasets` has the pairs and what each one cites. A pair is flagged as long as it cites a chunk that a person
has split, joined, changed or dropped, until somebody edits the pair or says that it is still right.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice, product

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetVersion, Message, VersionState
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import utc_now

from .by_hand.replay import ChunkEditState
from .models import ChunkEditRow, ChunkRow, CutRow, PairCheckRow

MOST_PAIRS = 500
"""(proposed) So many are listed. A person looks at them one by one, and the list gets shorter."""
MOST_IN_ONE_CHUNK = 20


@dataclass(frozen=True, slots=True)
class Pair:
    """A row of a dataset that cites a chunk."""

    version: DatasetVersion
    row_id: str
    content_digest: str
    chunk_id: str
    question: str
    answer: str
    written_at: datetime | None = None
    """When a person typed or edited it."""


class PairsToCheck:
    def using(self, project_id: str, chunk_id: str) -> tuple[list[Pair], bool]:
        """The pairs made from this chunk in the versions of today. The second value: there are more."""
        found = list(islice(_pairs(_versions(project_id), [chunk_id]), MOST_IN_ONE_CHUNK + 1))
        return found[:MOST_IN_ONE_CHUNK], len(found) > MOST_IN_ONE_CHUNK

    def flagged(self, project_id: str) -> tuple[list[Pair], bool]:
        """The pairs to look at again. The second value: there are more."""
        with db.read_session() as session:
            changed = _changed(session, project_id)
            done = {
                (row_id, digest, chunk_id)
                for row_id, digest, chunk_id in session.execute(
                    sa.select(
                        PairCheckRow.row_id, PairCheckRow.content_digest, PairCheckRow.chunk_id
                    ).where(PairCheckRow.project_id == project_id)
                )
            }
        if not changed:
            return [], False
        pairs = (
            pair
            for pair in _pairs(_versions(project_id), list(changed))
            if (pair.row_id, pair.content_digest, pair.chunk_id) not in done
            and not _edited_since(pair, changed[pair.chunk_id])
        )
        found = list(islice(pairs, MOST_PAIRS + 1))
        return found[:MOST_PAIRS], len(found) > MOST_PAIRS

    def still_right(self, project_id: str, row_id: str, chunk_id: str) -> int:
        """Somebody looked at the pair. Returns how many flags went: usually one."""
        pairs = [it for it in self.flagged(project_id)[0] if it.row_id == row_id]
        mine = {it.content_digest for it in pairs if it.chunk_id == chunk_id}
        if not mine:
            return 0
        security = registry.get(Security)
        with db.session() as session:
            session.add_all(
                PairCheckRow(
                    row_id=row_id,
                    content_digest=digest,
                    chunk_id=chunk_id,
                    project_id=project_id,
                    checked_by=security.identity.current().name,
                    checked_at=utc_now(),
                )
                for digest in mine
            )
            security.audit.record(
                "curation.pair_checked_again",
                "dataset_row",
                row_id,
                {"chunk_id": chunk_id},
                project_id=project_id,
                session=session,
            )
        return len(mine)


def _changed(session: Session, project_id: str) -> dict[str, datetime | None]:
    """The chunks that are not in use because of a person, and since when."""
    edits = session.execute(
        sa.select(
            ChunkEditRow.id,
            ChunkEditRow.before,
            ChunkEditRow.state,
            ChunkEditRow.made_at,
            ChunkEditRow.ended_at,
        )
        .where(ChunkEditRow.project_id == project_id)
        .order_by(ChunkEditRow.made_at)
    )
    since: dict[str, datetime] = {}
    undone: dict[str, datetime | None] = {}
    for edit_id, before, state, made_at, ended_at in edits:
        if state == ChunkEditState.UNDONE:
            undone[edit_id] = ended_at
        else:
            since |= dict.fromkeys(before, made_at)
    rows = session.execute(
        sa.select(ChunkRow.id, ChunkRow.edit_id)
        .join(CutRow, CutRow.id == ChunkRow.cut_id)
        .where(CutRow.project_id == project_id, ~ChunkRow.in_use)
        .order_by(ChunkRow.id)
    )
    return {key: since.get(key, undone.get(edit_id or "")) for key, edit_id in rows}


def _edited_since(pair: Pair, changed_at: datetime | None) -> bool:
    return pair.written_at is not None and changed_at is not None and pair.written_at > changed_at


def _versions(project_id: str) -> list[DatasetVersion]:
    """The newest version of each dataset, and the newest one that can be trained on.

    Older ones are the past. Nobody corrects a pair in them.
    """
    try:
        versions = registry.get(Datasets).list_versions(project_id=project_id)
    except ModuleNotAvailableError:
        return []  # Without this module, there are no pairs.
    of_dataset: defaultdict[str, list[DatasetVersion]] = defaultdict(list)
    for version in sorted(versions, key=lambda it: it.number, reverse=True):
        kept = of_dataset[version.dataset_id]
        if not kept or not any(it.state is VersionState.FROZEN for it in kept):
            kept.append(version)
    return [
        it
        for kept in of_dataset.values()
        for number, it in enumerate(kept)
        if number == 0 or it.state is VersionState.FROZEN
    ]


def _pairs(versions: Iterable[DatasetVersion], chunk_ids: Sequence[str]) -> Iterator[Pair]:
    """Each row once, from the newest version that has it."""
    datasets = registry.get(Datasets)
    seen: set[tuple[str, str]] = set()
    for version, chunk_id in product(versions, chunk_ids):
        for row in datasets.iter_rows(version.id, chunk_id=chunk_id):
            if (row.row_id, chunk_id) not in seen:
                seen.add((row.row_id, chunk_id))
                yield _pair(version, row, chunk_id)


def _pair(version: DatasetVersion, row: DatasetRow, chunk_id: str) -> Pair:
    answer = row.chosen or row.messages[-1:]
    asked = row.messages if row.chosen else row.messages[:-1]
    return Pair(
        version=version,
        row_id=row.row_id,
        content_digest=row.content_digest,
        chunk_id=chunk_id,
        question=_text(message for message in asked if message.role == "user"),
        answer=_text(answer),
        written_at=row.written_at,
    )


def _text(messages: Iterable[Message]) -> str:
    return "\n\n".join(message.content for message in messages if message.content)
