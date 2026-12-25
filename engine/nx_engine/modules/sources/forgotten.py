"""Files whose names were deleted together with their originals, and how a sync knows them again.

The name of a file can be the name of a person. When that person has to go, the name goes from
every table, and digests stay: of the place, and of each content. They are made with the ID of
the project, so the same name gives another digest in another project. Whoever can read the
database and already has a name in mind can still check whether a digest fits to it. Without
that, a sync could not leave the file out.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable, Sequence

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.modules.sources.connectors.base import match_key, search_key
from nx_engine.modules.sources.models import (
    ComparisonRow,
    DecisionRow,
    DocumentRow,
    ForgottenRow,
    HeldRow,
    SourceRow,
    SyncEntryRow,
    SyncRow,
    UploadRow,
    VersionRow,
)

NEW_NAME = "Removed document"
"""What the app shows from then on."""
NOT_AGAIN = "This document was removed for good, with its name. The app does not take it in again."
IF_ANOTHER = "If this is another file, give it another name, then add it again."
_REMOVED = "This was removed together with the name of the document."


class Forgotten:
    """What a sync has to leave out, for one source."""

    def __init__(self, session: Session, project_id: str, source_id: str) -> None:
        self._project_id = project_id
        self._source_id = source_id
        rows = session.execute(
            select(ForgottenRow.digest, ForgottenRow.document_id).where(
                ForgottenRow.project_id == project_id
            )
        )
        self._documents = {digest: document_id for digest, document_id in rows}

    def at(self, item_id: str, path_key: str) -> bool:
        """Whether the file at this place was forgotten, whatever is in it by now."""
        return bool(self._documents) and any(
            _digest(self._project_id, *place) in self._documents
            for place in _places(self._source_id, item_id, path_key)
        )

    def inside(self, archive_id: str, inner: str) -> bool:
        return self._has("inside", archive_id, match_key(inner))

    def with_content(self, digest: str) -> str | None:
        """The forgotten document with this content, in any source of the project."""
        return self._documents.get(_digest(self._project_id, "content", digest))

    def _has(self, *parts: str) -> bool:
        return bool(self._documents) and _digest(self._project_id, *parts) in self._documents


def remember_place(
    session: Session, project_id: str, source_id: str, document_id: str, item_id: str, key: str
) -> None:
    """A forgotten file has another place now, where it can get another content later."""
    _remember(session, project_id, source_id, document_id, _places(source_id, item_id, key))


def remember_inside(
    session: Session, project_id: str, source_id: str, document_id: str, archive: str, inner: str
) -> None:
    place = ("inside", archive, match_key(inner))
    _remember(session, project_id, source_id, document_id, [place])


def forget_name(session: Session, row: DocumentRow) -> None:
    """Deletes the name and the path of a document from every table of this module, and who
    wrote it. Nothing happens when it was done before."""
    if row.is_forgotten:
        return
    versions = list(session.scalars(select(VersionRow).where(VersionRow.document_id == row.id)))
    paths = {row.path, *(version.path for version in versions)}
    contents = {version.digest for version in versions}
    archive = session.get(DocumentRow, row.archive_id) if row.archive_id is not None else None
    if archive is None:
        remember_place(session, row.project_id, row.source_id, row.id, row.item_id, row.path_key)
    else:
        inner = row.path.removeprefix(archive.path)
        remember_inside(session, row.project_id, row.source_id, row.id, archive.id, inner)
    _remember(
        session,
        row.project_id,
        row.source_id,
        row.id,
        [("content", digest) for digest in contents],
    )
    for version in versions:
        version.path = NEW_NAME
        version.source_version_label = version.changed_by = version.changed_by_name = None
    _forget_in_reports(session, row, paths)
    _forget_in_decisions(session, row)
    session.execute(
        delete(UploadRow).where(
            UploadRow.source_id == row.source_id,
            or_(
                UploadRow.path_key.in_([match_key(path) for path in paths]),
                UploadRow.digest.in_(contents),
            ),
        )
    )
    row.path = row.name = NEW_NAME
    row.name_key = search_key(NEW_NAME)
    row.folder = row.item_id = row.path_key = ""
    row.source_version = row.source_version_label = None
    row.url = row.author = row.access_note = None


def _forget_in_reports(session: Session, row: DocumentRow, paths: set[str]) -> None:
    syncs = select(SyncRow.id).where(SyncRow.source_id == row.source_id)
    session.execute(
        update(SyncEntryRow)
        .where(
            or_(
                SyncEntryRow.document_id == row.id,
                SyncEntryRow.sync_id.in_(syncs)
                & (SyncEntryRow.path.in_(paths) | SyncEntryRow.previous_path.in_(paths)),
            )
        )
        .values(path=NEW_NAME, previous_path=None, message=_REMOVED, next_step=None)
    )
    source = session.get(SourceRow, row.source_id)
    if source is not None and source.question is not None:
        examples = [path for path in source.question.get("examples", []) if path not in paths]
        source.question = {**source.question, "examples": examples}


def _forget_in_decisions(session: Session, row: DocumentRow) -> None:
    session.execute(
        update(DecisionRow).where(DecisionRow.document_id == row.id).values(about=None, reason=None)
    )
    for held in session.scalars(select(HeldRow).where(HeldRow.document_id == row.id)):
        held.changed_by = held.changed_by_name = None
        held.reasons = dict.fromkeys(held.reasons, _REMOVED)
        held.decision_reason = _REMOVED if held.decision_reason else None
    compared = select(ComparisonRow).where(ComparisonRow.project_id == row.project_id)
    for comparison in session.scalars(compared):
        if any(about["id"] == row.id for about in comparison.documents):
            comparison.documents = [
                {**about, "name": NEW_NAME} if about["id"] == row.id else about
                for about in comparison.documents
            ]


def _remember(
    session: Session,
    project_id: str,
    source_id: str,
    document_id: str,
    what: Iterable[Sequence[str]],
) -> None:
    for parts in what:
        session.merge(
            ForgottenRow(
                document_id=document_id,
                digest=_digest(project_id, *parts),
                project_id=project_id,
                source_id=source_id,
            )
        )


def _places(source_id: str, item_id: str, path_key: str) -> tuple[tuple[str, ...], ...]:
    return ("item", source_id, item_id), ("path", source_id, path_key)


def _digest(project_id: str, *parts: str) -> str:
    return hmac.new(project_id.encode(), json.dumps(parts).encode(), hashlib.sha256).hexdigest()


__all__ = [
    "IF_ANOTHER",
    "NEW_NAME",
    "NOT_AGAIN",
    "Forgotten",
    "forget_name",
    "remember_inside",
    "remember_place",
]
