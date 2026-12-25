"""The real ``sources`` module: the contract for others, and the calls of its screens."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, BinaryIO, cast

from sqlalchemy import ColumnElement, Select, delete, func, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import ProjectNotFoundError
from nx_engine.contracts.registry import GateOpenError
from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    Document,
    DocumentAccess,
    DocumentChange,
    DocumentFilter,
    DocumentList,
    DocumentLocation,
    DocumentNotFoundError,
    DocumentPage,
    DocumentState,
    DocumentText,
    InvalidCursorError,
    PageImage,
    PageNotFoundError,
    Sources,
    SourcesError,
    TextNotAvailableError,
)
from nx_engine.core import registry
from nx_engine.core.ids import new_id
from nx_engine.modules.sources import filetypes, forgotten
from nx_engine.modules.sources.approval import question
from nx_engine.modules.sources.archives import clean_path
from nx_engine.modules.sources.comparison import Comparisons
from nx_engine.modules.sources.connect import (
    UPLOADS,
    InvalidInputError,
    addresses,
    check_settings,
)
from nx_engine.modules.sources.connections import Connections
from nx_engine.modules.sources.connectors.base import (
    Connector,
    Place,
    ReadStream,
    match_key,
    search_key,
)
from nx_engine.modules.sources.connectors.uploads import Upload, UploadsConnector
from nx_engine.modules.sources.extraction import WAITS
from nx_engine.modules.sources.forget import (
    ORIGINAL_DROPPED,
    SOURCE_REMOVED,
    delete_files,
    drop_versions,
)
from nx_engine.modules.sources.held import close_open
from nx_engine.modules.sources.holding import Holding
from nx_engine.modules.sources.languages import ReadingChoice
from nx_engine.modules.sources.models import (
    DocumentRow,
    PreviewRow,
    SourceRow,
    SyncEntryRow,
    SyncRow,
    UploadRow,
    VersionRow,
)
from nx_engine.modules.sources.ports import (
    ARTIFACT_DOCUMENT,
    JOB_READ,
    JOB_SYNC,
    JobNow,
    Ports,
)
from nx_engine.modules.sources.preview import Scope
from nx_engine.modules.sources.previews import NoPreviewError, Previews
from nx_engine.modules.sources.problems import readable_size
from nx_engine.modules.sources.project import SourcesOfAProject
from nx_engine.modules.sources.reader_server import ReaderServer
from nx_engine.modules.sources.reading import Reading, as_page, as_text, from_json
from nx_engine.modules.sources.render import render_pdf_page
from nx_engine.modules.sources.review import Review
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.schedule import Schedule
from nx_engine.modules.sources.sharing import Entered, Sharing
from nx_engine.modules.sources.signin import SignIn
from nx_engine.modules.sources.sync import (
    Limits,
    Progress,
    Syncer,
    SyncState,
    has_content,
    leave_out,
)

log = logging.getLogger(__name__)

MAX_NAME_LENGTH = 200
KEEP_ENTRIES = timedelta(days=90)
_BLOCK_BYTES = 1024 * 1024
"""How long the list of files of a report is kept (proposed)."""
_SHOWN_BY_BROWSERS = frozenset({filetypes.PNG, filetypes.JPEG, filetypes.WEBP, filetypes.BMP})


class SourceNotFoundError(SourcesError):
    code = "sources.source_not_found"
    status = 404


class SyncNotFoundError(SourcesError):
    code = "sources.sync_not_found"
    status = 404


class NotAllowedHereError(SourcesError):
    code = "sources.not_allowed_here"
    status = 409


class KnownFiles(StrEnum):
    """What happens to documents that new rules leave out."""

    KEEP = "keep"
    """They stay in use as they are, and are not brought up to date any more."""
    EXCLUDE = "exclude"
    """They are not used any more. Their versions stay readable for what was made of them."""


class KnownFilesError(SourcesError):
    code = "sources.known_files_outside_rules"
    status = 409


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class Original:
    name: str
    size_bytes: int
    blocks: Iterator[bytes]


class SourcesService:
    """Keeps the promises of ``nx_engine.contracts.sources.Sources``, and more."""

    is_fake = False

    def __init__(self, ports: Ports, *, limits: Limits | None = None) -> None:
        self._ports = ports
        self._limits = limits or Limits()
        self.connections = Connections(ports)
        self._previews = Previews(ports, self.connections, self._limits.file_bytes)
        self.server = ReaderServer(ports)
        """The server that reads documents, when the company runs one."""
        self.review = Review(ports, self.start_reading, self.server)
        """The queue of doubtful documents, and what a person decides about them."""
        self.holding = Holding(ports, self.start_reading)
        """What was held back as unusual, and what a person decides about it."""
        self.comparisons = Comparisons(ports, self.server)
        """The same documents, read by two readers."""
        self.sharing = Sharing(ports)
        """Who may see each document, and what a person entered about it."""
        self.of_a_project = SourcesOfAProject(ports, self._previews, self.connections)

    def now(self) -> datetime:
        return self._ports.now()

    # The contract

    def list_documents(
        self,
        filter: DocumentFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DocumentList:
        return self._list(_conditions(filter or DocumentFilter()), cursor, limit)

    def _list(
        self, conditions: Iterable[ColumnElement[bool]], cursor: str | None, limit: int
    ) -> DocumentList:
        found = select(DocumentRow).where(*conditions)
        with self._ports.read_session() as session:
            rows, next_cursor = _page(session, found, DocumentRow.id, cursor, limit)
            names = _source_names(session, rows)
            places = self._other_places(session, rows)
        return DocumentList(
            tuple(_document(row, names[row.source_id], places[row.id]) for row in rows),
            next_cursor,
        )

    def list_waiting(
        self,
        project_id: str,
        *,
        code: str | None = None,
        source_id: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DocumentList:
        """The documents that a person has to look at, see ``review``."""
        wanted = DocumentFilter(
            project_id=project_id,
            source_ids=(source_id,) if source_id else (),
            states=(DocumentState.NEEDS_REVIEW,),
        )
        conditions = _conditions(wanted)
        if code is not None:
            conditions.append(DocumentRow.state_code == code)
        return self._list(conditions, cursor, limit)

    def get_document(self, document_id: str, *, version: int | None = None) -> Document:
        with self._ports.read_session() as session:
            row = _get_document(session, document_id)
            name = _source_names(session, [row])[row.source_id]
            places = self._other_places(session, [row])[row.id]
            if version is None or version == row.version:
                return _document(row, name, places)
            return _document(row, name, (), _get_version(session, row, version))

    def get_text(
        self,
        document_id: str,
        *,
        version: int | None = None,
        allow_unchecked: bool = False,
    ) -> DocumentText:
        row, found, reading = self._open_reading(document_id, version, allow_unchecked)
        return as_text(
            reading,
            document_id=row.id,
            version=found.version,
            digest=found.digest,
            corrected=found.corrected,
        )

    def get_page(
        self,
        document_id: str,
        n: int,
        *,
        version: int | None = None,
        allow_unchecked: bool = False,
    ) -> DocumentPage:
        row, found, reading = self._open_reading(document_id, version, allow_unchecked)
        _check_page(row.name, n, len(reading.pages))
        return as_page(reading, n, document_id=row.id, version=found.version)

    def get_page_image(
        self, document_id: str, n: int, *, version: int | None = None, width: int = 1200
    ) -> PageImage | None:
        if not 1 <= width <= 4000:
            raise InvalidInputError("The width has to be from 1 to 4,000.", "Choose another width.")
        with self._ports.read_session() as session:
            row = _get_document(session, document_id)
            if row.version == 0 and version is None:
                return None
            found = _get_version(session, row, row.version if version is None else version)
        if row.state_code == ORIGINAL_DROPPED:
            return None
        if found.media_type == filetypes.PDF:
            with self._ports.artifacts.open(found.digest) as file:
                if found.page_count is not None:
                    _check_page(row.name, n, found.page_count)
                return render_pdf_page(file, n, width)
        if found.media_type not in filetypes.IMAGES:
            return None
        reading = self._load_reading(found.text_digest) if found.text_digest else None
        _check_page(row.name, n, len(reading.pages) if reading else 1)
        page = reading.pages[n - 1] if reading else None
        size = (round(page.width), round(page.height)) if page else (0, 0)
        if page is not None and page.image_digest is not None:
            digest, media_type = page.image_digest, filetypes.PNG
        elif found.media_type in _SHOWN_BY_BROWSERS:
            digest, media_type = found.digest, found.media_type
        else:
            return None
        with self._ports.artifacts.open(digest) as file:
            return PageImage(file.read(), media_type, *size)

    def open_original(self, document_id: str, *, version: int | None = None) -> Original:
        """The file as it came from its source."""
        with self._ports.read_session() as session:
            row = _get_document(session, document_id)
            if row.version == 0 or row.state_code == ORIGINAL_DROPPED:
                raise _not_available(row)
            found = _get_version(session, row, row.version if version is None else version)

        def blocks() -> Iterator[bytes]:
            with self._ports.artifacts.open(found.digest) as file:
                while block := file.read(_BLOCK_BYTES):
                    yield block

        return Original(found.path.rpartition("/")[2], found.size_bytes, blocks())

    def get_access(self, document_ids: Collection[str]) -> Mapping[str, DocumentAccess]:
        return self.sharing.access(document_ids)

    def send_to_review(self, document_id: str, reason: str, *, actor: Actor | None = None) -> None:
        self.review.send_back(document_id, reason, actor=actor)

    def drop_original(
        self,
        document_id: str,
        *,
        reason: str,
        forget_name: bool = False,
        actor: Actor | None = None,
    ) -> None:
        now = self._ports.now()
        with self._ports.session() as session:
            row = _get_document(session, document_id)
            had_content = row.digest is not None and row.state_code != ORIGINAL_DROPPED
            digests = drop_versions(self._ports, session, [row.id])
            row.state = DocumentState.EXCLUDED
            row.state_code = ORIGINAL_DROPPED
            row.state_reason = reason
            row.state_next_step = "Nothing to do. The app does not read this file again."
            row.page_count = row.confidence = None
            row.corrected = False
            row.changed_at = now
            close_open(session, row, now)
            if forget_name:
                forgotten.forget_name(session, row)
            self._ports.security.audit.record(
                "sources.original_dropped",
                "document",
                row.id,
                {"version_count": row.version, "reason": reason, "name_deleted": forget_name},
                project_id=row.project_id,
                actor=actor,
                session=session,
            )
        delete_files(self._ports, digests)
        if forget_name:
            self._previews.forget(row.source_id)  # Its list names every file.
        if had_content:
            self._announce([_change(row, ChangeKind.EXCLUDED, now)])

    # Sources

    def create_source(
        self,
        project_id: str,
        name: str,
        kind: str,
        settings: Mapping[str, Any],
        *,
        rules: Rules | None = None,
        reading: ReadingChoice | None = None,
        secrets: Mapping[str, str] | None = None,
        session_only: bool = False,
        allow_addresses: Collection[str] = (),
        entered: Entered | None = None,
        actor: Actor | None = None,
    ) -> SourceRow:
        """``allow_addresses`` names the addresses that the user saw, and said yes to.
        ``entered`` says who may see documents whose source does not say it."""
        checked = check_settings(kind, settings).model_dump(mode="json")
        self.server.check_choice(reading)
        now = self._ports.now()
        row = SourceRow(
            id=new_id(),
            project_id=project_id,
            name=_clean_name(name),
            kind=kind,
            settings=checked,
            rules=(rules or Rules()).as_dict(),
            reading={"settings": (reading or ReadingChoice()).as_dict()},
            created_at=now,
            updated_at=now,
        )
        self.connections.put_secrets(row, secrets or {}, session_only=session_only)
        with self._ports.session() as session:
            session.add(row)
            self._audit(session, "sources.source_added", row, actor, kind=kind)
        if allow_addresses:
            self.connections.allow(row, allow_addresses)
        if entered is not None:
            self.sharing.enter(row.id, entered, actor=actor)
            return self.get_source(row.id)
        return row

    def update_source(
        self,
        source_id: str,
        *,
        name: str | None = None,
        settings: Mapping[str, Any] | None = None,
        rules: Rules | None = None,
        reading: ReadingChoice | None = None,
        schedule: Schedule | None = None,
        known_files: KnownFiles | None = None,
        secrets: Mapping[str, str] | None = None,
        session_only: bool = False,
        allow_addresses: Collection[str] = (),
        actor: Actor | None = None,
    ) -> SourceRow:
        """Only what is given changes. Other readers or languages count for files that are read
        from then on. ``Review.read_source_again`` reads the ones that are here already.

        Raises ``KnownFilesError`` when new rules leave out documents that are in the app
        already, and ``known_files`` does not say what happens to them.
        """
        current = self.get_source(source_id)
        checked = None
        if settings is not None:
            merged = {**current.settings, **settings}
            checked = check_settings(current.kind, merged).model_dump(mode="json")
        if schedule is not None and current.kind == UPLOADS:
            raise _no_sync()
        self.server.check_choice(reading)
        now = self._ports.now()
        left_out: list[DocumentRow] = []
        self.connections.put_secrets(current, secrets or {}, session_only=session_only)
        with self._ports.session() as session:
            row = _get_source(session, source_id)
            if name is not None:
                row.name = _clean_name(name)
            if checked is not None and checked != row.settings:
                row.settings = checked
                # A marker belongs to one place at the source, so list everything again.
                row.marker = None
                row.question = None
            if rules is not None and rules.as_dict() != row.rules:
                left_out = _apply_rules(session, row, rules, known_files, now)
            if reading is not None:
                row.reading = {**row.reading, "settings": reading.as_dict()}
            if schedule is not None:
                row.schedule = schedule.as_dict()
                row.next_sync_at = schedule.next_after(now)
            row.updated_at = now
            self._audit(
                session,
                "sources.source_changed",
                row,
                actor,
                name_changed=name is not None,
                settings_changed=settings is not None,
                rules_changed=rules is not None,
                reading_changed=reading is not None,
                schedule_changed=schedule is not None,
                access_changed=bool(secrets),
                excluded_document_count=len(left_out),
            )
        if reading is not None and current.reading.get(WAITS):
            self.start_reading(row.project_id, row.id)  # Another reader may be there.
        if checked is not None and checked != current.settings:
            self._previews.forget(source_id)
            self._take_back_addresses(current)
        if allow_addresses:
            self.connections.allow(row, allow_addresses)
        self._announce(_change(document, ChangeKind.EXCLUDED, now) for document in left_out)
        return row

    def remove_source(self, source_id: str, *, actor: Actor | None = None) -> None:
        """Ends the connection. The files at the source and the stored versions stay."""
        now = self._ports.now()
        reason = "Its source was removed from the app."
        changes = []
        with self._ports.session() as session:
            row = _get_source(session, source_id)
            row.removed_at = now
            row.updated_at = now
            row.next_sync_at = None
            job_id = row.sync_job_id
            documents = select(DocumentRow).where(
                DocumentRow.source_id == source_id,
                DocumentRow.state.not_in([DocumentState.DELETED, DocumentState.EXCLUDED]),
            )
            for document in session.scalars(documents):
                document.state = DocumentState.EXCLUDED
                document.state_code = SOURCE_REMOVED
                document.state_reason = reason
                document.state_next_step = "Connect the source again if you need its documents."
                document.changed_at = now
                if has_content(document.digest, document.is_archive) and not document.is_held:
                    changes.append(_change(document, ChangeKind.EXCLUDED, now))
            self._audit(session, "sources.source_removed", row, actor, document_count=len(changes))
        if job_id is not None:
            self._ports.jobs.cancel(job_id)
        self._previews.forget(source_id)
        self.connections.delete_secrets(row)
        self._take_back_addresses(row)
        self._announce(changes)

    def get_source(self, source_id: str) -> SourceRow:
        with self._ports.read_session() as session:
            return _get_source(session, source_id)

    def list_sources(
        self, project_id: str, *, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> Page[SourceRow]:
        found = select(SourceRow).where(
            SourceRow.project_id == project_id, SourceRow.removed_at.is_(None)
        )
        with self._ports.read_session() as session:
            return Page(*_page(session, found, SourceRow.id, cursor, limit))

    def count_by_state(self, project_id: str, source_id: str | None = None) -> dict[str, int]:
        found = (
            select(DocumentRow.state, func.count())
            .where(DocumentRow.project_id == project_id, DocumentRow.is_archive.is_(False))
            .group_by(DocumentRow.state)
        )
        if source_id is not None:
            found = found.where(DocumentRow.source_id == source_id)
        with self._ports.read_session() as session:
            return {state: count for state, count in session.execute(found)}

    def check_source(self, source_id: str) -> None:
        """Tries the connection. Raises ``ConnectionProblemError`` with a next step."""
        connector = self.connections.open(self.get_source(source_id))
        try:
            connector.check()
        finally:
            connector.close()

    def list_places(
        self, source_id: str, inside: str | None = None, search: str = ""
    ) -> Sequence[Place]:
        """What can be chosen at the source, one level at a time."""
        return self.connections.list_places(self.get_source(source_id), inside, search)

    def start_sign_in(self, source_id: str, *, session_only: bool = False) -> SignIn:
        """The user signs in in the browser. The app waits for that some minutes."""
        source = self.get_source(source_id)
        started = self.connections.sign_ins.start(source, session_only=session_only)
        with self._ports.session() as session:
            self._audit(session, "sources.sign_in_started", source, None)
        return started

    def get_sign_in(self, source_id: str) -> SignIn:
        return self.connections.sign_ins.state(self.get_source(source_id))

    # Preview

    def start_preview(self, source_id: str) -> PreviewRow:
        """Looks at what a sync would bring in, and brings in nothing."""
        source = self.get_source(source_id)
        if source.kind == UPLOADS:
            raise _no_sync()
        return self._previews.start(source)

    def run_preview(
        self,
        payload: Mapping[str, Any],
        *,
        progress: Callable[[Progress], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> PreviewRow | None:
        """The work of the job ``sources.preview``."""
        source = self.get_source(str(payload["source_id"]))
        return self._previews.run(
            source, str(payload["preview_id"]), progress=progress, should_stop=should_stop
        )

    def get_preview(self, source_id: str) -> PreviewRow | None:
        self.get_source(source_id)
        return self._previews.get(source_id)

    def count_scope(self, source_id: str, rules: Rules | None = None) -> Scope:
        """What the rules of the source, or other rules, let in. The source is not asked."""
        source = self.get_source(source_id)
        return self._previews.count(source_id, rules or Rules.from_dict(source.rules))

    def _scope_if_known(self, source: SourceRow) -> Scope | None:
        try:
            return self.count_scope(source.id)
        except NoPreviewError:
            return None

    # Sync

    def start_sync(self, source_id: str, *, trigger: str = "manual", accept_gone: int = 0) -> str:
        """Returns the ID of the job.

        ``accept_gone`` is the answer to the question about missing files: so many were
        really deleted. When more are missing by then, the sync asks again.

        Raises ``GateOpenError`` when a person has to decide about this source first.
        """
        source = self.get_source(source_id)
        if source.kind == UPLOADS:
            raise _no_sync()
        self._ports.gates().require(question(source, self._scope_if_known(source)))
        return self._submit_sync(
            source, {"source_id": source_id, "trigger": trigger, "accept_gone": accept_gone}
        )

    def _submit_sync(self, source: SourceRow, payload: Mapping[str, object]) -> str:
        job_id = self._ports.jobs.submit(
            JOB_SYNC,
            payload,
            source.project_id,
            title=f"Sync “{source.name}”",
            screen_path=screen_of(source),
        )
        with self._ports.session() as session:
            session.get_one(SourceRow, source.id).sync_job_id = job_id
        return job_id

    def start_due_syncs(self) -> list[str]:
        """Starts the syncs whose time has come, and returns the IDs of their jobs.

        A time that passed while the computer was off counts once, however many were
        missed. While an earlier sync still waits or runs, the next one waits for its end.
        """
        now = self._ports.now()
        waiting = select(SourceRow).where(
            SourceRow.removed_at.is_(None), SourceRow.next_sync_at.is_not(None)
        )
        with self._ports.read_session() as session:
            sources = list(session.scalars(waiting))
        started = []
        for source in sources:
            following = Schedule.from_dict(source.schedule).next_after(now)
            due_at = source.next_sync_at
            if due_at is not None and due_at > now:
                # Later than the schedule allows: the clock of the computer was wrong.
                if following is not None and due_at > following:
                    self._set_next_sync(source.id, following)
                continue
            if self.sync_now(source) is not None:
                continue
            self._set_next_sync(source.id, following)
            # The first sync of a source is always started by a person, who saw what comes in.
            if source.sync_job_id is None or self._is_archived(source.project_id):
                continue
            try:
                started.append(self.start_sync(source.id, trigger="schedule"))
            except GateOpenError:
                # Its place or its rules are new. The question is on the page of decisions.
                log.info("A scheduled sync waits for a decision about its source")
        return started

    def _is_archived(self, project_id: str) -> bool:
        try:
            return self._ports.projects().get(project_id).is_archived
        except ProjectNotFoundError:
            return False

    def sync_now(self, source: SourceRow) -> JobNow | None:
        """Whether the last sync that was asked for still waits or runs."""
        return self._ports.jobs.state(source.sync_job_id) if source.sync_job_id else None

    def _set_next_sync(self, source_id: str, at: datetime | None) -> None:
        with self._ports.session() as session:
            session.get_one(SourceRow, source_id).next_sync_at = at

    def run_sync(
        self,
        payload: Mapping[str, Any],
        *,
        progress: Callable[[Progress], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> str:
        """The work of the job ``sources.sync``. Returns the ID of the report.

        Raises ``GateOpenError``, too: a job that failed can be started again, and the source can
        have another folder or other rules by then.
        """
        source = self.get_source(str(payload["source_id"]))
        batch_id = payload.get("batch_id")
        if not batch_id:
            self._ports.gates().require(question(source, self._scope_if_known(source)))

        def found(count: int) -> None:
            if progress is not None:
                progress(Progress(count, None))

        connector = (
            self._open_batch(str(batch_id))
            if batch_id
            else self.connections.open(source, should_stop=should_stop, found=found)
        )
        try:
            sync_id = Syncer(
                self._ports,
                source,
                connector,
                limits=self._limits,
                progress=progress,
                should_stop=should_stop,
                accept_gone=int(payload.get("accept_gone", 0)),
            ).run(str(payload.get("trigger", "manual")))
        finally:
            connector.close()
        self._forget_old_entries(source.id)
        if batch_id and self.get_sync(sync_id).state == SyncState.FINISHED:
            self._forget_batch(str(batch_id))
        if self.count_by_state(source.project_id, source.id).get(DocumentState.STORED):
            self.start_reading(source.project_id, source.id)
        return sync_id

    def _forget_old_entries(self, source_id: str) -> None:
        """The numbers of a report stay. Its list of files goes after some time."""
        oldest = self._ports.now() - KEEP_ENTRIES
        old = select(SyncRow.id).where(SyncRow.source_id == source_id, SyncRow.started_at < oldest)
        with self._ports.session() as session:
            session.execute(delete(SyncEntryRow).where(SyncEntryRow.sync_id.in_(old)))

    def _forget_batch(self, batch_id: str) -> None:
        """What the sync took in are documents now. What it left out goes at once, because the
        store keeps an unused file for some time."""
        waiting = select(UploadRow.digest)
        with self._ports.session() as session:
            digests = set(session.scalars(waiting.where(UploadRow.batch_id == batch_id)))
            session.execute(delete(UploadRow).where(UploadRow.batch_id == batch_id))
            digests -= set(session.scalars(waiting.where(UploadRow.digest.in_(digests))))
        delete_files(self._ports, digests)

    def start_reading(self, project_id: str, source_id: str | None = None) -> str:
        """Reads the documents that are stored and have no text yet. Returns a job ID."""
        source = self.get_source(source_id) if source_id is not None else None
        return self._ports.jobs.submit(
            JOB_READ,
            {"project_id": project_id, "source_id": source_id},
            project_id,
            title=f"Read the documents of “{source.name}”" if source else "Read the documents",
            screen_path=screen_of(source) if source else f"/sources?project={project_id}",
        )

    def get_sync(self, sync_id: str) -> SyncRow:
        with self._ports.read_session() as session:
            row = session.get(SyncRow, sync_id)
        if row is None:
            raise SyncNotFoundError("This report does not exist.", "Open the source again.")
        return row

    def list_syncs(
        self, source_id: str, *, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> Page[SyncRow]:
        """The newest first."""
        found = select(SyncRow).where(SyncRow.source_id == source_id)
        with self._ports.read_session() as session:
            _get_source(session, source_id)
            return Page(*_page(session, found, SyncRow.id, cursor, limit, newest_first=True))

    def list_sync_entries(
        self,
        sync_id: str,
        *,
        kind: str | None = None,
        code: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Page[SyncEntryRow]:
        found = select(SyncEntryRow).where(SyncEntryRow.sync_id == sync_id)
        if kind is not None:
            found = found.where(SyncEntryRow.kind == kind)
        if code is not None:
            found = found.where(SyncEntryRow.code == code)
        with self._ports.read_session() as session:
            self.get_sync(sync_id)
            return Page(*_page(session, found, SyncEntryRow.id, cursor, limit))

    # Uploads

    def start_uploads(self, project_id: str) -> tuple[str, str]:
        """Returns the source that holds the uploads of the project, and a batch ID."""
        found = select(SourceRow).where(
            SourceRow.project_id == project_id,
            SourceRow.kind == UPLOADS,
            SourceRow.removed_at.is_(None),
        )
        with self._ports.read_session() as session:
            row = session.scalars(found).first()
        if row is None:
            row = self.create_source(project_id, "Uploads", UPLOADS, {})
        return row.id, new_id()

    def upload(
        self,
        source_id: str,
        batch_id: str,
        path: str,
        stream: ReadStream,
        *,
        modified_at: datetime | None = None,
    ) -> None:
        """Stores one file of a batch. It becomes a document with ``finish_uploads``."""
        clean = clean_path(path)
        if not clean:
            raise InvalidInputError("The file has no name.", "Give the file a name.")
        if not _is_id(batch_id):
            raise InvalidInputError("This batch does not exist.", "Start the upload again.")
        source = self.get_source(source_id)
        if source.kind != UPLOADS:
            raise NotAllowedHereError(
                "Files can only be added to uploads. The app never writes to a source.",
                "Add the file at its source, then sync.",
            )
        counted = _CountingReader(stream, self._limits.file_bytes)
        with self._ports.artifacts.working_for(source.project_id):
            digest = self._ports.artifacts.put(cast(BinaryIO, counted), ARTIFACT_DOCUMENT)
        with self._ports.session() as session:
            clean = _free_name(session, batch_id, clean, digest)
            session.merge(
                UploadRow(
                    batch_id=batch_id,
                    path_key=match_key(clean),
                    source_id=source_id,
                    path=clean,
                    digest=digest,
                    size_bytes=counted.size,
                    modified_at=modified_at,
                    uploaded_at=self._ports.now(),
                )
            )

    def finish_uploads(self, source_id: str, batch_id: str) -> str:
        """Makes documents out of a batch. Returns the ID of the job."""
        source = self.get_source(source_id)
        return self._submit_sync(
            source, {"source_id": source_id, "batch_id": batch_id, "trigger": "upload"}
        )

    def _open_batch(self, batch_id: str) -> Connector:
        found = select(UploadRow).where(UploadRow.batch_id == batch_id).order_by(UploadRow.path)
        with self._ports.read_session() as session:
            uploads = [
                Upload(row.path, row.digest, row.size_bytes, row.modified_at)
                for row in session.scalars(found)
            ]
        return UploadsConnector(uploads, self._ports.artifacts.open)

    # Inside

    def _take_back_addresses(self, before: SourceRow) -> None:
        """After a source has changed or is gone. Another source can still need them."""
        old = addresses(before.kind, before.settings)
        if not old:
            return
        with self._ports.read_session() as session:
            others = session.scalars(select(SourceRow).where(SourceRow.removed_at.is_(None))).all()
        self.connections.take_back(old, others)

    def _open_reading(
        self, document_id: str, version: int | None, allow_unchecked: bool
    ) -> tuple[DocumentRow, VersionRow, Reading]:
        with self._ports.read_session() as session:
            row = _get_document(session, document_id)
            if row.version == 0 and version is None:
                raise _not_available(row)
            found = _get_version(session, row, row.version if version is None else version)
        if version is None:
            allowed = row.state == DocumentState.READY
        else:
            allowed = found.ready_at is not None
        if found.text_digest is None or not (allowed or allow_unchecked):
            raise _not_available(row)
        return row, found, self._load_reading(found.text_digest)

    def _load_reading(self, digest: str) -> Reading:
        with self._ports.artifacts.open(digest) as file:
            return from_json(file.read())

    @staticmethod
    def _other_places(
        session: Session, rows: Iterable[DocumentRow]
    ) -> dict[str, tuple[DocumentLocation, ...]]:
        wanted = [row for row in rows if row.digest is not None]
        found = (
            select(DocumentRow, SourceRow.name)
            .join(SourceRow, SourceRow.id == DocumentRow.source_id)
            .where(
                DocumentRow.digest.in_({row.digest for row in wanted}),
                DocumentRow.project_id.in_({row.project_id for row in wanted}),
                DocumentRow.state != DocumentState.DELETED,
                DocumentRow.is_archive.is_(False),
            )
            .order_by(DocumentRow.id)
        )
        by_content = defaultdict(list)
        if wanted:
            for other, name in session.execute(found):
                place = DocumentLocation(other.id, other.source_id, name, other.path)
                by_content[other.project_id, other.digest].append(place)
        result: dict[str, tuple[DocumentLocation, ...]] = defaultdict(tuple)
        for row in wanted:
            places = by_content[row.project_id, row.digest]
            result[row.id] = tuple(place for place in places if place.document_id != row.id)
        return result

    def _audit(
        self, session: Session, action: str, source: SourceRow, actor: Actor | None, **details: Any
    ) -> None:
        self._ports.security.audit.record(
            action,
            "source",
            source.id,
            details,
            project_id=source.project_id,
            actor=actor,
            session=session,
        )

    def _announce(self, changes: Iterable[DocumentChange]) -> None:
        for change in changes:
            self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, change.as_dict())


class _CountingReader:
    """Counts what goes through, and stops an upload that is too large."""

    def __init__(self, stream: ReadStream, limit: int) -> None:
        self._stream = stream
        self._limit = limit
        self.size = 0

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self.size += len(data)
        if self.size > self._limit:
            raise InvalidInputError(
                f"The file is larger than {readable_size(self._limit)}, which is the limit.",
                "Split the file, or raise the limit in the settings.",
            )
        return data


def _get_document(session: Session, document_id: str) -> DocumentRow:
    row = session.get(DocumentRow, document_id)
    if row is None or row.is_archive:
        raise DocumentNotFoundError(
            "This document is not in the workspace.",
            "Check whether its source was removed, or choose another document.",
        )
    return row


def _get_version(session: Session, row: DocumentRow, version: int) -> VersionRow:
    found = session.get(VersionRow, (row.id, version))
    if found is None:
        raise DocumentNotFoundError(
            f"{row.name} has no version {version}.", "Choose one of its other versions."
        )
    return found


def _get_source(session: Session, source_id: str) -> SourceRow:
    row = session.get(SourceRow, source_id)
    if row is None or row.removed_at is not None:
        raise SourceNotFoundError(
            "This source does not exist, or it was removed.", "Choose another source."
        )
    return row


def _apply_rules(
    session: Session, source: SourceRow, rules: Rules, answer: KnownFiles | None, now: datetime
) -> list[DocumentRow]:
    """Returns the documents that were excluded because of the new rules."""
    outside = _newly_outside(session, source, rules)
    count = sum(outside.values())
    if count and answer is None:
        documents = "1 document" if count == 1 else f"{count:,} documents"
        raise KnownFilesError(
            f"These rules leave out {documents} that the app already has.",
            "Say whether to keep or to exclude what is already there, then save again.",
        )
    source.rules = rules.as_dict()
    source.marker = None
    # What is in an archive is only compared with the rules when the archive is read.
    session.execute(
        update(DocumentRow)
        .where(DocumentRow.source_id == source.id, DocumentRow.is_archive.is_(True))
        .values(source_version=None)
    )
    # A file that was never read has nothing to keep.
    chosen = [id_ for id_, is_known in outside.items() if not (is_known and answer == "keep")]
    rows = [session.get_one(DocumentRow, id_) for id_ in chosen]
    return [row for row in rows if leave_out(row, now)]


def _newly_outside(session: Session, source: SourceRow, rules: Rules) -> dict[str, bool]:
    """The IDs of what the current rules let in and the new ones do not, and whether the app
    has a text of each."""
    found = select(
        DocumentRow.id,
        DocumentRow.path,
        DocumentRow.digest,
        DocumentRow.is_archive,
        DocumentRow.archive_id,
    ).where(
        DocumentRow.source_id == source.id,
        DocumentRow.state.not_in([DocumentState.DELETED, DocumentState.EXCLUDED]),
    )
    rows = session.execute(found).all()
    archives = {row.id: row.path for row in rows if row.is_archive}

    def wants(chosen: Rules, path: str, archive_id: str | None) -> bool:
        if archive_id is None:
            return chosen.wants(path)
        return chosen.wants(archives.get(archive_id, path)) and chosen.wants_inside(path)

    before = Rules.from_dict(source.rules)
    return {
        row.id: has_content(row.digest, row.is_archive)
        for row in rows
        if wants(before, row.path, row.archive_id) and not wants(rules, row.path, row.archive_id)
    }


def _no_sync() -> NotAllowedHereError:
    return NotAllowedHereError(
        "Uploads have no source to sync with.", "Upload a new version of the file instead."
    )


def _source_names(session: Session, rows: Iterable[DocumentRow]) -> dict[str, str]:
    found = select(SourceRow.id, SourceRow.name).where(
        SourceRow.id.in_({row.source_id for row in rows})
    )
    return {id_: name for id_, name in session.execute(found)}


def _document(
    row: DocumentRow,
    source_name: str,
    also_at: tuple[DocumentLocation, ...],
    older: VersionRow | None = None,
) -> Document:
    path = older.path if older else row.path
    folder, _, name = path.rpartition("/")
    state, reason, next_step = DocumentState(row.state), row.state_reason, row.state_next_step
    if older is not None and older.version == row.held_version:
        state = DocumentState.HELD
        reason = "This version is held back or was rejected, so nothing uses it."
        next_step = "Open “Held back” to see why."
    elif older is not None:
        ready = older.ready_at is not None
        state = DocumentState.READY if ready else DocumentState.NEEDS_REVIEW
        reason = None if ready else "This version was replaced before anyone checked it."
        next_step = None if ready else "Open the newest version of the document."
    return Document(
        id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        source_name=source_name,
        path=path,
        name=name,
        folder=folder,
        media_type=older.media_type if older else row.media_type,
        size_bytes=older.size_bytes if older else row.size_bytes,
        digest=older.digest if older else row.digest,
        version=older.version if older else row.version,
        source_version=(older or row).source_version_label,
        state=state,
        state_reason=reason,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        created_at=row.created_at,
        modified_at=older.modified_at if older else row.modified_at,
        author=row.author,
        page_count=older.page_count if older else row.page_count,
        confidence=older.confidence if older else row.confidence,
        corrected=older.corrected if older else row.corrected,
        also_at=also_at,
        state_next_step=next_step,
        held_version=row.held_version if older is None and row.is_behind else None,
        is_access_known=row.access_id is not None,
        original_dropped=row.state_code == ORIGINAL_DROPPED,
    )


def screen_of(source: SourceRow) -> str:
    return f"/sources/connections/{source.id}?project={source.project_id}"


def _conditions(wanted: DocumentFilter) -> list[ColumnElement[bool]]:
    found: list[ColumnElement[bool]] = [DocumentRow.is_archive.is_(False)]
    if wanted.project_id is not None:
        found.append(DocumentRow.project_id == wanted.project_id)
    if wanted.source_ids:
        found.append(DocumentRow.source_id.in_(wanted.source_ids))
    if wanted.document_ids:
        found.append(DocumentRow.id.in_(wanted.document_ids))
    if wanted.states:
        found.append(DocumentRow.state.in_(wanted.states))
    folder = (wanted.folder or "").strip("/")
    if folder:
        below = DocumentRow.folder.startswith(folder + "/", autoescape=True)
        found.append(or_(DocumentRow.folder == folder, below))
    if wanted.media_types:
        found.append(DocumentRow.media_type.in_(wanted.media_types))
    if wanted.digest is not None:
        found.append(DocumentRow.digest == wanted.digest)
    if wanted.name_contains:
        part = search_key(wanted.name_contains)
        found.append(DocumentRow.name_key.contains(part, autoescape=True))
    if wanted.changed_since is not None:
        found.append(DocumentRow.changed_at >= wanted.changed_since)
    if wanted.is_access_known is not None:
        found.append(DocumentRow.access_id.is_not(None) == wanted.is_access_known)
    return found


def _page[R: (DocumentRow, SourceRow, SyncRow, SyncEntryRow)](
    session: Session,
    found: Select[R],
    key: Any,
    cursor: str | None,
    limit: int,
    *,
    newest_first: bool = False,
) -> tuple[tuple[R, ...], str | None]:
    """IDs are ordered by time, so the last ID of a page says where the next starts."""
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
    if cursor is not None:
        if not _is_id(cursor):
            raise InvalidCursorError(
                "This list position is not valid.", "Load the list again from the start."
            )
        found = found.where(key < cursor if newest_first else key > cursor)
    ordered = found.order_by(key.desc() if newest_first else key).limit(limit + 1)
    rows = session.scalars(ordered).all()
    return tuple(rows[:limit]), rows[limit - 1].id if len(rows) > limit else None


def _is_id(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text
    except ValueError:
        return False


def _check_page(name: str, number: int, count: int) -> None:
    if not 1 <= number <= count:
        raise PageNotFoundError(
            f"{name} has {count} pages, so there is no page {number}.",
            f"Choose a page from 1 to {count}.",
        )


def _free_name(session: Session, batch_id: str, path: str, digest: str) -> str:
    """Two files of one batch can have the same name, because they came from different folders."""
    stem, dot, ending = path.rpartition(".")
    if not stem or "/" in ending:
        stem, dot, ending = path, "", ""
    name = path
    number = 1
    while True:
        there = session.get(UploadRow, (batch_id, match_key(name)))
        if there is None or there.digest == digest:
            return name
        number += 1
        name = f"{stem} ({number}){dot}{ending}"


def _clean_name(name: str) -> str:
    clean = " ".join(name.split())
    if not clean or len(clean) > MAX_NAME_LENGTH:
        raise InvalidInputError(
            f"A name needs 1 to {MAX_NAME_LENGTH} characters.", "Choose another name."
        )
    return clean


def _not_available(row: DocumentRow) -> TextNotAvailableError:
    reason = row.state_reason or "It was not read yet."
    return TextNotAvailableError(
        f"The text of {row.name} cannot be used. {reason}",
        row.state_next_step or "Open the document in Sources and decide what to do with it.",
        DocumentState(row.state),
    )


def _change(row: DocumentRow, kind: ChangeKind, at: datetime) -> DocumentChange:
    return DocumentChange(
        document_id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        kind=kind,
        version=row.version,
        at=at,
        reason=row.state_reason,
    )


__all__ = [
    "InvalidInputError",
    "KnownFiles",
    "KnownFilesError",
    "NotAllowedHereError",
    "Page",
    "SourceNotFoundError",
    "SourcesService",
    "SyncNotFoundError",
    "create",
    "start",
    "stop",
]


def create() -> Sources:
    """The registry calls this once, for the contract."""
    from nx_engine.modules.sources.wiring import connect

    return connect()


def start() -> None:
    """The engine calls this when the workspace is open."""
    from nx_engine.modules.sources.wiring import begin

    if isinstance(registry.get(Sources), SourcesService):
        begin()


def stop() -> None:
    """The engine calls this before the workspace closes."""
    from nx_engine.modules.sources.wiring import disconnect

    disconnect()


# The jobs of a module have to be known as soon as its service is imported.
from nx_engine.modules.sources import tasks  # noqa: E402, F401
