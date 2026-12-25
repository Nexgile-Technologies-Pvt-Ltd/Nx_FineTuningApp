"""Read a file of examples into a draft (DAT-13).

The file is stored first, so the preview and the import read the same content. The import is
a job in a process of its own: a file that breaks the reader cannot stop the engine. The
rows of a batch and the number of records read so far are saved in one write. After a stop
the job goes on behind that number, and no row comes in twice.
"""

from __future__ import annotations

import io
import json
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import batched, islice
from typing import TYPE_CHECKING, Any, BinaryIO, cast
from urllib.parse import unquote

from pydantic import Field
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    Datasets,
    DatasetsError,
    NewRow,
    Preference,
    RowKind,
    RowOrigin,
    TeacherRecord,
)
from nx_engine.contracts.projects import Outcome
from nx_engine.contracts.security import AuditResult
from nx_engine.core import artifacts, db, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets import reading, store
from nx_engine.modules.datasets.export import CSV_HEADER, CSV_NEW, EXPORTED, UPLOADED, unprotect
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    ImportNoteRecord,
    ImportRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.reading import Container, Layout, Record
from nx_engine.modules.datasets.shapes import (
    ColumnMap,
    Reading,
    Shape,
    ShapeSettings,
    read,
)
from nx_engine.modules.datasets.sources_of import models_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

JOB = "datasets.import"
PREVIEW_ROWS = 20
# How many records a preview looks at to say which formats and problems there are (proposed).
PREVIEW_LOOK = 1000
BATCH = 1000


class WrittenBy(StrEnum):
    """Who wrote the answers. The licence gate needs to know."""

    PEOPLE = "people"
    MODEL = "model"
    # Each row of the app's own format names its own writer.
    IN_FILE = "in_file"


class ImportSettings(ShapeSettings):
    encoding: str | None = Field(
        default=None, max_length=40, description="Empty to let the app find out"
    )
    written_by: WrittenBy | None = Field(default=None, description="Needed to start an import")
    model_id: str | None = Field(
        default=None, max_length=300, description="The model that wrote the answers"
    )
    licence: str = Field(
        default="",
        max_length=500,
        description="What allows you to use the data. Needed to start an import.",
    )


WORK = "Reading a file"
# For a pair whose file does not say why the better answer is better.
REASON = "The imported file names this answer as the better one."
_OUTCOMES = {
    jobs.JobState.SUCCEEDED: Outcome.SUCCEEDED,
    jobs.JobState.CANCELLED: Outcome.CANCELLED,
}


class OriginUnknownError(DatasetsError):
    code = "datasets.origin_unknown"


class ImportNotFoundError(DatasetsError):
    code = "datasets.import_not_found"
    status = 404


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredFile:
    digest: str
    name: str
    size: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SampleRecord:
    """One record of the preview, as the import would read it."""

    place: int
    excerpt: str
    reading: Reading


