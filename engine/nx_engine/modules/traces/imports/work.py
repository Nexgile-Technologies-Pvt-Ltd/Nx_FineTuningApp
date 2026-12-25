"""From a file to traces: look at it, choose the fields, store what may be stored (TRC-1).

The file stays in the memory of the engine until it is imported, because personal data is in
it. After a restart, or when it was not used for a while, the user chooses it again.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import islice
from typing import Any

from sqlalchemy import select

from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.contracts.traces import (
    TOPIC_TRACES_STORED,
    AnswerState,
    LeftOut,
    Origin,
    TraceMessage,
    TracesError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.capture import DEFAULT_KEEP_DAYS, Capture, NoSuchAgentError
from nx_engine.modules.traces.cleaning import CleaningFailedError, NotStoredError
from nx_engine.modules.traces.digests import Digests
from nx_engine.modules.traces.imports.choices import (
    ImportChoice,
    Target,
    check,
    incoming,
    paths_in,
)
from nx_engine.modules.traces.imports.detect import Opened, open_file
from nx_engine.modules.traces.imports.entries import Entry, Field, Skipped, Unit
from nx_engine.modules.traces.imports.files import (
    MAX_BYTES,
    FileTooLargeError,
    NotAnImportError,
)
from nx_engine.modules.traces.models import ImportRow
from nx_engine.modules.traces.ports import JOB_IMPORT, Ports
from nx_engine.modules.traces.shape import NotReadableError
from nx_engine.modules.traces.store import (
    Ready,
    Refused,
    count_left_out,
    known,
    prepare,
    write,
)

HELD_FOR = timedelta(minutes=30)
MOST_HELD_BYTES = 300_000_000
_LOOKED_AT = 200
_EXAMPLES = 3
_AT_ONCE = 50
_STEP_SECONDS = 1.0
_LONGEST_NAME = 200


class ImportState(StrEnum):
    CHOOSING = "choosing"
    """The file is here, and nobody has started the import yet."""
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ImportNotFoundError(TracesError):
    code = "traces.import_not_found"
    status = 404
    next_step = "Open the list of imports again."


class FileGoneError(TracesError):
    code = "traces.file_gone"
    status = 410
    next_step = "Choose the file again."

    def __init__(self) -> None:
        super().__init__("The app does not have this file any more, because it never stores it.")


class CannotCleanError(TracesError):
    code = "traces.cannot_clean"
    status = 503
    next_step = "Import the file again later. What was stored already is not stored twice."


class ImportStartedError(TracesError):
    code = "traces.import_started"
    status = 409
    next_step = "Choose the file again to import it with other choices."


@dataclass(frozen=True, slots=True, kw_only=True)
class Look:
    """What the app found in a file."""

    calls: int
    runs: int
    skipped: int
    """Entries without an ID or a time."""
    first_at: datetime
    last_at: datetime
    paths: Sequence[str]
    proposed: ImportChoice


@dataclass(frozen=True, slots=True, kw_only=True)
class Example:
    at: datetime
    messages: Sequence[TraceMessage]
    answer: TraceMessage | None
    state: AnswerState


@dataclass(frozen=True, slots=True, kw_only=True)
class Trial:
    """What an import with this choice would do."""

    total: int
    left_out: Mapping[LeftOut, int]
    examples: Sequence[Example]
    """Without the personal data that the app finds."""
    problem: str | None = None
    """Why there are no examples."""


@dataclass(slots=True)
class _Held:
    opened: Opened
    look: Look
    used_at: datetime
    is_started: bool = False
    entries: Iterator[Entry | Skipped] | None = None
    """How far the import has read."""
    counts: Counter[str] = field(default_factory=Counter)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def size(self) -> int:
        return len(self.opened.content)


class Imports:
    def __init__(self, ports: Ports, capture: Capture, digests: Digests) -> None:
        self._ports = ports
        self._capture = capture
        self._digests = digests
        self._held: dict[str, _Held] = {}
        self._lock = threading.Lock()

    # The file

    def add(self, agent_id: str, file_name: str, data: bytes) -> str:
        """Raises NotAnImportError and what is made from it."""
        if len(data) > MAX_BYTES:
            raise FileTooLargeError(f"This file has more than {MAX_BYTES // 1_000_000} MB.")
        try:
            agent = self._ports.router().get_agent(agent_id)
        except RouterNotFoundError:
            raise NoSuchAgentError("This agent is not there.") from None
        opened = open_file(data)
        # It reads the whole file, so a damaged line at the end is known before anything starts.
        look = _look(opened, self._keep_days(agent_id))
        now = self._ports.now()
        row = ImportRow(
            id=new_id(),
            project_id=agent.project_id,
            agent_id=agent_id,
            file_name=file_name.replace("\\", "/").rsplit("/", 1)[-1][:_LONGEST_NAME],
            origin=opened.layout.origin,
            layout=opened.layout.label,
            settings={},
            state=ImportState.CHOOSING,
            counts={},
            made_by=self._ports.security.identity.current().name,
            made_at=now,
        )
        import_id = row.id
        with self._ports.session() as session:
            session.add(row)
        with self._lock:
            self._held[import_id] = _Held(opened, look, now)
        self.drop_old()
        return import_id

    def drop_old(self) -> None:
        """Lets go of files that nobody uses, the oldest first when there are too many."""
        now = self._ports.now()
        with self._lock:
            idle = sorted(
                (it for it in self._held.items() if not it[1].is_started),
                key=lambda it: it[1].used_at,
            )
            total = sum(it.size for it in self._held.values())
            gone = []
            for import_id, held in idle:
                if held.used_at + HELD_FOR < now or (
                    total > MOST_HELD_BYTES and import_id != idle[-1][0]
                ):
                    gone.append(import_id)
                    total -= held.size
                    del self._held[import_id]
            here = set(self._held)
        with self._ports.session() as session:
            for row in session.scalars(
                select(ImportRow).where(ImportRow.state == ImportState.CHOOSING)
            ):
                if row.id not in here:
                    session.delete(row)

    def forget(self, import_id: str) -> None:
        """The person does not want to import this file."""
        row = self.row(import_id)
        if row.state == ImportState.RUNNING and row.job_id is not None:
            self._ports.jobs.cancel(row.job_id)
            return
        with self._lock:
            self._held.pop(import_id, None)
        if row.state == ImportState.CHOOSING:
            with self._ports.session() as session:
                if (there := session.get(ImportRow, import_id)) is not None:
                    session.delete(there)

    # The list

    def rows(self, project_id: str | None = None) -> Sequence[ImportRow]:
        query = select(ImportRow).where(ImportRow.state != ImportState.CHOOSING)
        if project_id is not None:
            query = query.where(ImportRow.project_id == project_id)
        with self._ports.read_session() as session:
            return list(session.scalars(query.order_by(ImportRow.made_at.desc()).limit(100)))

    def row(self, import_id: str) -> ImportRow:
        # The database shows it only to people who may see its project.
        with self._ports.read_session() as session:
            row = session.get(ImportRow, import_id)
        if row is None:
            raise ImportNotFoundError("This import is not there.")
        return row

    # The choice

    def look(self, import_id: str) -> Look:
        self.row(import_id)
        return self._file(import_id).look

    def _keep_days(self, agent_id: str) -> int:
        row = self._capture.rows().get(agent_id)
        return row.keep_days if row is not None else DEFAULT_KEEP_DAYS

    def try_out(self, import_id: str, choice: ImportChoice) -> Trial:
        """Nothing is stored. It does not need the consent yet, so that a person first sees
        whether the fields are right."""
        row = self.row(import_id)
        opened = self._file(import_id).opened
        target = Target(
            project_id=row.project_id,
            agent_id=row.agent_id,
            origin=Origin(row.origin),
            import_id=import_id,
            choice=choice,
        )
        now = self._ports.now()
        total, left_out = 0, Counter[LeftOut]()
        examples: list[Example] = []
        problem = self._capture.problem()
        for entry in _wanted(opened.entries(), choice.unit):
            total += 1
            try:
                found = incoming(entry, target, self._digests, now)
            except NotStoredError as error:
                left_out[error.reason] += 1
                continue
            if len(examples) < _EXAMPLES and problem is None:
                try:
                    clean = prepare(self._ports.cleaner, self._digests, found).clean
                except CleaningFailedError:
                    problem = "Personal data could not be removed from these entries."
                except (NotStoredError, NotReadableError):
                    continue
                else:
                    examples.append(
                        Example(
                            at=entry.at,
                            messages=clean.said.messages,
                            answer=clean.said.answer,
                            state=found.state,
                        )
                    )
        return Trial(total=total, left_out=left_out, examples=examples, problem=problem)

    # The import

    def start(self, import_id: str, choice: ImportChoice) -> str:
        """Gives the ID of the job."""
        check(choice)
        row = self.row(import_id)
        if row.state != ImportState.CHOOSING:
            raise ImportStartedError("This import has started already.")
        held = self._file(import_id)
        if (problem := self._capture.problem()) is not None:
            raise CannotCleanError(problem)
        if choice.paths.get(Field.CONSENT):
            choice = replace(choice, everybody_agreed="")
        reason = " ".join(choice.everybody_agreed.split())
        settings = _to_json(replace(choice, everybody_agreed=reason))
        with self._ports.session() as session:
            there = session.get_one(ImportRow, import_id)
            there.settings, there.state = settings, ImportState.RUNNING
            self._ports.security.audit.record(
                "traces.import_started",
                "import",
                import_id,
                {
                    "file_name": row.file_name,
                    "origin": row.origin,
                    "agent_id": row.agent_id,
                    "consent_field": choice.paths.get(Field.CONSENT) or None,
                    "everybody_agreed": reason or None,
                    "keep_days": choice.keep_days,
                    "local_only": choice.local_only,
                },
                project_id=row.project_id,
                session=session,
            )
            there.job_id = job_id = self._ports.jobs.submit(
                JOB_IMPORT,
                {"import_id": import_id},
                row.project_id,
                title=f"Import traces from {row.file_name}",
                screen_path=f"/traces/import?project={row.project_id}",
            )
        held.is_started = True
        return job_id

    def step(self, import_id: str) -> tuple[int, bool]:
        """Stores the next entries, for about a second. Gives how many were read, and whether the
        file has come to its end."""
        row = self.row(import_id)
        held = self._file(import_id)
        target = Target(
            project_id=row.project_id,
            agent_id=row.agent_id,
            origin=Origin(row.origin),
            import_id=import_id,
            choice=_from_json(row.settings),
        )
        ends = time.monotonic() + _STEP_SECONDS
        with held.lock:
            if held.entries is None:
                held.entries = held.opened.entries()
            while True:
                part = list(islice(_wanted(held.entries, target.choice.unit), _AT_ONCE))
                self._store(target, part, held.counts)
                if len(part) < _AT_ONCE:
                    return held.counts["read"], True
                if time.monotonic() > ends:
                    return held.counts["read"], False

    def total(self, import_id: str) -> int:
        """How many entries the import reads in all."""
        choice = _from_json(self.row(import_id).settings)
        look = self._file(import_id).look
        return look.calls if choice.unit is Unit.CALLS else look.runs

    def _store(self, target: Target, part: Sequence[Entry], counts: Counter[str]) -> None:
        now = self._ports.now()
        refused: Counter[Refused] = Counter()
        found = []
        for entry in part:
            try:
                found.append(incoming(entry, target, self._digests, now))
            except NotStoredError as error:
                refused[self._refused(target, entry.at, error.reason)] += 1
        ids = {target.project_id: {it.external_id for it in found}}
        with self._ports.read_session() as session:
            there = known(session, target.origin, ids)
        ready: list[Ready] = []
        for it in found:
            if it.external_id in there:
                counts["known"] += 1
                continue
            try:
                ready.append(prepare(self._ports.cleaner, self._digests, it))
            except NotStoredError as error:
                refused[self._refused(target, it.at, error.reason)] += 1
            except NotReadableError:
                refused[self._refused(target, it.at, LeftOut.NOT_READABLE)] += 1
            except CleaningFailedError:
                if not self._capture.cleaning_works(target.project_id):
                    self._capture.stop(target.project_id)
                    raise CannotCleanError(
                        "Personal data could not be removed any more, so the import has stopped."
                    ) from None
                refused[self._refused(target, it.at, LeftOut.CLEANING_FAILED)] += 1
        with self._ports.session() as session:
            stored = write(session, ready, now)[target.project_id]
            count_left_out(session, refused)
            counts["read"] += len(part)
            counts["stored"] += stored
            counts["known"] += len(ready) - stored
            for why, number in refused.items():
                counts[why.reason] += number
            session.get_one(ImportRow, target.import_id).counts = dict(counts)
        if stored:
            self._ports.publish(
                TOPIC_TRACES_STORED, {"project_id": target.project_id, "count": stored}
            )

    @staticmethod
    def _refused(target: Target, at: datetime, reason: LeftOut) -> Refused:
        return Refused(target.agent_id, target.project_id, at.date(), reason)

    def end(self, import_id: str, state: ImportState, problem: str | None = None) -> None:
        """The job is over, however it ended."""
        with self._lock:
            self._held.pop(import_id, None)
        with self._ports.session() as session:
            row = session.get(ImportRow, import_id)
            if row is None or row.state != ImportState.RUNNING:
                return
            row.state, row.problem, row.done_at = state, problem, self._ports.now()
            self._ports.security.audit.record(
                "traces.import_ended",
                "import",
                import_id,
                {"state": state, **{f"{name}_count": count for name, count in row.counts.items()}},
                project_id=row.project_id,
                session=session,
            )

    def end_lost(self) -> None:
        """For imports whose job ended by force, or with the app."""
        with self._ports.read_session() as session:
            rows = list(
                session.scalars(select(ImportRow).where(ImportRow.state == ImportState.RUNNING))
            )
        for row in rows:
            is_starting = row.job_id is None and row.id in self._held
            is_active = row.job_id is not None and self._ports.jobs.is_active(row.job_id)
            if not is_starting and not is_active:
                self.end(row.id, ImportState.FAILED, "The import was stopped before the end.")

    def _file(self, import_id: str) -> _Held:
        with self._lock:
            held = self._held.get(import_id)
            if held is None:
                raise FileGoneError
            held.used_at = self._ports.now()
            return held


def _look(opened: Opened, keep_days: int) -> Look:
    units: Counter[Unit] = Counter()
    skipped, times = 0, list[datetime]()
    first: dict[Unit, list[Entry]] = {unit: [] for unit in Unit}
    for entry in opened.entries():
        if isinstance(entry, Skipped):
            skipped += 1
            continue
        units.update(entry.units)
        if entry.units:
            times = [min([entry.at, *times]), max([entry.at, *times])]
        for unit in entry.units:
            if len(first[unit]) < _LOOKED_AT:
                first[unit].append(entry)
    if not units:
        raise NotAnImportError("There is no request of an agent in this file.")
    paths = paths_in([*first[Unit.CALLS], *first[Unit.RUNS]])
    there = set(paths)
    proposed = {
        which: next((path for path in options if path in there), "")
        for which, options in opened.layout.defaults.items()
    }
    return Look(
        calls=units[Unit.CALLS],
        runs=units[Unit.RUNS],
        skipped=skipped,
        first_at=times[0],
        last_at=times[1],
        paths=paths,
        proposed=ImportChoice(
            unit=Unit.CALLS if units[Unit.CALLS] else Unit.RUNS,
            paths={which: path for which, path in proposed.items() if path},
            keep_days=keep_days,
        ),
    )


def _wanted(entries: Iterator[Entry | Skipped], unit: Unit) -> Iterator[Entry]:
    return (it for it in entries if isinstance(it, Entry) and unit in it.units)


def _to_json(choice: ImportChoice) -> dict[str, Any]:
    return {
        "unit": choice.unit,
        "paths": {which.value: path for which, path in choice.paths.items() if path},
        "yes_value": choice.yes_value,
        "everybody_agreed": choice.everybody_agreed,
        "keep_days": choice.keep_days,
        "local_only": choice.local_only,
    }


def _from_json(settings: Mapping[str, Any]) -> ImportChoice:
    paths = {Field(which): path for which, path in settings["paths"].items()}
    return ImportChoice(**{**settings, "unit": Unit(settings["unit"]), "paths": paths})
