"""Lets a time limit end the files of a model version (ADM-10). `security` has the rules and the
certificate, see `Keeper` in its contract.

The time of a version begins on the day on which it stopped answering users, or was registered when it
never did. A version in service has no such day, so no time limit asks for it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import datetime

from sqlalchemy import select

from nx_engine.contracts.registry import (
    FileRole,
    Health,
    Registry,
    VersionInUseError,
    VersionNotFoundError,
    VersionStatus,
    weights_digest,
)
from nx_engine.contracts.security import DataKind, StillInUseError, StoredItem
from nx_engine.modules.registry.models import VersionRow
from nx_engine.modules.registry.ports import FileStore, OpenSession

REASON = "Their time limit was over. The certificate is under Security, Time limits."
_OUT_OF_SERVICE = (VersionStatus.CANDIDATE, VersionStatus.RETIRED)
_WEIGHTS = (FileRole.ADAPTER, FileRole.WEIGHTS)
_AT_ONCE = 100


class WeightsKeeper:
    module = "registry"
    kinds: Sequence[DataKind] = (DataKind.WEIGHTS,)

    def __init__(
        self,
        registry: Registry,
        read_session: OpenSession,
        files: FileStore,
        line_name: Callable[[str], str],
    ) -> None:
        self._registry = registry
        self._read = read_session
        self._files = files
        self._line_name = line_name

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        after = ""
        while True:
            with self._read() as session:
                found = session.scalars(
                    select(VersionRow)
                    .where(
                        VersionRow.project_id == project_id,
                        VersionRow.id > after,
                        VersionRow.health != Health.DELETED,
                        VersionRow.status.in_(_OUT_OF_SERVICE),
                        VersionRow.status_changed_at < moment,
                    )
                    .order_by(VersionRow.id)
                    .limit(_AT_ONCE)
                ).all()
                items = [self._item(kind, row) for row in found]
            yield from items
            if len(items) < _AT_ONCE:
                return
            after = items[-1].id

    def _item(self, kind: DataKind, row: VersionRow) -> StoredItem:
        weights = {f.name: f.digest for f in row.files if f.role in _WEIGHTS}
        return StoredItem(
            kind=kind,
            id=row.id,
            name=f"{self._line_name(row.line_id)}, v{row.number}",
            project_id=row.project_id,
            since=row.status_changed_at,
            digest=next(iter(weights.values())) if len(weights) == 1 else weights_digest(weights),
        )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        try:
            self._registry.delete_files(item.id, reason=REASON, although_in_use=although_in_use)
        except VersionNotFoundError:
            return
        except VersionInUseError as error:
            raise StillInUseError(error.detail) from error

    def left_of(self, item: StoredItem) -> Sequence[str]:
        """Only what the registry has. Whoever made a copy, such as a converted one, looks for it
        with a keeper of its own."""
        try:
            version = self._registry.get(item.id)
        except VersionNotFoundError:
            return ()
        left = []
        for file in version.files:
            if self._files.exists(file.digest, project_id=version.project_id):
                found = self._files.users(file.digest, project_id=version.project_id)
                users = ", ".join(f"“{use.label}”" for use in found)
                left.append(
                    f"The file {file.name}, because {users} needs it too."
                    if users
                    else f"The file {file.name}. The app deletes it within a few days."
                )
        return left
