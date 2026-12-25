"""Choose a file, say what its columns mean, import it once, and take it back if needed."""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any, BinaryIO, Protocol, cast

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import Money, Pricing, PurchasePath, TokenPrice
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditResult, WorkspaceFiles
from nx_engine.core import db

from ..models import UsageImportRow, UsageMappingRow, UsageModelRow, UsageRow
from . import interpret, mapping, reading, values
from .grouping import Grouper, Tally, calculated
from .mapping import UsageMapping
from .prices import PriceFinder, UsageSpendBasis

log = logging.getLogger(__name__)

SAMPLE_LINES = 1_000
SHOWN_LINES = 8
_CHECK_AT_ONCE = 256 * 1024 * 1024
_FILES_OPEN = 20
_LOOK_EVERY = 2_000
_BLOCK = 1024 * 1024


class UsageImportState(StrEnum):
    RUNNING = "running"
    DONE = "done"
    ALREADY_IMPORTED = "already_imported"  # the same file is there, so nothing was added
    FAILED = "failed"
    CANCELLED = "cancelled"
    REPLACED = "replaced"  # the same file was imported again with other answers
    REMOVED = "removed"


class ReadStream(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageFile:
    """A file that the user chose. The app forgets it when it is imported or closed."""

    id: str
    name: str
    path: Path
    size: int
    open: Callable[[], BinaryIO] = field(repr=False)
    is_copy: bool
    """True when it came through a browser. The copy is encrypted, and the app deletes it afterwards."""
    layout: reading.Layout
    sample: tuple[reading.SourceLine, ...] = field(repr=False)
    sha256: str | None
    """Only for files up to 256 MB, so that a known file is noticed at once."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ColumnView:
    name: str
    examples: tuple[str, ...]
    is_text: bool
    """Prompts, answers and lists. The import never reads them."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadLine:
    """One line of the sample: what stands there, and what the app understood."""

    number: int
    cells: dict[mapping.UsageRole, str]
    use: interpret.Use | None
    moment: values.Moment | None
    problem: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Preview:
    mapping: UsageMapping
    """With everything filled in that the sample shows without any doubt."""
    questions: tuple[interpret.Question, ...]
    lines: tuple[ReadLine, ...]
    sample_lines: int
    skipped: dict[str, int]
    assumptions: tuple[str, ...]
    already_imported: UsageImportRow | None


class _CancelledError(Exception):
    pass


class UsageService:
    def __init__(
        self,
        pricing: Pricing,
        projects: Projects,
        audit: Audit,
        kept: Callable[[], WorkspaceFiles],
        now: Callable[[], datetime],
        new_id: Callable[[], str],
        copies: Callable[[], Path],
        in_background: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._pricing = pricing
        self._projects = projects
        self._audit = audit
        self._kept = kept
        self._now = now
        self._new_id = new_id
        self._copies = copies
        self._in_background = in_background or _one_after_the_other()
        self._engine_run = new_id()
        self._files: dict[str, UsageFile] = {}
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()

    # files

    def open_path(self, path: Path, name: str | None = None) -> UsageFile:
        """Look at a file on this computer. Nothing is copied."""
        name = name or path.name
        try:
            if not path.is_file():
                raise reading.not_readable(name)
        except (OSError, ValueError):
            raise reading.not_readable(name) from None
        return self._open(
            path, name, lambda: path.open("rb", buffering=0), path.stat().st_size, is_copy=False
        )

    def open_stream(self, stream: ReadStream, name: str) -> UsageFile:
        """Keep a file that a browser sends until it is imported."""
        folder = self._copies()
        folder.mkdir(parents=True, exist_ok=True)
        size = 0
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as copy:
            path = Path(copy.name)
            try:
                writer = self._kept().writer(cast(BinaryIO, copy))
                while block := stream.read(_BLOCK):
                    size += writer.write(block)
                writer.finish(path.name)
                copy.flush()
            except BaseException as error:
                copy.close()
                path.unlink(missing_ok=True)
                if isinstance(error, OSError):
                    raise FitError(
                        "usage_disk_full",
                        f"“{name}” could not be kept, because the disk is full or cannot be written to.",
                        "Free some space, then choose the file again.",
                        status=507,
                    ) from None
                raise
        try:
            read = partial(self._read_copy, path)
            return self._open(path, name, read, size, is_copy=True)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def _read_copy(self, path: Path) -> BinaryIO:
        return self._kept().reader(path.open("rb"), path.name)

    def _open(
        self, path: Path, name: str, read: Callable[[], BinaryIO], size: int, *, is_copy: bool
    ) -> UsageFile:
        layout = reading.find_layout(read, name)
        with reading.UsageReader(read(), layout) as reader:
            sample = tuple(islice(reader.lines(), SAMPLE_LINES))
            digest = reader.digest() if size <= _CHECK_AT_ONCE else None
        if not sample:
            raise FitError(
                "usage_file_empty",
                f"“{name}” has no lines below the names of its columns.",
                "Export the file again, with the usage in it.",
            )
        file = UsageFile(
            id=self._new_id(),
            name=name,
            path=path,
            size=size,
            open=read,
            is_copy=is_copy,
            layout=layout,
            sample=sample,
            sha256=digest,
        )
        with self._lock:
            old = list(self._files.values())[: max(0, len(self._files) - _FILES_OPEN + 1)]
            self._files[file.id] = file
        for each in old:
            self.close_file(each.id)
        return file

    def file(self, file_id: str) -> UsageFile:
        with self._lock:
            found = self._files.get(file_id)
        if found is None:
            raise FitError(
                "usage_file_not_found",
                "The app no longer has this file open.",
                "Choose the file again.",
                status=404,
            )
        return found

    def close_file(self, file_id: str) -> None:
        with self._lock:
            found = self._files.pop(file_id, None)
        if found is not None and found.is_copy:
            found.path.unlink(missing_ok=True)

    def columns(self, file: UsageFile) -> tuple[ColumnView, ...]:
        names = file.layout.columns or tuple(
            dict.fromkeys(name for line in file.sample for name in line.values)
        )
        views = []
        for name in names:
            cells = [line.values.get(name) for line in file.sample]
            is_text = mapping.looks_like_text(name, cells) or any(
                isinstance(cell, reading.TextOnly) for cell in cells
            )
            shown = dict.fromkeys(
                " ".join(str(cell).split())[:60] for cell in cells if not values.is_missing(cell)
            )
            examples = () if is_text else tuple(islice(shown, 3))
            views.append(ColumnView(name=name, examples=examples, is_text=is_text))
        return tuple(views)

    def propose(self, file: UsageFile) -> tuple[UsageMapping, str | None]:
        """A saved mapping that fits this file, with its name. Otherwise a guess from the names."""
        columns = self.columns(file)
        there = {column.name for column in columns}
        for saved in self.mappings():
            chosen = UsageMapping.model_validate(saved.mapping)
            if chosen.columns and set(chosen.columns.values()) <= there:
                return chosen, saved.name
        found = mapping.guess_columns(
            [column.name for column in columns], {c.name for c in columns if c.is_text}
        )
        currency = None if mapping.UsageRole.CURRENCY in found else mapping.guess_currency(found)
        return interpret.fill_in(UsageMapping(columns=found, currency=currency), file.sample), None

    def preview(self, file: UsageFile, chosen: UsageMapping, project_id: str) -> Preview:
        """What the app understands. Nothing is saved."""
        self._check_columns(file, chosen)
        values.zone_named(chosen.time_zone)
        filled = interpret.fill_in(chosen, file.sample)
        interpreter = interpret.Interpreter(filled, self._now().date())
        shown: list[ReadLine] = []
        skipped: dict[str, int] = {}
        for line in file.sample:
            found = interpreter.read(line)
            problem = found.code if isinstance(found, interpret.Skipped) else ""
            if problem:
                skipped[problem] = skipped.get(problem, 0) + 1
            if len(shown) < SHOWN_LINES:
                shown.append(self._read_line(line, filled, interpreter, found, problem))
        return Preview(
            mapping=filled,
            questions=interpret.questions(filled, file.sample),
            lines=tuple(shown),
            sample_lines=len(file.sample),
            skipped=skipped,
            assumptions=interpret.assumptions(filled),
            already_imported=self._import_of(project_id, file.sha256),
        )

    @staticmethod
    def _read_line(
        line: reading.SourceLine,
        chosen: UsageMapping,
        interpreter: interpret.Interpreter,
        found: interpret.Use | interpret.Skipped,
        problem: str,
    ) -> ReadLine:
        try:
            moment = interpreter.moment(line) if not line.problem else None
        except values.UnreadableError:
            moment = None
        cells = {}
        for role, column in chosen.columns.items():
            cell = line.values.get(column)
            cells[role] = "" if cell is None else " ".join(str(cell).split())[:60]
        return ReadLine(
            number=line.number,
            cells=cells,
            use=found if isinstance(found, interpret.Use) else None,
            moment=moment,
            problem=problem,
        )

    def _check_columns(self, file: UsageFile, chosen: UsageMapping) -> None:
        there = {column.name: column for column in self.columns(file)}
        for role, name in chosen.columns.items():
            if name not in there:
                raise FitError(
                    "usage_column_not_found",
                    f"The file has no column “{name}”.",
                    "Choose another column for it, or leave it out.",
                )
            if there[name].is_text and role in mapping.NAMES:
                raise FitError(
                    "usage_column_is_text",
                    f"The column “{name}” holds texts such as prompts. The app does not import them here.",
                    "Choose a column with short names, or leave it out.",
                )

    # imports

    def start_import(
        self,
        file_id: str,
        project_id: str,
        chosen: UsageMapping,
        *,
        replace: bool = False,
        save_as: str | None = None,
    ) -> UsageImportRow:
        """Read the whole file in the background. ``replace`` takes the place of an earlier import
        of the same file, for example with another column for the task."""
        self._projects.get(project_id)
        file = self.file(file_id)
        self._check_columns(file, chosen)
        values.zone_named(chosen.time_zone)
        needed = [q for q in interpret.questions(chosen, file.sample) if q.needed]
        if needed:
            raise FitError(
                "usage_answer_needed", needed[0].text, "Answer this first, then import the file."
            )
        known = self._import_of(project_id, file.sha256)
        if known is not None and not replace:
            raise _already_there(file.name, known)
        row = UsageImportRow(
            id=self._new_id(),
            project_id=project_id,
            file_name=file.name[:300],
            size=file.size,
            sha256=None,
            state=UsageImportState.RUNNING,
            engine_run=self._engine_run,
            created_at=self._now(),
            mapping=chosen.model_dump(mode="json", exclude_none=True),
        )
        with db.session() as session:
            session.add(row)
            self._audit.record(
                "fit.usage_import_started",
                "usage_import",
                row.id,
                {"size": file.size, "replace": replace},
                project_id=project_id,
                session=session,
            )
            if save_as:
                self._save_mapping(session, project_id, save_as, chosen)
        with self._lock:
            # From here on the import owns the file.
            self._files.pop(file_id, None)
        self._in_background(lambda: self._run(row.id, project_id, file, chosen, replace=replace))
        return self.get_import(row.id)

    def _run(
        self,
        import_id: str,
        project_id: str,
        file: UsageFile,
        chosen: UsageMapping,
        *,
        replace: bool,
    ) -> None:
        try:
            self._read_all(import_id, project_id, file, chosen, replace=replace)
        except _CancelledError:
            self._stopped(import_id, UsageImportState.CANCELLED, None)
        except FitError as error:
            self._stopped(import_id, UsageImportState.FAILED, error)
        except OSError:
            log.warning("The usage import %s could not read its file", import_id, exc_info=True)
            self._stopped(import_id, UsageImportState.FAILED, reading.not_readable(file.name))
        except Exception:
            log.exception("The usage import %s failed", import_id)
            unexpected = FitError(
                "usage_import_failed",
                "The import stopped because of an error in the app. Nothing was added.",
                "Try again. If it happens again, send the log file to support.",
            )
            self._stopped(import_id, UsageImportState.FAILED, unexpected)
        finally:
            self._cancelled.discard(import_id)
            if file.is_copy:
                file.path.unlink(missing_ok=True)

    def _read_all(
        self,
        import_id: str,
        project_id: str,
        file: UsageFile,
        chosen: UsageMapping,
        *,
        replace: bool,
    ) -> None:
        def write(rows: list[dict[str, Any]]) -> None:
            ready = [{**row, "import_id": import_id, "project_id": project_id} for row in rows]
            for start in range(0, len(ready), 5_000):
                with db.session() as session:
                    session.execute(insert(UsageRow), ready[start : start + 5_000])

        interpreter = interpret.Interpreter(chosen, self._now().date())
        grouper = Grouper(self._price_finder(project_id), write)
        last_look = time.monotonic()
        with reading.UsageReader(
            file.open(), file.layout, only_columns=frozenset(chosen.columns.values())
        ) as reader:
            for count, line in enumerate(reader.lines()):
                found = interpreter.read(line)
                if isinstance(found, interpret.Skipped):
                    grouper.skip(line.number, found)
                else:
                    grouper.add(line.number, found)
                if count % _LOOK_EVERY == 0:
                    if import_id in self._cancelled:
                        raise _CancelledError
                    if time.monotonic() - last_look > 1:
                        last_look = time.monotonic()
                        self._note_progress(import_id, reader.bytes_read, count + 1)
            digest = reader.digest()
            size = reader.bytes_read
        grouper.hand_on()
        self._finish(import_id, project_id, digest, size, grouper.tally, chosen, replace=replace)

    def _note_progress(self, import_id: str, done: int, lines: int) -> None:
        with db.session() as session:
            session.execute(
                update(UsageImportRow)
                .where(UsageImportRow.id == import_id)
                .values(bytes_read=done, lines_read=lines)
            )

    def _finish(
        self,
        import_id: str,
        project_id: str,
        digest: str,
        size: int,
        tally: Tally,
        chosen: UsageMapping,
        *,
        replace: bool,
    ) -> None:
        with db.session() as session:
            row = session.get_one(UsageImportRow, import_id)
            row.sha256 = digest
            row.bytes_read = row.size = size
            row.lines_read = tally.lines
            row.finished_at = self._now()
            known = _import_of(session, project_id, digest)
            if known is not None and not replace:
                row.state = UsageImportState.ALREADY_IMPORTED
                row.other_import = known.id
                _delete_rows(session, import_id)
            else:
                if known is not None:
                    known.state = UsageImportState.REPLACED
                    known.other_import = import_id
                    _delete_rows(session, known.id)
                    session.flush()  # the index allows one import of a file at a time
                row.state = UsageImportState.DONE
            row.report = _report(tally, chosen, _shared_days(session, project_id, import_id))
            self._audit.record(
                "fit.usage_imported",
                "usage_import",
                import_id,
                {
                    "state": str(row.state),
                    "sha256": digest,
                    "lines": tally.lines,
                    "counted": tally.counted,
                },
                project_id=project_id,
                session=session,
            )

    def _stopped(self, import_id: str, state: UsageImportState, error: FitError | None) -> None:
        with db.session() as session:
            row = session.get_one(UsageImportRow, import_id)
            row.state = state
            row.finished_at = self._now()
            row.problem = error.detail if error else None
            row.next_step = error.next_step if error else None
            _delete_rows(session, import_id)
            self._audit.record(
                "fit.usage_import_stopped",
                "usage_import",
                import_id,
                {"state": str(state), "code": error.code if error else None},
                result=AuditResult.FAILED if error else AuditResult.SUCCEEDED,
                project_id=row.project_id,
                session=session,
            )

    def cancel(self, import_id: str) -> UsageImportRow:
        row = self.get_import(import_id)
        if row.state == UsageImportState.RUNNING:
            self._cancelled.add(import_id)
        return row

    def remove(self, import_id: str, reason: str) -> UsageImportRow:
        """Take the numbers of an import out of the ranking. The import stays on the record."""
        reason = reason.strip()
        if not reason:
            raise FitError(
                "usage_reason_needed",
                "Removing usage needs a reason, because it changes the ranking.",
                "Write why, for example “Counted twice with the export of November”.",
            )
        with db.session() as session:
            row = session.get(UsageImportRow, import_id)
            if row is None:
                raise _import_not_found()
            if row.state != UsageImportState.DONE:
                raise FitError(
                    "usage_not_counted",
                    "This import does not count, so there is nothing to remove.",
                    "Look at the list of imports to see which ones count.",
                    status=409,
                )
            row.state = UsageImportState.REMOVED
            _delete_rows(session, import_id)
            self._audit.record(
                "fit.usage_removed",
                "usage_import",
                import_id,
                {"reason": reason[:300]},
                project_id=row.project_id,
                session=session,
            )
        return self.get_import(import_id)

    def get_import(self, import_id: str) -> UsageImportRow:
        with db.read_session() as session:
            row = session.get(UsageImportRow, import_id)
        if row is None:
            raise _import_not_found()
        return row

    def imports(self, project_id: str) -> Sequence[UsageImportRow]:
        """All imports of a project, the newest first."""
        with db.read_session() as session:
            return session.scalars(
                select(UsageImportRow)
                .where(UsageImportRow.project_id == project_id)
                .order_by(UsageImportRow.id.desc())
                .limit(500)
            ).all()

    def _import_of(self, project_id: str, sha256: str | None) -> UsageImportRow | None:
        with db.read_session() as session:
            return _import_of(session, project_id, sha256)

    def clean_up(self) -> None:
        """At the start: end the imports of an engine that stopped, and delete copies of files."""
        shutil.rmtree(self._copies(), ignore_errors=True)
        with db.read_session() as session:
            open_ones = session.scalars(
                select(UsageImportRow.id).where(
                    UsageImportRow.state == UsageImportState.RUNNING,
                    UsageImportRow.engine_run != self._engine_run,
                )
            ).all()
        closed = FitError(
            "usage_import_interrupted",
            "The app was closed during this import. Nothing was added.",
            "Import the file again.",
        )
        for import_id in open_ones:
            self._stopped(import_id, UsageImportState.FAILED, closed)

    # saved mappings

    def mappings(self) -> Sequence[UsageMappingRow]:
        """Those of all projects of this person, because two teams often get the same kind of file. The
        one used last comes first."""
        with db.read_session() as session:
            return session.scalars(
                select(UsageMappingRow).order_by(UsageMappingRow.used_at.desc())
            ).all()

    def _save_mapping(
        self, session: Session, project_id: str, name: str, chosen: UsageMapping
    ) -> None:
        saved = session.scalar(
            select(UsageMappingRow).where(
                UsageMappingRow.project_id == project_id, UsageMappingRow.name == name
            )
        )
        # The day belongs to one file, not to the next one.
        content = chosen.model_dump(mode="json", exclude_none=True, exclude={"day_for_all"})
        now = self._now()
        if saved is None:
            saved = UsageMappingRow(
                id=self._new_id(),
                project_id=project_id,
                name=name,
                mapping=content,
                created_at=now,
                used_at=now,
            )
            session.add(saved)
        else:
            saved.mapping = content
            saved.used_at = now
        self._audit.record(
            "fit.usage_mapping_saved",
            "usage_mapping",
            saved.id,
            {"name": name},
            project_id=project_id,
            session=session,
        )

    def delete_mapping(self, mapping_id: str) -> None:
        with db.session() as session:
            row = session.get(UsageMappingRow, mapping_id)
            if row is None:
                raise FitError(
                    "usage_mapping_not_found",
                    "These saved columns no longer exist.",
                    "Load the list again.",
                    status=404,
                )
            session.delete(row)
            self._audit.record(
                "fit.usage_mapping_deleted",
                "usage_mapping",
                mapping_id,
                {"name": row.name},
                project_id=row.project_id,
                session=session,
            )

    # prices of models

    def _price_finder(self, project_id: str) -> PriceFinder:
        with db.read_session() as session:
            rows = session.scalars(
                select(UsageModelRow).where(UsageModelRow.project_id == project_id)
            )
            chosen = {row.name: (row.item, row.path) for row in rows}
        return PriceFinder(self._pricing, chosen, self._now())

    def price_of(self, project_id: str, model: str, day: date) -> TokenPrice | None:
        """The price behind a model name in the imported files, or None."""
        price, _ = self._price_finder(project_id).price(model, day)
        return price

    def choose_price(self, project_id: str, model: str, item: str, path: str) -> int:
        """Say which price belongs to a model name in the files. Returns how many groups changed."""
        self._projects.get(project_id)
        way = str(PurchasePath.parse(path))
        self._pricing.price(item, way, self._now()).require()
        with db.session() as session:
            row = session.get(UsageModelRow, (project_id, model))
            if row is None:
                row = UsageModelRow(project_id=project_id, name=model)
                session.add(row)
            row.item, row.path, row.changed_at = item, way, self._now()
            self._audit.record(
                "fit.usage_price_chosen",
                "usage_model",
                project_id,
                {"model": model[:200], "item": item, "path": way},
                project_id=project_id,
                session=session,
            )
        return self.calculate_again(project_id, model)

    def calculate_again(self, project_id: str, model: str | None = None) -> int:
        """Use the prices of now for every spend that the files do not give."""
        finder = self._price_finder(project_id)
        changed = 0
        after = 0
        while True:
            with db.session() as session:
                query = (
                    select(UsageRow)
                    .where(
                        UsageRow.project_id == project_id,
                        UsageRow.spend_basis != UsageSpendBasis.FILE,
                        UsageRow.id > after,
                    )
                    .order_by(UsageRow.id)
                    .limit(5_000)
                )
                if model is not None:
                    query = query.where(UsageRow.model == model)
                rows = session.scalars(query).all()
                for row in rows:
                    new = calculated(finder, {c: getattr(row, c) for c in _FOR_PRICE})
                    if any(getattr(row, name) != value for name, value in new.items()):
                        changed += 1
                        for name, value in new.items():
                            setattr(row, name, value)
                if rows:
                    after = rows[-1].id
                if len(rows) < 5_000:
                    if changed:
                        self._audit.record(
                            "fit.usage_calculated_again",
                            "project",
                            project_id,
                            {"changed": changed},
                            project_id=project_id,
                            session=session,
                        )
                    return changed


_FOR_PRICE = (
    "model",
    "day",
    "requests",
    "input_tokens",
    "output_tokens",
    "output_assumed",
    "cached_tokens",
    "cache_write_tokens",
)


def _import_not_found() -> FitError:
    return FitError(
        "usage_import_not_found",
        "This import does not exist.",
        "Go back to the list of imports.",
        status=404,
    )


def _already_there(name: str, known: UsageImportRow) -> FitError:
    day = known.created_at.date().isoformat()
    return FitError(
        "usage_already_imported",
        f"“{name}” was already imported on {day}, as “{known.file_name}”. Nothing was added.",
        "To use other columns or rules for it, choose “Replace the earlier import”.",
        status=409,
    )


def _import_of(session: Session, project_id: str, sha256: str | None) -> UsageImportRow | None:
    if sha256 is None:
        return None
    return session.scalar(
        select(UsageImportRow).where(
            UsageImportRow.project_id == project_id,
            UsageImportRow.sha256 == sha256,
            UsageImportRow.state == UsageImportState.DONE,
        )
    )


def _delete_rows(session: Session, import_id: str) -> None:
    session.execute(delete(UsageRow).where(UsageRow.import_id == import_id))


def _shared_days(session: Session, project_id: str, import_id: str) -> list[dict[str, Any]]:
    """Other files with use of the same day, task, agent and model. They may count it twice."""
    mine, other = aliased(UsageRow), aliased(UsageRow)
    found = session.execute(
        select(UsageImportRow.file_name, func.count(func.distinct(mine.day)))
        .select_from(mine)
        .join(
            other,
            (other.project_id == mine.project_id)
            & (other.day == mine.day)
            & (other.task == mine.task)
            & (other.agent == mine.agent)
            & (other.model == mine.model),
        )
        .join(UsageImportRow, UsageImportRow.id == other.import_id)
        .where(
            mine.import_id == import_id,
            other.import_id != import_id,
            mine.project_id == project_id,
            UsageImportRow.state == UsageImportState.DONE,
        )
        .group_by(UsageImportRow.id, UsageImportRow.file_name)
    )
    return [{"file_name": name, "days": days} for name, days in found]


def _report(tally: Tally, chosen: UsageMapping, shared: list[dict[str, Any]]) -> dict[str, Any]:
    """Whole numbers are text, because JSON readers round large ones."""
    return {
        "lines": tally.lines,
        "counted": tally.counted,
        "requests": str(tally.requests),
        "input_tokens": str(tally.input_tokens),
        "output_tokens": str(tally.output_tokens),
        "assumed_output_tokens": str(tally.assumed_output_tokens),
        "spend": {
            currency: str(Money.from_picos(picos, currency).to_decimal())
            for currency, picos in sorted(tally.spend_picos.items())
        },
        "without": tally.without,
        "skipped": [
            {"code": code, "count": s.count, "lines": s.lines, "examples": s.examples}
            for code, s in sorted(tally.skipped.items(), key=lambda pair: -pair[1].count)
        ],
        "assumptions": list(interpret.assumptions(chosen)),
        "shared_days": shared,
    }


def _one_after_the_other() -> Callable[[Callable[[], None]], None]:
    """Runs one import at a time in a thread, until ``core.jobs`` (#28) is here."""
    turn = threading.Lock()

    def start(work: Callable[[], None]) -> None:
        def run() -> None:
            with turn:
                work()

        threading.Thread(target=run, name="fit-usage-import", daemon=True).start()

    return start
