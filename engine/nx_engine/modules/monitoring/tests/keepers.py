"""What the modules register with `security`, so that it can delete their data for good."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from datetime import datetime

from nx_engine.contracts.datasets import Datasets, VersionNotFoundError
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import DataKind, Security, StoredItem
from nx_engine.contracts.sources import Sources

WHY = "It has to go."


class Keeper:
    """The rules about time limits are not played here."""

    def __init__(
        self,
        module: str,
        kind: DataKind,
        delete: Callable[[str], object],
        left: Callable[[str], Sequence[str]] = lambda _: (),
    ) -> None:
        self.module = module
        self.kinds: Sequence[DataKind] = (kind,)
        self._delete = delete
        self._left = left

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        return iter(())

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        with suppress(VersionNotFoundError):  # nothing left to delete is not an error
            self._delete(item.id)

    def left_of(self, item: StoredItem) -> Sequence[str]:
        return self._left(item.id)


def register(security: Security, sources: Sources, datasets: Datasets, registry: Registry) -> None:
    for keeper in (
        Keeper("sources", DataKind.DOCUMENT, lambda id: sources.drop_original(id, reason=WHY)),
        # A test can put another method in its place, so it is looked up at each call.
        Keeper(
            "datasets",
            DataKind.DATASET,
            lambda id: datasets.delete_version(id, although_in_use=True),
        ),
        Keeper(
            "registry",
            DataKind.WEIGHTS,
            lambda id: registry.delete_files(id, reason=WHY, although_in_use=True),
        ),
    ):
        security.retention.register(keeper)
