"""The keepers of this module: the activity log, and what other modules let everybody delete.

A module that registers a keeper of its own for documents or dataset versions takes the place of the one
here. See `Retention.register` in the contract.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from nx_engine.contracts.datasets import (
    Datasets,
    VersionInUseError,
    VersionNotFoundError,
    VersionState,
)
from nx_engine.contracts.registry import TAKES_TRAFFIC, Direction, NodeKind, Registry
from nx_engine.contracts.security import DataKind, StillInUseError, StoredItem
from nx_engine.contracts.sources import (
    DocumentFilter,
    DocumentNotFoundError,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import registry
from nx_engine.modules.security.audit.service import AuditService

_log = logging.getLogger(__name__)

REASON: Final = "Its time limit was over. The certificate is under Security, Time limits."
_PASSAGES: Final = (
    "Passages with its text can still be in Curation, which cannot delete them by a time limit yet."
)
_NOT_LOOKED: Final = "The app could not look for {what}. The log of the engine says why."


class DocumentKeeper:
    """The time begins when the app saw a document for the last time where it comes from. So what is still
    there does not go, and an uploaded file goes that long after its upload."""

    module = "sources"
    kinds: Sequence[DataKind] = (DataKind.DOCUMENT,)

    def __init__(
        self, deleted: Callable[[StoredItem], bool], passages_go: Callable[[], bool]
    ) -> None:
        """`passages_go`: whether `curation` has a keeper that deletes and looks for the passages."""
        self._deleted = deleted
        self._passages_go = passages_go

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        wanted = DocumentFilter(project_id=project_id, states=())
        for document in iter_documents(registry.get(Sources), wanted):
            if document.last_seen_at >= moment or document.digest is None:
                continue
            item = StoredItem(
                kind=kind, id=document.id, name=document.name, project_id=project_id,
                since=document.last_seen_at, digest=document.digest,
            )  # fmt: skip
            if not self._deleted(item):
                yield item

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        try:
            registry.get(Sources).drop_original(item.id, reason=REASON)
        except DocumentNotFoundError:
            return

    def left_of(self, item: StoredItem) -> Sequence[str]:
        """`curation` lists only passages that may be used for training, and these are not. So nobody can
        count them from here."""
        passages = [] if self._passages_go() else [_PASSAGES]
        return [
            *_look("its text", _text, item),
            *passages,
            *_look("rows made from it", _rows, item),
        ]


def _look(
    what: str, search: Callable[[StoredItem], Sequence[str]], item: StoredItem
) -> Sequence[str]:
    """A search that did not run has found nothing out, and the certificate says that."""
    try:
        return search(item)
    except Exception as error:
        _log.warning("Nobody could look for %s of %s (%s).", what, item.id, type(error).__name__)
        return [_NOT_LOOKED.format(what=what)]


def _text(item: StoredItem) -> Sequence[str]:
    try:
        registry.get(Sources).get_text(item.id, allow_unchecked=True)
    except SourcesError:
        return ()
    return ["The text of the document."]


def _rows(item: StoredItem) -> Sequence[str]:
    return [
        f"{_count(use.row_count, 'row')} in version {use.number} of the dataset “{use.dataset_name}”, which has "
        "a time limit of its own."
        for use in registry.get(Datasets).document_uses(item.id)
    ]


def _count(number: int, what: str) -> str:
    return f"1 {what}" if number == 1 else f"{number:,} {what}s"


class DatasetKeeper:
    """The time begins when a version is frozen. A draft still changes, so it does not count."""

    module = "datasets"
    kinds: Sequence[DataKind] = (DataKind.DATASET,)

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        for version in registry.get(Datasets).list_versions(project_id=project_id):
            if (
                version.state is VersionState.FROZEN
                and version.frozen_at
                and version.frozen_at < moment
            ):
                yield StoredItem(
                    kind=kind, id=version.id, name=f"{version.dataset_name}, version {version.number}",
                    project_id=project_id, since=version.frozen_at, digest=version.digest,
                )  # fmt: skip

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        """`datasets` never deletes a version while something uses it, also when a person wants it."""
        try:
            registry.get(Datasets).delete_version(item.id)
        except VersionNotFoundError:
            return
        except VersionInUseError as error:
            live = " ".join(_look("live models", _live_models, item))
            raise StillInUseError(f"{error.detail} {live}".strip()) from error

    def left_of(self, item: StoredItem) -> Sequence[str]:
        return _look("its rows", _version, item)


def _live_models(item: StoredItem) -> Sequence[str]:
    versions = registry.get(Registry)
    trace = versions.trace(
        item.id, Direction.FORWARD, kind=NodeKind.DATASET_VERSION, only=(NodeKind.VERSION,)
    )
    return [
        f"“{node.label}” was trained on it and answers requests now."
        for node in trace.nodes
        if not node.deleted and versions.get(node.id).status in TAKES_TRAFFIC
    ]


def _version(item: StoredItem) -> Sequence[str]:
    try:
        registry.get(Datasets).get_version(item.id)
    except VersionNotFoundError:
        return ()
    return ["The version with its rows."]


class ActivityLogKeeper:
    """The activity log goes in whole months, from its beginning, because its entries are a chain. The time of
    a month begins when it is over. The deletion stops in front of the first entry that a legal hold protects
    or that a SIEM still waits for."""

    module = "security"
    kinds: Sequence[DataKind] = (DataKind.LOG,)

    def __init__(self, audit: AuditService, stops: Callable[[], Sequence[int]]) -> None:
        """`stops` gives the last entries that may go for other reasons than their age."""
        self._audit = audit
        self._stops = stops

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is not None:
            return
        month = moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last, first = self._audit.last_before(month), self._audit.first_number()
        until = min([last.number if last else 0, *self._stops()])
        if until >= first and (entry := next(iter(self._audit.after(until - 1, limit=1)), None)):
            over = (entry.at.replace(day=1) + timedelta(days=32)).replace(
                day=1, hour=0, minute=0, second=0, microsecond=0
            )
            yield StoredItem(
                kind=kind, id=f"{first}-{until}",
                name=f"Entries {first:,} to {until:,} of the activity log, until {entry.at:%d %B %Y}",
                project_id=None, since=over, digest=entry.digest,
            )  # fmt: skip

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        self._audit.remove_until(int(item.id.partition("-")[2]))

    def left_of(self, item: StoredItem) -> Sequence[str]:
        until = int(item.id.partition("-")[2])
        first = next(iter(self._audit.after(0, limit=1)), None)
        return [f"Entries from number {first.number:,}."] if first and first.number <= until else ()
