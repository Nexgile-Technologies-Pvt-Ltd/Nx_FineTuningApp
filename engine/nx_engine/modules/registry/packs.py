"""Evidence packs: one signed ZIP file for every release (REG-6).

A pack is made in the same step as the decision, so there is no release without one. The
signature is in the comment at the end of the ZIP file and covers every byte before it. The
page ``check_evidence.html`` checks it without the app.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import re
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from html import escape
from io import BytesIO
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine import __version__
from nx_engine.contracts.registry import (
    GateDecision,
    GateRequest,
    InvalidVersionError,
    RegistryError,
)
from nx_engine.contracts.security import Actor, Audit, AuditCategory
from nx_engine.core.artifacts import FileState
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.cards import CardTexts
from nx_engine.modules.registry.evidence import CLOCK, ChartPart, Collector
from nx_engine.modules.registry.evidence_page import (
    evidence_page,
    facts,
    page,
    read_table,
    table,
    when,
)
from nx_engine.modules.registry.export_texts import folder_name
from nx_engine.modules.registry.gates import StoreRecord
from nx_engine.modules.registry.models import (
    ChartRow,
    DecisionRow,
    PackRow,
    StatusChangeRow,
    VersionRow,
)
from nx_engine.modules.registry.ports import (
    CHART,
    EVIDENCE_PACK,
    Clock,
    FileStore,
    OpenSession,
    one_line,
)
from nx_engine.modules.registry.signing import Seal, Signer

CHECK_PAGE = Path(__file__).with_name("check_evidence.html")
NOTES_FORMAT = "nx.evidence-notes/v1"
MAX_PICTURE = 3 * 1024 * 1024
MAX_TABLE = 1024 * 1024
MAX_CELL = 10_000
MAX_CHARTS = 50
_KIND = "evidence"
_PNG = b"\x89PNG\r\n\x1a\n"
_COMMENT = re.compile(rb"(nx\.evidence-(?:pack|notes)/v1) ([0-9a-f]{64}) ([0-9a-f]{128})\Z")
_COMMENT_MAX = 256


class PackNotFoundError(RegistryError):
    code = "registry.evidence_not_found"
    status = 404
    next_step = "Open the version, and choose one of its evidence packs."


class PackDamagedError(RegistryError):
    code = "registry.evidence_damaged"
    status = 409
    next_step = "Restore the file from a backup of this workspace."


# The signed file


def seal_archive(files: Mapping[str, str], purpose: str, seal: Seal) -> bytes:
    """A ZIP file whose comment is a signature over everything before the comment."""
    size = len(f"{purpose} {seal.public_key} ") + 128
    target = BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text.encode())
        archive.comment = b" " * size
    body = target.getvalue()[:-size]
    signature = seal.sign(purpose, hashlib.sha256(body).hexdigest())
    return body + f"{purpose} {seal.public_key} {signature}".encode()


@dataclass(frozen=True, slots=True, kw_only=True)
class SealedBy:
    purpose: str
    key_id: str

    @property
    def fingerprint(self) -> str:
        return crypto.fingerprint(self.key_id)


def check_archive(data: bytes) -> SealedBy | None:
    """Who signed this file, or None when one byte of it is not as it was."""
    found = _COMMENT.search(data[-_COMMENT_MAX:])
    if found is None:
        return None
    purpose, public, signature = (part.decode() for part in found.groups())
    digest = hashlib.sha256(data[: -len(found.group())]).hexdigest()
    if not crypto.is_valid(public, purpose, digest, signature):
        return None
    return SealedBy(purpose=purpose, key_id=crypto.key_id(public))


# The packs of a workspace


class EvidenceState(StrEnum):
    OK = "ok"
    CHANGED = "changed"
    MISSING = "missing"


@dataclass(frozen=True, slots=True, kw_only=True)
class PackNote:
    """Something that happened after the release. The pack itself never changes."""

    at: datetime
    what: str
    reason: str
    by: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Pack:
    id: str
    decision_id: str
    version_id: str
    file_name: str
    digest: str
    size_bytes: int
    key_id: str
    missing: tuple[str, ...]
    made_at: datetime
    state: EvidenceState
    notes: tuple[PackNote, ...]

    @property
    def fingerprint(self) -> str:
        return crypto.fingerprint(self.key_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class NewChart:
    chart_id: str
    title: str
    finding: str
    png_base64: str
    table_csv: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AttachedChart:
    id: str
    chart_id: str
    title: str
    finding: str
    attached_by: str
    attached_at: datetime


class NoteItem(ContractModel):
    at: datetime
    what: str
    reason: str
    by: str


class NotesFile(ContractModel):
    """The content of ``notes.json``."""

    format: str
    made_at: datetime
    made_with: str
    clock: str
    pack_id: str
    pack_sha256: str
    """Of the ZIP file that these notes belong to."""
    subject: str
    notes: list[NoteItem]


class Packs:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        files: FileStore,
        signer: Signer,
        collector: Collector,
        audit: Audit,
        who: Callable[[], Actor],
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._files = files
        self._signer = signer
        self._collector = collector
        self._audit = audit
        self._who = who
        self._clock = clock

    # Made with the decision

    def witness(self, request: GateRequest, texts: CardTexts) -> StoreRecord:
        """Collects the evidence now, and stores the pack together with the decision."""
        version_id = request.subjects[0].id
        collected = self._collector.collect(request)
        collected.charts = self._chart_parts(version_id)
        collected.card = texts
        seal = self._signer.seal()

        def store(session: Session, decision: GateDecision) -> None:
            content = collected.pack(new_id(), decision, self._clock())
            data = seal_archive(
                {
                    "evidence.html": evidence_page(content),
                    "evidence.json": content.model_dump_json(indent=2) + "\n",
                },
                crypto.EVIDENCE_PACK,
                seal,
            )
            subject = content.subject
            stem = folder_name(subject.line_name, subject.number)
            row = PackRow(
                id=content.id,
                decision_id=decision.id,
                version_id=version_id,
                file_name=f"evidence-{stem}-{content.made_at:%Y-%m-%d}.zip",
                digest=self._files.put(
                    BytesIO(data), _KIND, size=len(data), project_id=request.project_id
                ),
                size_bytes=len(data),
                key_id=seal.key_id,
                missing=[part.part for part in content.missing],
                made_at=content.made_at,
            )
            session.add(row)
            session.flush()
            self._files.use(
                row.digest,
                EVIDENCE_PACK,
                row.id,
                label=f"Evidence for {subject.line_name}, {subject.name}",
                file_name=row.file_name,
                project_id=request.project_id,
            )
            self._record(
                session,
                "registry.evidence_stored",
                row.id,
                {"version_id": version_id, "decision_id": decision.id, "sha256": row.digest},
                decision.decided_by,
            )

        return store

    # Look

    def list_packs(self, version_id: str) -> tuple[Pack, ...]:
        """The newest first."""
        with self._read() as session:
            rows = session.scalars(
                select(PackRow)
                .where(PackRow.version_id == version_id)
                .order_by(PackRow.made_at.desc(), PackRow.id.desc())
            ).all()
            found = [(row, _notes(session, row)) for row in rows]
            project_id = _project_of(session, version_id)
        return tuple(self._pack(row, notes, project_id) for row, notes in found)

    def get(self, pack_id: str) -> Pack:
        with self._read() as session:
            row = session.get(PackRow, pack_id)
            if row is None:
                raise PackNotFoundError(f"There is no evidence pack with the ID {pack_id}.")
            notes = _notes(session, row)
            project_id = _project_of(session, row.version_id)
        return self._pack(row, notes, project_id)

    def _pack(self, row: PackRow, notes: Sequence[PackNote], project_id: str | None) -> Pack:
        return Pack(
            id=row.id,
            decision_id=row.decision_id,
            version_id=row.version_id,
            file_name=row.file_name,
            digest=row.digest,
            size_bytes=row.size_bytes,
            key_id=row.key_id,
            missing=tuple(row.missing),
            made_at=row.made_at,
            state=self._state(row, project_id),
            notes=tuple(notes),
        )

    def _state(self, row: PackRow, project_id: str | None) -> EvidenceState:
        """An old pack stays valid with the public key of its time."""
        found = self._files.check(row.digest, project_id=project_id)
        if found is FileState.MISSING:
            return EvidenceState.MISSING
        if found is not FileState.OK:
            return EvidenceState.CHANGED
        with self._files.open(row.digest, project_id=project_id) as stream:
            signed = check_archive(stream.read())
        is_ours = signed is not None and signed.key_id == row.key_id
        return (
            EvidenceState.OK
            if is_ours and self._signer.is_own_key(row.key_id)
            else EvidenceState.CHANGED
        )

    def read(self, pack_id: str) -> tuple[Pack, bytes]:
        pack = self.get(pack_id)
        if pack.state is not EvidenceState.OK:
            problem = (
                "is not there any more" if pack.state is EvidenceState.MISSING else "was changed"
            )
            raise PackDamagedError(f"The file of this evidence pack {problem}.")
        with self._read() as session:
            project_id = _project_of(session, pack.version_id)
        with self._files.open(pack.digest, project_id=project_id) as stream:
            return pack, stream.read()

    def notes_file(self, pack_id: str) -> tuple[str, bytes]:
        """What happened after the release, signed now. It names the pack by its digest."""
        pack = self.get(pack_id)
        if not pack.notes:
            raise PackNotFoundError(
                "Nothing happened after this release, so there are no notes.",
                next_step="Save the evidence pack itself.",
            )
        subject = pack.file_name.removeprefix("evidence-").removesuffix(".zip")
        content = NotesFile(
            format=NOTES_FORMAT,
            made_at=self._clock(),
            made_with=f"Nx FineTuningApp {__version__}",
            clock=CLOCK,
            pack_id=pack.id,
            pack_sha256=pack.digest,
            subject=subject,
            notes=[
                NoteItem(at=it.at, what=it.what, reason=it.reason, by=it.by) for it in pack.notes
            ],
        )
        files = {
            "notes.html": _notes_page(content),
            "notes.json": content.model_dump_json(indent=2) + "\n",
        }
        data = seal_archive(files, crypto.EVIDENCE_NOTES, self._signer.seal())
        return f"notes-{subject}.zip", data

    # Charts that a person attached

    def attach(self, version_id: str, new: NewChart) -> AttachedChart:
        """The same chart again takes the place of the older one."""
        actor = self._who()
        picture = _picture(new.png_base64)
        if not new.title.strip() or not new.finding.strip():
            raise InvalidVersionError("A chart needs a title and a finding.")
        if len(new.table_csv.encode()) > MAX_TABLE:
            raise InvalidVersionError("The table of the chart is larger than 1 MB.")
        try:
            about, table = read_table(new.table_csv)
        except csv.Error as error:
            raise InvalidVersionError("The numbers of the chart are not a table.") from error
        # The limit of `csv` itself is one for the whole engine, and other parts change it.
        if any(len(cell) > MAX_CELL for row in [about, *table] for cell in row):
            raise InvalidVersionError("The numbers of the chart are not a table.")
        with self._session() as session:
            project_id = _project_of(session, version_id)
            if project_id is None:
                raise PackNotFoundError(f"There is no version with the ID {version_id}.")
            others = 0
            for chart in _chart_rows(session, version_id):
                if chart.chart_id == new.chart_id:
                    session.delete(chart)
                    self._files.release(CHART, chart.id)
                else:
                    others += 1
            if others >= MAX_CHARTS:
                raise InvalidVersionError(f"A version can have at most {MAX_CHARTS} charts.")
            row = ChartRow(
                id=new_id(),
                version_id=version_id,
                chart_id=new.chart_id,
                title=new.title.strip(),
                finding=new.finding.strip(),
                picture_digest=self._files.put(
                    BytesIO(picture), _KIND, size=len(picture), project_id=project_id
                ),
                table_csv=new.table_csv,
                attached_by=actor.name,
                attached_at=self._clock(),
            )
            session.add(row)
            session.flush()
            self._files.use(
                row.picture_digest,
                CHART,
                row.id,
                label=one_line(row.title),
                project_id=project_id,
            )
            self._record(
                session,
                "registry.chart_attached",
                version_id,
                {"chart": one_line(row.title), "chart_id": row.id},
                actor,
                object_type="version",
            )
            return _attached(row)

    def charts(self, version_id: str) -> tuple[AttachedChart, ...]:
        with self._read() as session:
            return tuple(_attached(row) for row in _chart_rows(session, version_id))

    def detach(self, chart_id: str) -> None:
        """Packs that were made before keep the chart."""
        actor = self._who()
        with self._session() as session:
            row = session.get(ChartRow, chart_id)
            if row is None:
                raise PackNotFoundError("This chart is not attached any more.")
            session.delete(row)
            self._files.release(CHART, chart_id)
            self._record(
                session,
                "registry.chart_detached",
                row.version_id,
                {"chart": one_line(row.title), "chart_id": row.id},
                actor,
                object_type="version",
            )

    def _chart_parts(self, version_id: str) -> list[ChartPart]:
        with self._read() as session:
            rows = list(_chart_rows(session, version_id))
            project_id = _project_of(session, version_id)
        parts = []
        for row in rows:
            with self._files.open(row.picture_digest, project_id=project_id) as stream:
                picture = base64.b64encode(stream.read()).decode()
            parts.append(
                ChartPart(
                    chart_id=row.chart_id,
                    title=row.title,
                    finding=row.finding,
                    png_base64=picture,
                    table_csv=row.table_csv,
                    attached_by=row.attached_by,
                    attached_at=row.attached_at,
                )
            )
        return parts

    def _record(
        self,
        session: Session,
        action: str,
        object_id: str,
        details: Mapping[str, str],
        actor: Actor,
        *,
        object_type: str = "evidence_pack",
    ) -> None:
        self._audit.record(
            action,
            object_type,
            object_id,
            dict(details),
            category=AuditCategory.APPROVAL,
            actor=actor,
            session=session,
        )


def _project_of(session: Session, version_id: str) -> str | None:
    return session.scalar(select(VersionRow.project_id).where(VersionRow.id == version_id))


def _chart_rows(session: Session, version_id: str) -> Sequence[ChartRow]:
    return session.scalars(
        select(ChartRow)
        .where(ChartRow.version_id == version_id)
        .order_by(ChartRow.attached_at, ChartRow.id)
    ).all()


def _attached(row: ChartRow) -> AttachedChart:
    return AttachedChart(
        id=row.id,
        chart_id=row.chart_id,
        title=row.title,
        finding=row.finding,
        attached_by=row.attached_by,
        attached_at=row.attached_at,
    )


def _picture(text: str) -> bytes:
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        data = b""
    if not data.startswith(_PNG):
        raise InvalidVersionError("The picture of the chart is not a PNG file.")
    if len(data) > MAX_PICTURE:
        raise InvalidVersionError("The picture of the chart is larger than 3 MB.")
    return data


def _notes(session: Session, row: PackRow) -> list[PackNote]:
    """What the registry knows about the time after the release."""
    decision = session.get_one(DecisionRow, row.decision_id)
    notes = [
        PackNote(
            at=change.at,
            what=f"The state changed from {_words(change.before)} to {_words(change.after)}, "
            f"with {change.traffic_after}% of the traffic.",
            reason=change.reason,
            by=change.actor_name,
        )
        for change in session.scalars(
            select(StatusChangeRow).where(
                StatusChangeRow.version_id == row.version_id,
                StatusChangeRow.at >= decision.decided_at,
            )
        )
    ]
    if decision.ended_at is not None:
        notes.append(
            PackNote(
                at=decision.ended_at,
                what="The release ended. This decision does not count any more.",
                reason=decision.end_reason or "",
                by=decision.ended_by or "",
            )
        )
    return sorted(notes, key=lambda note: note.at)


def _words(status: str) -> str:
    return status.replace("_", " ")


def _notes_page(content: NotesFile) -> str:
    title = f"After the release of {content.subject}"
    return page(
        title,
        [
            f"<h1>{escape(title)}</h1>",
            facts(
                ("Evidence pack", content.pack_id),
                ("SHA-256 of its ZIP file", content.pack_sha256),
                ("Made", when(content.made_at)),
                ("About the times", content.clock),
            ),
            table(
                ("When", "What happened", "Reason", "By"),
                ((when(it.at), it.what, it.reason, it.by) for it in content.notes),
            ),
            "<p>The evidence pack itself did not change. These notes are signed on their own.</p>",
        ],
    )
