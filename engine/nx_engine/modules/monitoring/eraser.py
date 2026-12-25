"""Deletes for good what a person decided about (MON-9).

``security`` has the keepers of all modules, the legal holds and the certificate. A deletion of
chosen items through it is asked for on
https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/20. Until it is there, the
three modules that own the data are called directly, and the report says what that leaves behind.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.datasets import VersionNotFoundError as DatasetGoneError
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import DataKind, Security, StoredItem, UnderHoldError
from nx_engine.contracts.sources import DocumentNotFoundError, Sources

_PASSAGES = "Its passages in Curation. The app cannot delete them on request yet."


@dataclass(frozen=True, slots=True, kw_only=True)
class Erased:
    item: StoredItem
    is_deleted: bool
    left: tuple[str, ...] = ()
    """What can still be found of it, in plain sentences."""
    problem: str | None = None
    certificate_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class InBackups:
    says: str
    until: datetime | None
    """None: nobody knows the day."""


class Eraser:
    def __init__(
        self, security: Security, sources: Sources, datasets: Datasets, registry: Registry
    ) -> None:
        self._security = security
        self._sources = sources
        self._datasets = datasets
        self._registry = registry

    def delete(
        self, items: Sequence[StoredItem], *, why: str, forget_names: bool = False
    ) -> list[Erased]:
        """What something still uses goes too, because a person has seen that and decided it.
        With ``forget_names``, the names, folders and authors of the documents go as well, because
        they can name the person. Raises UnderHoldError before anything is deleted."""
        if not items:
            return []
        retention: Any = self._security.retention
        if hasattr(retention, "delete_now"):
            done = retention.delete_now(items, why=why, although_in_use=True)
            for item in items:
                if forget_names and item.kind is DataKind.DOCUMENT:
                    with suppress(DocumentNotFoundError):
                        self._sources.drop_original(item.id, reason=why, forget_name=True)
            return _together(items, done)
        for item in items:
            self._security.retention.refuse_held(project_id=item.project_id, object_id=item.id)
        return [self._directly(item, why, forget_names) for item in items]

    def _directly(self, item: StoredItem, why: str, forget_names: bool) -> Erased:
        left: tuple[str, ...] = ()
        try:
            if item.kind is DataKind.DOCUMENT:
                self._sources.drop_original(item.id, reason=why, forget_name=forget_names)
                left = (_PASSAGES,)
            elif item.kind is DataKind.DATASET:
                self._datasets.delete_version(item.id)
            else:
                self._registry.delete_files(item.id, reason=why, although_in_use=True)
        except (DocumentNotFoundError, DatasetGoneError):
            pass  # it went in this moment, which is what we want
        except UnderHoldError:
            raise
        except Exception as error:
            detail = getattr(error, "detail", None)
            if detail is None:
                raise
            return Erased(item=item, is_deleted=False, problem=str(detail))
        return Erased(item=item, is_deleted=True, left=left)

    def backups(self) -> InBackups:
        retention: Any = self._security.retention
        if hasattr(retention, "backups"):
            found = retention.backups()
            return InBackups(says=found.says, until=found.until)
        return InBackups(
            says="Backups from before this day can still hold it. The app cannot say yet until when. "
            "Look at the backups under Health.",
            until=None,
        )


def _together(items: Sequence[StoredItem], done: Any) -> list[Erased]:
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
