"""The side of the team server: takes an export in parts, checks it, and gives it to `registry` as a candidate."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select

from nx_engine import __version__
from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.evaluation import EvaluationRun
from nx_engine.contracts.projects import LineNotFoundError, Projects
from nx_engine.contracts.publishing import (
    ArrivalNotFoundError,
    LocalDecision,
    LocalScore,
    LocalSlice,
    NotAllowedThereError,
    Origin,
    PartDamagedError,
    ServerTooOldError,
    WrongPlaceError,
)
from nx_engine.contracts.registry import Exports, Imported, KeyState
from nx_engine.contracts.security import AuditResult, Identity, Right, Security
from nx_engine.core import db, disks, host, jobs, registry
from nx_engine.core.errors import ConflictError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.publishing.models import ArrivalRow, KnownLineRow
from nx_engine.modules.publishing.wire import (
    PART_BYTES,
    Announcement,
    Arrival,
    ArrivalState,
    NewArrival,
    ProjectThere,
    Welcome,
)

log = logging.getLogger(__name__)

KEEP = timedelta(days=1)
"""How long an upload waits for its next part (proposed)."""
BLOCK = 1_000_000
MOST_RUN_BYTES = 50_000_000
_RUN: TypeAdapter[EvaluationRun] = TypeAdapter(EvaluationRun)
_NUMBERS = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_writing = threading.Lock()
"""Two requests with the same part must not both be added."""


class NotAServerError(ConflictError):
    """This is the app of one person, and nobody publishes to it."""

    code = "publishing.not_a_server"

    def __init__(self) -> None:
        super().__init__(
            "Only a team server takes model lines from others.",
            next_step="Choose a team server.",
        )


# --- Before the first byte ---------------------------------------------------------------------------------------


def places() -> list[ProjectThere]:
    """The projects that this person may build in."""
    _need_server()
    identity = _identity()
    return [
        ProjectThere(id=it.id, name=it.name, business_unit=it.business_unit)
        for it in registry.get(Projects).list_projects()
        if not it.is_sample and identity.can(Right.BUILD, it.id)
    ]


def look(wanted: Announcement) -> Welcome:
    """Say whether the server would take this version, and raise the reason when it would not."""
    _need_server()
    if _numbers(wanted.app_version) > _numbers(__version__):
        raise ServerTooOldError(wanted.app_version, __version__)
    project = registry.get(Projects).get(wanted.project_id)
    if project.is_archived or project.is_sample:
        raise NotAllowedThereError(
            f"Nobody can add a model line to “{project.name}”.", "Choose another project."
        )
    line_id = _known_line(wanted)
    warnings: list[str] = []
    for model in wanted.models:
        decision = registry.get(Catalogue).licence_check(
            model.model_id,
            Purpose.TEACHER if model.is_teacher else Purpose.BASE,
            project_id=wanted.project_id,
            line_id=line_id,
            only_look=True,
        )
        if not decision.allowed:
            part = "a teacher" if model.is_teacher else "the base model"
            raise NotAllowedThereError(
                f"“{model.name}” is {part} of it. {decision.reason}", decision.next_step
            )
        warnings += (text for text in decision.warnings if text not in warnings)
    return Welcome(line_id=line_id, warnings=warnings)


def _known_line(wanted: Announcement) -> str | None:
    with db.read_session() as session:
        row = session.get(KnownLineRow, (wanted.project_id, wanted.source_line_id))
    if row is None:
        return None
    try:
        return registry.get(Projects).require_writable(row.line_id).id
    except LineNotFoundError:
        return None


# --- The parts ---------------------------------------------------------------------------------------------------


def begin(new: NewArrival) -> Arrival:
    """Make room for an upload, or go on with the one that broke off."""
    wanted = new.announcement
    look(wanted)
    line = registry.get(Projects).require_writable(new.line_id)
    if line.project_id != wanted.project_id:
        raise LineNotFoundError("This model line is in another project.")
    tidy()
    who = _identity().current()
    now = utc_now()
    with db.session() as session:
        known = session.scalar(
            select(ArrivalRow).where(
                ArrivalRow.project_id == wanted.project_id,
                ArrivalRow.state == ArrivalState.RECEIVING,
                ArrivalRow.person_id == who.id,
                ArrivalRow.line_id == new.line_id,
                ArrivalRow.digest == new.digest,
            )
        )
        if known is not None:
            known.changed_at = now
            return _view(known)
        disks.need_space(_folder(), new.size_bytes)
        row = ArrivalRow(
            id=new_id(),
            project_id=wanted.project_id,
            line_id=new.line_id,
            person_id=who.id,
            person_name=who.name,
            state=ArrivalState.RECEIVING,
            size_bytes=new.size_bytes,
            digest=new.digest,
            announced=wanted.model_dump(mode="json"),
            scores=[],
            notes=[],
            created_at=now,
            changed_at=now,
        )
        session.add(row)
        session.merge(
            KnownLineRow(
                project_id=wanted.project_id,
                source_line_id=wanted.source_line_id,
                line_id=new.line_id,
            )
        )
        _note("publishing.arrival_begun", row, AuditResult.STARTED, session)
        _file(row.id).touch()
        return _view(row)


def get(arrival_id: str) -> Arrival:
    """How far it is. Raises `ArrivalNotFoundError`, also for the upload of somebody else."""
    with db.read_session() as session:
        return _view(_mine(session, arrival_id))


def add_part(arrival_id: str, start: int, digest: str, content: bytes) -> Arrival:
    """Add the bytes that follow. Raises `WrongPlaceError` when others were expected, with their place."""
    if hashlib.sha256(content).hexdigest() != digest:
        raise PartDamagedError
    with _writing:
        with db.read_session() as session:
            row = _mine(session, arrival_id, ArrivalState.RECEIVING)
        file = _file(row.id)
        there = file.stat().st_size if file.exists() else 0
        if start != there or start + len(content) > row.size_bytes:
            raise WrongPlaceError(there)
        with file.open("ab") as opened:
            opened.write(content)
            opened.flush()
            disks.sync(opened)
        with db.session() as session:
            row = _mine(session, arrival_id, ArrivalState.RECEIVING)
            row.changed_at = utc_now()
            return _view(row)


def finish(arrival_id: str) -> Arrival:
    """Everything has arrived. The check goes on as a job."""
    with db.session() as session:
        row = _mine(session, arrival_id)
        if row.state != ArrivalState.RECEIVING:
            return _view(row)  # asked twice
        there = _file(row.id).stat().st_size
        if there != row.size_bytes:
            raise WrongPlaceError(there)
        row.state = ArrivalState.CHECKING
        row.changed_at = utc_now()
        row.job_id = jobs.submit(
            "publishing.take_in",
            {"arrival_id": row.id, "file": str(_file(row.id)), "digest": row.digest},
            row.project_id,
            title=f"Take in {row.announced['line_name']} from {row.person_name}",
        )
        return _view(row)


def drop(arrival_id: str) -> None:
    """The person gave up. Nothing of it stays."""
    with db.session() as session:
        row = _mine(session, arrival_id, ArrivalState.RECEIVING)
        _forget(session, row, "given_up")


def _mine(session: Any, arrival_id: str, state: ArrivalState | None = None) -> ArrivalRow:
    _need_server()
    row: ArrivalRow | None = session.get(ArrivalRow, arrival_id)
    if row is None or row.person_id != _identity().current().id:
        raise ArrivalNotFoundError
    if state is not None and row.state != state:
        raise ArrivalNotFoundError
    return row


def _view(row: ArrivalRow) -> Arrival:
    file = _file(row.id)
    received = file.stat().st_size if file.exists() else 0
    return Arrival(
        id=row.id,
        state=ArrivalState(row.state),
        received_bytes=received if row.state == ArrivalState.RECEIVING else row.size_bytes,
        size_bytes=row.size_bytes,
        part_bytes=PART_BYTES,
        line_id=row.line_id,
        version_id=row.version_id,
        notes=row.notes,
        problem=row.problem,
        next_step=row.next_step,
    )


# --- When all has arrived ----------------------------------------------------------------------------------------


def _ended(job: jobs.Job) -> None:
    """Whatever happened to the job, the person who waits has to hear about it."""
    if job.state is jobs.JobState.SUCCEEDED:
        return
    reason = job.reason or "The check of the upload was stopped."
    refuse(job.payload["arrival_id"], reason, job.next_step or "Publish the version again.")


@jobs.handler(
    "publishing.take_in",
    title="Take in a published version",
    retries=1,
    time_limit=timedelta(hours=2),
    on_end=_ended,
)
def take_in(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """Compare the file with the digest that the desktop named, and register what is in it."""
    file = Path(payload["file"])
    size = file.stat().st_size
    found = hashlib.sha256()
    with file.open("rb") as opened:
        while block := opened.read(BLOCK):
            found.update(block)
            job.progress(opened.tell(), size, "Checking what has arrived")
    if found.hexdigest() != payload["digest"]:
        raise PartDamagedError("The upload")
    scores = scores_in(file)
    job.progress(size, size, "Adding the version")
    return {"version_id": job.in_engine(register, payload["arrival_id"], scores)}


def scores_in(file: Path) -> list[dict[str, Any]]:
    """The results that the desktop measured. One that cannot be read is left out: it decides about nothing."""
    found = []
    with zipfile.ZipFile(file) as archive:
        listed = json.loads(archive.read("export.json"))
        names = {it.get("test_set_id"): it.get("name") for it in listed.get("tests", ())}
        for entry in archive.infolist():
            if not re.fullmatch(r"evaluations/[^/]+\.json", entry.filename):
                continue
            if entry.file_size > MOST_RUN_BYTES:
                continue
            try:
                run = _RUN.validate_json(archive.read(entry))
            except ValidationError:
                log.warning("A test result of a published version could not be read.")
                continue
            if run.score is None:
                continue
            found.append(
                {
                    "run_id": run.id,
                    "test_set_name": names.get(run.test_set_id)
                    or "A test set that did not come along",
                    "test_set_version": run.test_set_version,
                    "cases": run.score.cases,
                    "passed": run.score.passed,
                    "critical_failures": run.critical_failures,
                    "has_blind_cases": run.included_blind,
                    "finished_at": run.finished_at and run.finished_at.isoformat(),
                    "slices": [
                        {"name": it.name, "cases": it.score.cases, "passed": it.score.passed}
                        for it in run.slices
                    ],
                }
            )
    return found


def register(arrival_id: str, scores: list[dict[str, Any]]) -> str:
    """Hand the file to `registry`. The version starts as a candidate, like every import."""
    with db.read_session() as session:
        row = _row(session, arrival_id)
    said = Announcement.model_validate(row.announced)
    look(said)  # a rule may have changed while the upload ran
    exports = registry.get(Exports)
    key_state = exports.look(_file(arrival_id)).key_state
    done = exports.take_in(
        _file(arrival_id),
        line_id=row.line_id,
        note=f"Published by {row.person_name} from {said.computer}, where it is v{said.number} of “{said.line_name}”.",
    )
    with db.session() as session:
        row = _row(session, arrival_id)
        row.state = ArrivalState.TAKEN_IN
        row.version_id = done.version.id
        row.notes = _notes(done, key_state)
        row.scores = scores
        row.changed_at = utc_now()
        _note("publishing.version_taken_in", row, AuditResult.SUCCEEDED, session)
    _remove(arrival_id)
    return done.version.id


def _notes(done: Imported, key_state: KeyState | None) -> list[str]:
    """What the person who published has to know, and those who decide here."""
    parts = [(it.name, it.problem) for it in done.datasets]
    parts += [(it.name, it.problem) for it in done.tests]
    notes = [f"{name}: {problem}" for name, problem in parts if problem]
    if key_state is None:
        notes.append(
            "Nobody signed this version, so somebody has to accept it here before it can be loaded."
        )
    elif key_state in (KeyState.UNKNOWN, KeyState.REFUSED):
        notes.append(
            "This server does not trust the key that signed the version, so somebody has to confirm the key here "
            "before it can be loaded."
        )
    return notes


def refuse(arrival_id: str, problem: str, next_step: str) -> None:
    """Keep the reason, and nothing of the content."""
    with db.session() as session:
        row = session.get(ArrivalRow, arrival_id)
        if row is None:
            return
        row.state = ArrivalState.REFUSED
        row.problem = problem
        row.next_step = next_step
        row.changed_at = utc_now()
        _note("publishing.arrival_refused", row, AuditResult.FAILED, session)
        db.after_commit(lambda: _remove(arrival_id))


def _row(session: Any, arrival_id: str) -> ArrivalRow:
    row: ArrivalRow | None = session.get(ArrivalRow, arrival_id)
    if row is None:
        raise ArrivalNotFoundError
    return row


# --- What nobody will finish ----------------------------------------------------------------------------------


def tidy(now: Callable[[], datetime] = utc_now) -> int:
    """Remove uploads that wait for too long, and those of people who may not build here any more."""
    if not host.current().is_server:
        return 0
    identity = _identity()
    removed = 0
    with identity.whole_server(), db.session() as session:
        for row in session.scalars(
            select(ArrivalRow).where(ArrivalRow.state == ArrivalState.RECEIVING)
        ):
            if row.changed_at < now() - KEEP:
                why = "waited_too_long"
            elif row.person_id and not identity.person_can(
                row.person_id, Right.BUILD, row.project_id
            ):
                why = "access_ended"
            else:
                continue
            _forget(session, row, why)
            removed += 1
        known = set(session.scalars(select(ArrivalRow.id)))
    for file in _folder().glob("*.part"):
        if file.stem not in known:
            disks.remove(file)
    return removed


def _forget(session: Any, row: ArrivalRow, why: str) -> None:
    _note("publishing.arrival_removed", row, AuditResult.SUCCEEDED, session, why=why)
    session.delete(row)
    arrival_id = row.id
    db.after_commit(lambda: _remove(arrival_id))


# --- What the server shows about it afterwards ------------------------------------------------------------------


def origin_of(version_id: str) -> Origin | None:
    """Where a version came from, as it was at its first arrival."""
    with db.read_session() as session:
        row = session.scalar(
            select(ArrivalRow)
            .where(ArrivalRow.version_id == version_id)
            .order_by(ArrivalRow.id)
            .limit(1)
        )
    if row is None:
        return None
    said = Announcement.model_validate(row.announced)
    return Origin(
        version_id=version_id,
        line_id=row.line_id,
        line_name_there=said.line_name,
        number_there=said.number,
        published_by=row.person_name,
        published_at=row.changed_at,
        computer=said.computer,
        has_rows=said.has_rows,
        notes=tuple(row.notes),
        scores=tuple(
            LocalScore(
                **{
                    **it,
                    "finished_at": it["finished_at"] and datetime.fromisoformat(it["finished_at"]),
                    "slices": tuple(LocalSlice(**part) for part in it["slices"]),
                }
            )
            for it in row.scores
        ),
        decisions=tuple(
            LocalDecision(
                what=it.what,
                is_approved=it.is_approved,
                reason=it.reason,
                decided_by=it.decided_by,
                decided_at=it.decided_at,
            )
            for it in said.decisions
        ),
    )


# --- Small things ------------------------------------------------------------------------------------------------


def _note(
    action: str, row: ArrivalRow, result: AuditResult, session: Any, **more: str | int
) -> None:
    said = row.announced
    registry.get(Security).audit.record(
        action,
        "publishing_arrival",
        row.id,
        {
            "line_id": row.line_id,
            "version_id": row.version_id,
            "source_line_id": said["source_line_id"],
            "source_version_id": said["source_version_id"],
            "source_number": said["number"],
            "source_computer": said["computer"],
            "size_bytes": row.size_bytes,
            "digest": row.digest,
            **more,
        },
        result=result,
        project_id=row.project_id,
        session=session,
    )


def _identity() -> Identity:
    return registry.get(Security).identity


def _need_server() -> None:
    if not host.current().is_server:
        raise NotAServerError


def _numbers(version: str) -> tuple[int, ...]:
    found = _NUMBERS.match(version)
    return tuple(int(it) for it in found.groups()) if found else (0, 0, 0)


def _folder() -> Path:
    folder = host.workspace().folder / "arrivals"
    folder.mkdir(exist_ok=True)
    return folder


def _file(arrival_id: str) -> Path:
    return _folder() / f"{arrival_id}.part"


def _remove(arrival_id: str) -> None:
    try:
        disks.remove(_file(arrival_id))
    except OSError:
        log.warning("A file of an upload could not be removed yet. The app tries again in an hour.")
