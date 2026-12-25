"""What is held back, and until when (SRC-10).

A document that is new to the app gets the state ``held``. A document that was in use keeps its
earlier version, and the new one waits beside it. In both cases ``DocumentRow.held_version`` names
the version that nothing may use. ``states.settle`` refuses to make it ready.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.connectors.base import Person
from nx_engine.modules.sources.models import DocumentRow, HeldRow, VersionRow
from nx_engine.modules.sources.states import keep_waiting, settle_again
from nx_engine.modules.sources.versions import use_version

_IN_USE = frozenset(
    {DocumentState.READY.value, DocumentState.NEEDS_REVIEW.value, DocumentState.STORED.value}
)


class HeldState(StrEnum):
    HELD = "held"
    RELEASED = "released"
    REJECTED = "rejected"
    REPLACED = "replaced"
    """The file changed again before anybody had decided."""


def is_in_use(row: DocumentRow) -> bool:
    """Whether its version can stay in use while a newer one is held back."""
    return row.digest is not None and not row.is_archive and row.state in _IN_USE


def hold(
    session: Session,
    row: DocumentRow,
    version: VersionRow,
    reasons: Mapping[str, str],
    now: datetime,
    *,
    person: Person | None,
    sync_id: str,
    stays: VersionRow | None,
) -> HeldRow:
    """Nothing uses ``version`` from now on, until a person has decided.

    ``stays`` is the version that the document keeps meanwhile. Without one, the whole
    document waits.
    """
    close_open(session, row, now)
    row.held_version = version.version
    if stays is None:
        if row.version != version.version:
            use_version(row, version)
        keep_waiting(row, now, " ".join(reasons.values()))
    elif row.version != stays.version:
        use_version(row, stays)
        settle_again(session, row, now)
    held = HeldRow(
        project_id=row.project_id,
        source_id=row.source_id,
        sync_id=sync_id,
        document_id=row.id,
        version=version.version,
        digest=version.digest,
        previous_version=stays.version if stays is not None else None,
        reasons=dict(reasons),
        changed_by=person.key if person else None,
        changed_by_name=person.name if person else None,
        state=HeldState.HELD,
        held_at=now,
    )
    session.add(held)
    return held


def close_open(session: Session, row: DocumentRow, now: datetime) -> None:
    """The file at the source is another one again, so nobody has to decide any more."""
    if row.held_version is None:
        return
    row.held_version = None
    found = select(HeldRow).where(HeldRow.document_id == row.id, HeldRow.state == HeldState.HELD)
    for held in session.scalars(found):
        held.state = HeldState.REPLACED
        held.decided_at = now


def ask_again(session: Session, row: DocumentRow, now: datetime) -> None:
    """A person takes back a document that was rejected. It still needs a decision."""
    newest = _newest(session, HeldRow.document_id == row.id)
    if newest is not None:
        newest.state = HeldState.HELD
        newest.held_at = now
        newest.decided_at = newest.decided_by = newest.decision_reason = None
    keep_waiting(row, now, " ".join(newest.reasons.values()) if newest is not None else None)


def was_not_released(session: Session, source_id: str, digest: str) -> bool:
    """Whether this content was held back at this source, and nobody has released it since."""
    newest = _newest(session, HeldRow.source_id == source_id, HeldRow.digest == digest)
    return newest is not None and newest.state != HeldState.RELEASED


def was_released(session: Session, version: VersionRow) -> bool:
    newest = _newest(
        session,
        HeldRow.document_id == version.document_id,
        HeldRow.version == version.version,
    )
    return newest is not None and newest.state == HeldState.RELEASED


def _newest(session: Session, *conditions: ColumnElement[bool]) -> HeldRow | None:
    found = select(HeldRow).where(*conditions).order_by(HeldRow.id.desc()).limit(1)
    return session.scalars(found).first()