@dataclass(frozen=True, slots=True, kw_only=True)
class Look:
    """What a file holds, before anything is imported."""

    layout: Layout
    records: tuple[SampleRecord, ...]
    # These four count the first `PREVIEW_LOOK` records.
    looked_at: int
    skipped: int
    shapes: Mapping[Shape, int]
    # Fields that no row keeps, with the number of records that have them.
    ignored: Mapping[str, int]
    # Of the records whose format is not known. The user can say what they hold.
    columns: tuple[str, ...]
    suggested: ColumnMap | None
    unknown_roles: tuple[str, ...]
    # Models that the file names as writers, with the reason when the licence gate says no.
    models: Mapping[str, str | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class Import:
    """An import of a version, for its screen."""

    id: str
    version_id: str
    job_id: str
    file: StoredFile
    settings: ImportSettings
    state: jobs.JobState
    reason: str | None
    next_step: str | None
    # From 0 to 100.
    percent: int
    # Records read, and what became of them.
    read: int
    added: int
    skipped: int
    noted: int
    ignored: Mapping[str, int]
    shapes: Mapping[str, int]
    created_by: str
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportNote:
    """One record that was left out, or that lost something."""

    number: int
    place: int
    skipped: bool
    reason: str
    excerpt: str


@dataclass(slots=True, kw_only=True)
class Batch:
    """What the job hands to the engine at once."""

    rows: list[NewRow] = field(default_factory=list)
    notes: list[tuple[int, bool, str, str]] = field(default_factory=list)
    ignored: Counter[str] = field(default_factory=Counter)
    shapes: Counter[str] = field(default_factory=Counter)
    # Records read since the start of the file, after this batch.
    read: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Work:
    """What the job has to know."""

    digest: str
    settings: ImportSettings
    teacher: TeacherRecord | None
    read: int


class Imports:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # What the screens call

    def store(
        self,
        name: str,
        stream: BinaryIO,
        size: int | None = None,
        *,
        version_id: str | None = None,
    ) -> StoredFile:
        """Keep a file for a preview and an import. It goes away by itself when nobody uses it.

        With the version that it is for, it belongs to the project of the version (NFR-4).
        """
        project_id = None if version_id is None else self._datasets.draft(version_id).project_id
        digest = artifacts.put(stream, UPLOADED, size=size, project_id=project_id)
        stored = artifacts.get(digest, project_id=project_id)
        return StoredFile(digest=digest, name=clean_name(name), size=stored.size)

    def look(
        self,
        digest: str,
        settings: ImportSettings,
        project_id: str | None = None,
        line_id: str | None = None,
    ) -> Look:
        """Read the first records in the way that the import would."""
        with _open(digest, project_id) as file:
            layout = reading.look(file, settings.encoding)
            sample: list[SampleRecord] = []
            shapes: Counter[Shape] = Counter()
            ignored: Counter[str] = Counter()
            roles: dict[str, None] = {}
            columns: dict[str, None] = {}
            models: dict[str, None] = {}
            looked_at = skipped = 0
            for record in islice(reading.records(file, layout), PREVIEW_LOOK):
                found = understand(record, layout, settings)
                looked_at += 1
                skipped += found.row is None
                if found.shape is not None:
                    shapes[found.shape] += 1
                ignored.update(found.ignored)
                if found.shape in (None, Shape.COLUMNS):
                    columns |= dict.fromkeys(record.value or ())
                if found.unknown_role:
                    roles[found.unknown_role] = None
                if found.row is not None and found.row.teacher is not None:
                    models[found.row.teacher.model_id] = None
                if len(sample) < PREVIEW_ROWS:
                    sample.append(
                        SampleRecord(place=record.place, excerpt=record.excerpt, reading=found)
                    )
        return Look(
            layout=layout,
            records=tuple(sample),
            looked_at=looked_at,
            skipped=skipped,
            shapes=shapes,
            ignored=ignored,
            columns=tuple(columns),
            suggested=suggest(tuple(columns)),
            unknown_roles=tuple(roles),
            models=self.refusals(tuple(models), project_id, line_id),
        )

    def refusals(
        self, model_ids: Sequence[str], project_id: str | None, line_id: str | None
    ) -> dict[str, str | None]:
        """Ask the licence gate about each model as a teacher. None means yes."""
        out: dict[str, str | None] = {}
        for model_id in model_ids:
            decision = self._datasets.catalogue.licence_check(
                model_id, Purpose.TEACHER, project_id=project_id, line_id=line_id
            )
            out[model_id] = None if decision.allowed else decision.reason
        return out

    def start(self, version_id: str, digest: str, name: str, settings: ImportSettings) -> Import:
        """Check what the user says about the data, and begin."""
        version = self._datasets.draft(version_id)
        if settings.written_by is None or (
            settings.written_by is WrittenBy.MODEL and not settings.model_id
        ):
            raise OriginUnknownError(
                "Nobody has said who wrote these answers.",
                next_step="Ask the person who made the file. Many model providers forbid that "
                "their answers train another model, so say whether people or a model wrote them, "
                "and which model.",
            )
        if not settings.licence.strip():
            raise OriginUnknownError(
                "Nobody has said what allows you to use this data.",
                next_step="Name the licence, the contract, or that the data is your own.",
            )
        teacher = None
        if settings.written_by is WrittenBy.MODEL and settings.model_id:
            decision = self._datasets.require_allowed(
                settings.model_id, Purpose.TEACHER, version.project_id, version.line_id
            )
            teacher = TeacherRecord(
                model_id=settings.model_id,
                provider=decision.provider or "",
                terms_version=decision.terms_version,
                prompt_version=None,
                approver=decision.approved_by,
                terms_name=decision.terms_name,
                approval_id=decision.approval_id,
            )
        with _open(digest, version.project_id) as file:
            reading.look(file, settings.encoding)
        stored = artifacts.get(digest, project_id=version.project_id)
        name, size = clean_name(name), stored.size
        import_id = new_id()
        with self._datasets.session() as session:
            found, dataset = self._datasets.find_draft(session, version_id)
            record = ImportRecord(
                id=import_id,
                version_key=found.key,
                job_id=jobs.submit(
                    JOB,
                    {"import_id": import_id},
                    dataset.project_id,
                    title=f"Import {name}",
                    screen_path=f"/datasets/versions/{version_id}",
                    files=(digest,),
                ),
                file_digest=digest,
                file_name=name,
                file_size=size,
                settings=settings.model_dump_json(),
                teacher_key=None if teacher is None else store.teacher_key(session, teacher),
                active=True,
                ignored="{}",
                shapes="{}",
                created_by=self._datasets.user(),
                created_at=self._datasets.now(),
            )
            session.add(record)
            self._datasets.audit.record(
                "datasets.import_started",
                "dataset_import",
                import_id,
                {
                    "version_id": version_id,
                    "file": name,
                    "digest": digest,
                    "written_by": settings.written_by.value,
                    "model_id": settings.model_id,
                    "licence": settings.licence,
                },
                result=AuditResult.STARTED,
                project_id=dataset.project_id,
                session=session,
            )
            self._datasets.log_work(
                found, dataset, WORK, Outcome.STARTED, run_id=import_id, job_id=record.job_id
            )
        return self.get(import_id)

    def get(self, import_id: str) -> Import:
        with self._datasets.reading() as session:
            record = self.find(session, import_id)
            version_id = session.get_one(VersionRecord, record.version_key).id
            return self._view(record, version_id)

    def of_version(self, version_id: str) -> list[Import]:
        """The imports of a version, newest first."""
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            return [
                self._view(record, version_id)
                for record in session.scalars(
                    select(ImportRecord)
                    .where(ImportRecord.version_key == version.key)
                    .order_by(ImportRecord.key.desc())
                )
            ]

    def notes(self, import_id: str, *, after: int | None, limit: int) -> list[ImportNote]:
        """Every record that was left out or lost something, in the order of the file."""
        n = ImportNoteRecord
        with self._datasets.reading() as session:
            key = self.find(session, import_id).key
            return [
                ImportNote(
                    number=note.number,
                    place=note.place,
                    skipped=note.skipped,
                    reason=note.reason,
                    excerpt=note.excerpt,
                )
                for note in session.scalars(
                    select(n)
                    .where(n.import_key == key, n.number > (-1 if after is None else after))
                    .order_by(n.number)
                    .limit(limit)
                )
            ]

    @staticmethod
    def find(session: Session, import_id: str) -> ImportRecord:
        found = session.scalar(select(ImportRecord).where(ImportRecord.id == import_id))
        if found is None:
            raise ImportNotFoundError(
                "This import does not exist.", next_step="Go back to the dataset version."
            )
        return found

    @staticmethod
    def is_active(session: Session, version_key: int) -> bool:
        return (
            session.scalar(
                select(ImportRecord.key)
                .where(ImportRecord.version_key == version_key, ImportRecord.active)
                .limit(1)
            )
            is not None
        )

    def _view(self, record: ImportRecord, version_id: str) -> Import:
        job = jobs.get(record.job_id)
        return Import(
            id=record.id,
            version_id=version_id,
            job_id=record.job_id,
            file=StoredFile(
                digest=record.file_digest, name=record.file_name, size=record.file_size
            ),
            settings=ImportSettings.model_validate_json(record.settings),
            state=job.state,
            reason=job.reason,
            next_step=job.next_step,
            percent=100 if job.state is jobs.JobState.SUCCEEDED else job.done or 0,
            read=record.read,
            added=record.added,
            skipped=record.skipped,
            noted=record.noted,
            ignored=json.loads(record.ignored),
            shapes=json.loads(record.shapes),
            created_by=record.created_by,
            created_at=record.created_at,
            finished_at=record.finished_at,
        )

    # What the job calls, in the engine

    def work(self, import_id: str) -> Work:
        with self._datasets.reading() as session:
            record = self.find(session, import_id)
            return Work(
                digest=record.file_digest,
                settings=ImportSettings.model_validate_json(record.settings),
                teacher=store.teacher_of_key(session, record.teacher_key),
                read=record.read,
            )

    def save(self, import_id: str, batch: Batch) -> None:
        with self._datasets.session() as session:
            record = self.find(session, import_id)
            if record.read >= batch.read:
                return
            version_id = session.get_one(VersionRecord, record.version_key).id
            self._datasets.find_draft(session, version_id)
            if batch.rows:
                self._datasets.append(session, record.version_key, batch.rows, record.key)
            first = record.skipped + record.noted
            if batch.notes:
                session.execute(
                    insert(ImportNoteRecord),
                    [
                        {
                            "import_key": record.key,
                            "number": first + index,
                            "place": place,
                            "skipped": skipped,
                            "reason": reason,
                            "excerpt": excerpt,
                        }
                        for index, (place, skipped, reason, excerpt) in enumerate(batch.notes)
                    ],
                )
            skipped = sum(note[1] for note in batch.notes)
            record.read = batch.read
            record.added += len(batch.rows)
            record.skipped += skipped
            record.noted += len(batch.notes) - skipped
            record.ignored = json.dumps(Counter(json.loads(record.ignored)) + batch.ignored)
            record.shapes = json.dumps(Counter(json.loads(record.shapes)) + batch.shapes)

    def ask_gate(self, import_id: str, model_ids: Sequence[str]) -> dict[str, str | None]:
        with self._datasets.reading() as session:
            record = self.find(session, import_id)
            version_id = session.get_one(VersionRecord, record.version_key).id
        version = self._datasets.get_version(version_id)
        return self.refusals(model_ids, version.project_id, version.line_id)

    def ended(self, job: jobs.Job) -> None:
        """Called in the write that saves the end of the job."""
        with self._datasets.session() as session:
            record = self.find(session, job.payload["import_id"])
            record.active = False
            record.finished_at = self._datasets.now()
            version = session.get_one(VersionRecord, record.version_key)
            results = {
                jobs.JobState.SUCCEEDED: AuditResult.SUCCEEDED,
                jobs.JobState.CANCELLED: AuditResult.CANCELLED,
            }
            self._datasets.audit.record(
                "datasets.import_ended",
                "dataset_import",
                record.id,
                {
                    "version_id": version.id,
                    "read": record.read,
                    "added": record.added,
                    "skipped": record.skipped,
                },
                result=results.get(job.state, AuditResult.FAILED),
                project_id=job.project_id,
                session=session,
            )
            self._datasets.log_work(
                version,
                session.get_one(DatasetRecord, version.dataset_id),
                WORK,
                _OUTCOMES.get(job.state, Outcome.FAILED),
                run_id=record.id,
                job_id=job.id,
                reason=job.reason,
            )
            if record.added:
                version_id = version.id
                db.after_commit(lambda: self._datasets.check_in_background(version_id))


def clean_name(name: str) -> str:
    """The last part of a path, without anything that is no part of a name."""
    last = re.split(r"[/\\]", name)[-1]
    return "".join(c for c in last if c.isprintable()).strip()[:200] or "file"


@contextmanager
def _open(digest: str, project_id: str | None = None) -> Iterator[BinaryIO]:
    """Open an uploaded file, and no other file of the workspace.

    The store keeps the same content once, under the name that it had first. So an export that
    the user uploads again is still called `EXPORTED`.
    """
    if artifacts.get(digest, project_id=project_id).kind not in {EXPORTED, UPLOADED}:
        raise artifacts.FileMissingError(digest)
    with artifacts.open(digest, project_id=project_id) as file:
        yield file


# Names that files often have for the two columns that a row needs
_QUESTIONS = ("question", "query", "prompt", "instruction", "input", "user", "frage", "text")
_ANSWERS = ("answer", "response", "output", "completion", "assistant", "reply", "antwort", "label")


def suggest(columns: Sequence[str]) -> ColumnMap | None:
    """Guess which columns hold what, for the user to confirm."""

    def first(names: Sequence[str]) -> str | None:
        found = [c for name in names for c in columns if name in re.split(r"[\W_]+", c.lower())]
        return found[0] if found else None

    question, answer = first(_QUESTIONS), first(_ANSWERS)
    if question is None and answer is None:
        return None
    return ColumnMap(
        question=question,
        answer=None if answer == question else answer,
        system=first(("system",)),
        category=first(("category", "topic", "subject", "kategorie", "thema")),
    )


def understand(record: Record, layout: Layout, settings: ImportSettings) -> Reading:
    """Turn one record into a row, with what the user says about its writer."""
    value = record.value
    if value is None:
        return Reading(shape=None, problem=record.problem)
    if layout.container is Container.CSV and set(value) | CSV_NEW == set(CSV_HEADER):
        value = {name: unprotect(v) if v else v for name, v in value.items()}
    found = read(value, settings)
    if settings.written_by is WrittenBy.IN_FILE:
        if found.row is not None and found.shape is not Shape.ROWS:
            return replace(
                found,
                row=None,
                problem="The file does not say who wrote this row. Say it for the whole file.",
            )
        if (
            found.row is not None
            and found.row.origin is RowOrigin.TEACHER
            and found.row.teacher is None
        ):
            return replace(found, row=None, problem="The file does not say which model wrote it.")
    return found


# The job


@contextmanager
def _told() -> Iterator[None]:
    """Give the reason of this module to the job, which knows only the errors of the app."""
    try:
        yield
    except DatasetsError as error:
        raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error


def _imports() -> Imports:
    return cast("DatasetsService", registry.get(Datasets)).imports


def work_of(import_id: str) -> Work:
    with _told():
        return _imports().work(import_id)


def save_batch(import_id: str, batch: Batch) -> None:
    with _told():
        _imports().save(import_id, batch)


def ask_gate(import_id: str, model_ids: Sequence[str]) -> dict[str, str | None]:
    with _told():
        return _imports().ask_gate(import_id, model_ids)


def _ended(job: jobs.Job) -> None:
    _imports().ended(job)


@jobs.handler(
    JOB,
    title="Import a file",
    resumable=True,
    retries=1,
    time_limit=timedelta(hours=24),
    on_end=_ended,
)
def read_file(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Read the file record by record. This runs in the process of the job."""
    import_id: str = payload["import_id"]
    work = job.in_engine(work_of, import_id)
    refused: dict[str, str | None] = {}
    with _told(), _open(work.digest) as file:
        layout = reading.look(file, work.settings.encoding)
        percent = _progress(file, layout, artifacts.get(work.digest).size)
        records = reading.records(file, layout)
        done = work.read
        for part in batched(islice(records, done, None), BATCH):
            batch = Batch(read=done + len(part))
            found = [(r, understand(r, layout, work.settings)) for r in part]
            named = {
                teacher.model_id
                for _, f in found
                if f.row is not None
                for teacher in models_of(f.row)
            }
            if new := sorted(named - set(refused)):
                refused |= job.in_engine(ask_gate, import_id, new)
            for record, item in found:
                _add(batch, record, item, work.teacher, refused)
            job.in_engine(save_batch, import_id, batch)
            done = batch.read
            job.progress(percent(done), 100, f"{done:,} read")
            job.save(done)


def _add(
    batch: Batch,
    record: Record,
    item: Reading,
    teacher: TeacherRecord | None,
    refused: Mapping[str, str | None],
) -> None:
    row, problem = item.row, item.problem
    if row is not None:
        why = next(filter(None, (refused.get(t.model_id) for t in models_of(row))), None)
        if why is not None:
            row, problem = None, f"The licence gate says no to its writer. {why}"
        elif row.teacher is None and row.origin is not RowOrigin.PERSON:
            row = replace(row, teacher=teacher)
    if row is not None and row.kind is RowKind.PREFERENCE:
        said = row.preference or Preference(rejected_teacher=teacher)
        row = replace(row, preference=replace(said, reason=said.reason or REASON))
    if item.shape is not None:
        batch.shapes[item.shape.value] += 1
    if row is None:
        batch.notes.append((record.place, True, problem or "It is not usable.", record.excerpt))
        return
    batch.rows.append(row)
    batch.ignored.update(item.ignored)
    if item.notes:
        batch.notes.append((record.place, False, " ".join(item.notes), record.excerpt))


def _progress(file: BinaryIO, layout: Layout, size: int) -> Callable[[int], int]:
    """How far the reading is, in percent of the rows or of the bytes."""
    if layout.container is Container.PARQUET:
        total = reading.parquet_rows(file)
        return lambda done: min(99, done * 100 // max(total, 1))
    return lambda _: min(99, file.tell() * 100 // max(size, 1))


# The form that the desktop app sends


type Blocks = Callable[[], bytes | None]


def whole_body(blocks: Blocks) -> BinaryIO:
    return io.BufferedReader(_Body(blocks), 256 * 1024)


def file_in_form(content_type: str, blocks: Blocks) -> tuple[str, BinaryIO]:
    """The name and the content of the one file in a `multipart/form-data` body (RFC 7578)."""
    found = re.search(r'boundary=(?:"([^"]+)"|([^\s;]+))', content_type)
    stream = whole_body(blocks)
    if found is None:
        raise _incomplete()
    marker = b"--" + (found[1] or found[2]).encode("latin-1", "replace")
    if stream.readline(4096).strip() != marker:
        raise _incomplete()
    name = "file"
    while (line := stream.readline(16 * 1024)) not in {b"\r\n", b""}:
        text = line.decode("utf-8", "replace")
        if match := re.search(r"filename\*=UTF-8''([^;\r\n]+)", text, re.IGNORECASE):
            name = unquote(match[1])
        elif match := re.search(r'filename="((?:[^"\\]|\\.)*)"', text, re.IGNORECASE):
            name = re.sub(r"\\(.)", r"\1", match[1]).replace("%22", '"')
    return name, io.BufferedReader(_UpTo(stream, b"\r\n" + marker), 256 * 1024)


def _incomplete() -> DatasetsError:
    return reading.FileNotReadableError(
        "The upload arrived incomplete.", next_step="Send the file again."
    )


class _Body(io.RawIOBase):
    """The blocks of a request as one stream."""

    def __init__(self, blocks: Blocks) -> None:
        self._blocks = blocks
        self._left = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        # An empty block does not mean that the body has ended.
        while not self._left:
            following = self._blocks()
            if following is None:
                return 0
            self._left = following
        size = min(len(self._left), len(buffer))
        buffer[:size], self._left = self._left[:size], self._left[size:]
        return size


class _UpTo(io.RawIOBase):
    """A stream that ends before a marker."""

    def __init__(self, source: BinaryIO, marker: bytes) -> None:
        self._source, self._marker = source, marker
        self._held = b""
        self._ended = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self._ended:
            at = self._held.find(self._marker)
            # The end of what is held can be the start of the marker, so it stays.
            safe = at if at >= 0 else len(self._held) - len(self._marker) + 1
            if at == 0:
                self._ended = True
                break
            if safe > 0:
                size = min(safe, len(buffer))
                buffer[:size], self._held = self._held[:size], self._held[size:]
                return size
            more = self._source.read(256 * 1024)
            if not more:
                raise _incomplete()
            self._held += more
        return 0
