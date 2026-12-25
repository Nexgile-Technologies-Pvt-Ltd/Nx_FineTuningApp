"""Which files of a project gave no text, and why (VIS-6).

``projects`` shows these numbers as the first step on the way from files to approved rows.
Files that are gone at their source, and files of a source that was disconnected, are not
counted, because they are not there to be found.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from sqlalchemy import ColumnElement, and_, func, or_, select

from nx_engine.contracts.projects import CountedUnit, LostItem, RowScope, RowStep, Stage, StepLoss
from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.extraction import NO_PARSER, NO_TEXT
from nx_engine.modules.sources.forget import ORIGINAL_DROPPED, SOURCE_REMOVED
from nx_engine.modules.sources.models import DocumentRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.states import CORRECTIONS, LOW_CONFIDENCE, NO_CONFIDENCE, SENT_BACK

STEP = "read"

_BY_CODE: dict[str, str] = {
    ProblemCode.OUTSIDE_RULES: "Left out by the rules of its source",
    LOW_CONFIDENCE: "Read with low confidence, waits for a person",
    NO_CONFIDENCE: "Read without a confidence value, waits for a person",
    CORRECTIONS: "Changed after a correction, waits for a person",
    SENT_BACK: "Sent back by a person, waits for a check",
    NO_TEXT: "No text found",
    NO_PARSER: "The document reader is not installed",
    ProblemCode.UNSUPPORTED: "Type of file that the app cannot read",
    ProblemCode.EMPTY: "Empty file",
    ProblemCode.PASSWORD: "Protected with a password",
    ProblemCode.PROTECTED: "Encrypted or blocked at its source",
    ProblemCode.TOO_LARGE: "Too large",
    ProblemCode.DAMAGED: "Damaged",
    ProblemCode.NOT_PARSED: "The document reader could not make sense of it",
    ProblemCode.TOO_SLOW: "Took too long to read",
    ProblemCode.ARCHIVE_LIMIT: "Archive that was not read to its end",
    ProblemCode.NO_PERMISSION: "The app is not allowed to read it",
    ProblemCode.LOCKED: "Open in another program",
    ProblemCode.CHANGING: "Changed while it was read",
    ProblemCode.GONE: "Deleted while the sync ran",
    ProblemCode.CHECKED_OUT: "Checked out, or not published yet",
    ProblemCode.ARCHIVED: "In an archive of its source",
    ProblemCode.ONLINE_ONLY: "Only online, and not on this computer",
    ProblemCode.CONNECTION: "The connection broke",
    ProblemCode.LINK: "Link to another file",
    ProblemCode.LINK_OUTSIDE: "Link to a place outside the source",
    ProblemCode.SYSTEM_FILE: "Hidden, temporary or system file",
    ProblemCode.NOT_A_FILE: "Not a file",
}
_BY_STATE: dict[str, str] = {
    DocumentState.EXCLUDED: "Left out by a person",
    DocumentState.HELD: "Held back as unusual",
    DocumentState.SKIPPED: "Could not be fetched",
    DocumentState.NEEDS_REVIEW: "Waits for a person",
    DocumentState.STORED: "Not read yet",
    DocumentState.LISTED: "Not fetched yet",
}
_REASONS = {**_BY_CODE, **_BY_STATE}


def read_step(ports: Ports, scope: RowScope) -> RowStep | None:
    """The sources belong to the project, so every line and version gets these numbers."""
    counted = select(DocumentRow.state, DocumentRow.state_code, func.count()).where(
        *_found(scope.project_id)
    )
    with ports.read_session() as session:
        rows = session.execute(counted.group_by(DocumentRow.state, DocumentRow.state_code)).all()
    if not rows:
        return None
    losses: Counter[str] = Counter()
    for state, code, count in rows:
        # `curation` keeps working with what it made before an original was deleted.
        if state != DocumentState.READY and code != ORIGINAL_DROPPED:
            losses[code if code in _BY_CODE else state] += count
    return RowStep(
        id=STEP,
        stage=Stage.CONNECT,
        title="Read documents",
        unit=CountedUnit.DOCUMENT,
        start=sum(count for *_, count in rows),
        losses=[
            StepLoss(id=key, reason=words, count=losses[key])
            for key, words in _REASONS.items()
            if losses[key]
        ],
        screen_path=f"/sources/documents?project={scope.project_id}",
    )


def lost_files(
    ports: Ports, scope: RowScope, loss_id: str, *, after: str | None, limit: int
) -> Sequence[LostItem]:
    if loss_id not in _REASONS:
        return []
    if loss_id in _BY_CODE:
        because: ColumnElement[bool] = DocumentRow.state_code == loss_id
    else:
        code = DocumentRow.state_code
        others = [*_BY_CODE, ORIGINAL_DROPPED]
        because = and_(DocumentRow.state == loss_id, or_(code.is_(None), code.not_in(others)))
    found = select(DocumentRow).where(*_found(scope.project_id), because)
    if after is not None:
        found = found.where(DocumentRow.id > after)
    with ports.read_session() as session:
        return [
            LostItem(
                id=row.id,
                name=row.name,
                reasons=[(row.state_reason or _REASONS[loss_id]).rstrip(".")],
                screen_path=None
                if row.is_archive
                else f"/sources/documents/{row.id}?project={scope.project_id}",
            )
            for row in session.scalars(found.order_by(DocumentRow.id).limit(limit))
        ]


def _found(project_id: str) -> tuple[ColumnElement[bool], ...]:
    code = DocumentRow.state_code
    return (
        DocumentRow.project_id == project_id,
        DocumentRow.state != DocumentState.DELETED,
        or_(code.is_(None), code != SOURCE_REMOVED),
        # An archive counts through the files in it, unless it could not be opened.
        or_(DocumentRow.is_archive.is_(False), DocumentRow.state == DocumentState.SKIPPED),
    )
