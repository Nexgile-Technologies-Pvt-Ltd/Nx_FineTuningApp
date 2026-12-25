"""Deletes for good what a person decided about (MON-9).

``security`` does it with the keepers of all modules, and has the legal holds, the certificate and
the backups.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass

from nx_engine.contracts.security import (
    BackupsHold,
    DataKind,
    DeletionResult,
    Security,
    StoredItem,
)
from nx_engine.contracts.sources import DocumentNotFoundError, Sources


@dataclass(frozen=True, slots=True, kw_only=True)
class Erased:
    item: StoredItem
    is_deleted: bool
    left: tuple[str, ...] = ()
    """What can still be found of it, in plain sentences."""
    problem: str | None = None
    certificate_id: str | None = None


class Eraser:
    def __init__(self, security: Security, sources: Sources) -> None:
        self._security = security
        self._sources = sources

    def delete(
        self, items: Sequence[StoredItem], *, why: str, forget_names: bool = False
    ) -> list[Erased]:
        """What something still uses goes too, because a person has seen that and decided it.
        With ``forget_names``, the names, folders and authors of the documents go as well, because
        they can name the person. Raises UnderHoldError before anything is deleted."""
        if not items:
            return []
        done = self._security.retention.delete_now(items, why=why, although_in_use=True)
        for item in items:
            if forget_names and item.kind is DataKind.DOCUMENT:
                with suppress(DocumentNotFoundError):
                    self._sources.drop_original(item.id, reason=why, forget_name=True)
        return _together(items, done)

    def backups(self) -> BackupsHold:
        return self._security.retention.backups()


def _together(items: Sequence[StoredItem], done: DeletionResult) -> list[Erased]:
    """Several keepers can answer for one item, such as `sources` and `curation` for a document."""
    found = []
    for item in items:
        own = [it for it in done.items if it.item.id == item.id and it.item.kind == item.kind]
        problems = [it.problem for it in own if it.problem]
        found.append(
            Erased(
                item=item,
                is_deleted=bool(own) and all(it.deleted for it in own),
                left=tuple(says for it in own for says in it.left),
                problem=" ".join(problems) or (None if own else "Nobody could delete it."),
                certificate_id=done.certificate_id,
            )
        )
    return found
