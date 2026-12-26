"""The side of the desktop: says what would be sent, and sends it in parts to a team server.

Every request runs in the engine, one part at a time. So the sign-in to the server never enters the process of a job.
"""

from __future__ import annotations

import hashlib
import logging
import platform
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from nx_engine import __version__
from nx_engine.contracts.desktop import (
    Desktop,
    ServerAwayError,
    ServerProblemError,
    ServerSignedOutError,
    TeamServer,
    TeamServers,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    Export,
    Exports,
    ExportWanted,
    FileKind,
    Gates,
    NotInExport,
    Registry,
    Version,
)
from nx_engine.contracts.security import AuditResult, Security
from nx_engine.core import db, disks, host, jobs, registry
from nx_engine.core.errors import AppError, ConflictError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel, utc_now
from nx_engine.modules.publishing.models import SendingRow
from nx_engine.modules.publishing.wire import (
    SMALLEST_PART,
    Announcement,
    Arrival,
    ArrivalState,
    DecisionThere,
    NewArrival,
    ProjectThere,
    UsedModel,
    Welcome,
)

log = logging.getLogger(__name__)

API = "/api/v1/publishing"
PATIENCE = 600.0
"""Seconds without any answer until the job gives up (proposed). The user can let it go on later."""
KEEP = timedelta(days=7)
"""How long the file of an unfinished sending stays here (proposed), like an export that nobody saves."""
SENDING = httpx.Timeout(60.0, connect=10.0)
"""Long enough for the smallest part at 0.1 Mbit/s."""
_GATEWAY = frozenset({502, 503, 504})


class SendingNotFoundError(NotFoundError):
    """There is no such sending in this workspace."""

    code = "publishing.sending_not_found"

    def __init__(self) -> None:
        super().__init__("This is not in the workspace.", next_step="Publish the version again.")


class AccessLostError(ConflictError):
    """The server does not let this person build there any more."""

    code = "publishing.access_lost"

    def __init__(self, server: str) -> None:
        super().__init__(
            f"“{server}” does not let you add to this project any more, so the upload has stopped.",
            next_step="Ask an admin of the server for the role Builder in this project, then publish again.",
        )


class NoPublishingThereError(ConflictError):
    """The server is older than this function."""

    code = "publishing.no_publishing_there"

    def __init__(self, server: TeamServer) -> None:
        super().__init__(
            f"“{server.name}” has version {server.version} and cannot take model lines. This app has version "
            f"{__version__}.",
            next_step="Ask the person who runs the server to update it, then publish again.",
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    """One thing that goes along."""

    kind: FileKind
    name: str
    files: int
    size_bytes: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """What would leave this computer. Nothing has left it yet."""

    export_id: str
    """Exactly this is sent afterwards."""
    version_id: str
    line_name: str
    number: int
    with_rows: bool
    parts: tuple[Part, ...]
    left_out: tuple[NotInExport, ...]
    decisions: int
    size_bytes: int


# --- Before anything leaves the computer ----------------------------------------------------------------------


def plan(version_id: str, *, with_rows: bool) -> Plan:
    """Put together what would be sent, and list it with its size."""
    version = registry.get(Registry).get(version_id)
    line = registry.get(Projects).get_line(version.line_id)
    # The cases of a test are texts from the documents too.
    wanted = ExportWanted(datasets=with_rows, tests=with_rows)
    export = registry.get(Exports).prepare(version_id, wanted)
    return Plan(
        export_id=export.id,
        version_id=version.id,
        line_name=line.name,
        number=version.number,
        with_rows=_has_rows(export),
        parts=tuple(_parts(export)),
        left_out=tuple(export.content.left_out),
        decisions=len(_decisions(version)),
        size_bytes=export.size_bytes,
    )


def _has_rows(export: Export) -> bool:
    return any(it.folder is not None for it in export.content.datasets)


def _parts(export: Export) -> Iterator[Part]:
    """The files of the export, as a person thinks of them."""
    content = export.content
    names = {
        f"{it.folder}/": f"{it.name}, version {it.number}" for it in content.datasets if it.folder
    }
    names |= {it.path: f"{it.name}, version {it.version}" for it in content.tests if it.path}
    found: dict[tuple[FileKind, str], list[int]] = {}
    for file in content.files:
        name = next((name for start, name in names.items() if file.path.startswith(start)), "")
        found.setdefault((file.kind, name), []).append(file.size_bytes)
    for (kind, name), sizes in found.items():
        yield Part(kind=kind, name=name, files=len(sizes), size_bytes=sum(sizes))


def places(server_id: str) -> list[ProjectThere]:
    """The projects of a server that this person may build in."""
    server = _servers().check(server_id)
    with _line_to(server) as line:
        return [ProjectThere.model_validate(it) for it in line.ask("GET", f"{API}/places")]


def begin(
    export_id: str, server_id: str, place: ProjectThere, *, key: str | None = None
) -> SendingRow:
    """Ask the server whether it would take the version, and send it as a job.

    Raises what the server says, such as that a rule there forbids the base model.
    """
    export = registry.get(Exports).get(export_id)
    version = registry.get(Registry).get(export.version_id)
    with_rows = _has_rows(export)
    server = _servers().check(server_id)
    with _line_to(server) as line:
        line.ask("POST", f"{API}/arrivals/check", _announcement(version, place.id, with_rows))
    now = utc_now()
    row = SendingRow(
        id=new_id(),
        version_id=version.id,
        project_id=version.project_id,
        export_id=export.id,
        server_id=server.id,
        server_name=server.name,
        project_there=place.id,
        project_name_there=place.name,
        with_rows=with_rows,
        received_bytes=0,
        state="sending",
        person_name=server.person or registry.get(Security).identity.current().name,
        created_at=now,
        changed_at=now,
    )
    with db.session() as session:
        session.add(row)
        session.flush()
        _submit(session, row, key)
        first = session.scalar(
            select(SendingRow).where(SendingRow.job_id == row.job_id, SendingRow.id != row.id)
        )
        if first is not None:  # The second press of the same button.
            session.delete(row)
            return first
        _note("publishing.version_sent", row, AuditResult.STARTED, session)
    return row


def again(sending_id: str) -> SendingRow:
    """Go on with a sending that has stopped, from the byte that the server has."""
    with db.session() as session:
        row = _row(session, sending_id)
        if row.state != "stopped":
            raise ConflictError(
                "This is on its way, or it has arrived.",
                next_step="Load the page again.",
                code="publishing.not_stopped",
            )
        row.state, row.problem, row.next_step = "sending", None, None
        _submit(session, row, None)
        _note("publishing.version_sent", row, AuditResult.STARTED, session)
        return row


def list_for(version_id: str) -> list[SendingRow]:
    """Newest first."""
    with db.read_session() as session:
        return list(
            session.scalars(
                select(SendingRow)
                .where(SendingRow.version_id == version_id)
                .order_by(SendingRow.id.desc())
                .limit(50)
            )
        )


def get(sending_id: str) -> SendingRow:
    """Raises `SendingNotFoundError`."""
    with db.read_session() as session:
        return _row(session, sending_id)


def _submit(session: Any, row: SendingRow, key: str | None) -> None:
    line = registry.get(Projects).get_line(registry.get(Registry).get(row.version_id).line_id)
    row.job_id = jobs.submit(
        "publishing.send",
        {"sending_id": row.id, "patience": PATIENCE},
        row.project_id,
        title=f"Publish {line.name} to {row.server_name}",
        screen_path=f"/publishing/versions/{row.version_id}",
        key=key,
    )
    row.changed_at = utc_now()
    session.flush()


def _announcement(version: Version, project_there: str, with_rows: bool) -> Announcement:
    line = registry.get(Projects).get_line(version.line_id)
    base = UsedModel(model_id=version.base.model_id, name=version.base.name, is_teacher=False)
    teachers = [
        UsedModel(model_id=it.model_id, name=it.name, is_teacher=True) for it in version.teachers
    ]
    return Announcement(
        app_version=__version__,
        computer=platform.node() or "a computer without a name",
        project_id=project_there,
        source_line_id=line.id,
        source_version_id=version.id,
        line_name=line.name,
        number=version.number,
        models=[base, *teachers],
        has_rows=with_rows,
        decisions=_decisions(version),
    )


def _decisions(version: Version) -> list[DecisionThere]:
    """What people decided about the version and its datasets. The server shows it, and it counts for nothing."""
    gates = registry.get(Gates)
    about = [version.id, *(it.dataset_version_id for it in version.datasets)]
    found = [
        DecisionThere(
            what=decision.request.title[:500],
            is_approved=decision.is_approved,
            reason=decision.reason[:5000],
            decided_by=decision.decided_by.name[:300],
            decided_at=decision.decided_at,
        )
        for subject in about
        for decision in gates.decisions_about(subject)
        if not decision.is_automatic
    ]
    return sorted(found, key=lambda it: it.decided_at, reverse=True)[:200]


# --- The connection ----------------------------------------------------------------------------------------------


class _Line:
    """Questions to one server, and its refusals in its own words."""

    def __init__(self, server: TeamServer, client: httpx.Client) -> None:
        self._server = server
        self._client = client

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        """Send JSON, or the bytes of a part."""
        content = body if isinstance(body, bytes) else None
        sent = None if body is None or content is not None else body.model_dump(mode="json")
        kind = {"content-type": "application/octet-stream"} if content is not None else {}
        try:
            answer = self._client.request(
                method, path, json=sent, content=content, headers=kind, timeout=SENDING
            )
        except httpx.HTTPError as error:
            raise ServerAwayError(self._server.name) from error
        if answer.is_success:
            return answer.json() if answer.content else None
        raise self._problem(answer)

    def _problem(self, answer: httpx.Response) -> AppError:
        try:
            said = answer.json()
        except ValueError:
            said = None
        if not isinstance(said, dict) or not isinstance(said.get("code"), str):
            if answer.status_code == 413:
                return _TooLargeError(self._server.name)
            if answer.status_code == 404:
                return NoPublishingThereError(self._server)
            return ServerAwayError(
                self._server.name, f"answers with the error {answer.status_code}"
            )
        if answer.status_code == 401:
            return ServerSignedOutError(self._server.name, str(said.get("detail") or "")[:500])
        if answer.status_code in _GATEWAY:
            return ServerAwayError(self._server.name, "is not ready")
        return ServerProblemError(
            answer.status_code,
            said["code"][:100],
            str(said.get("title") or "The team server refused this")[:200],
            str(said.get("detail") or "The server gave no reason.")[:2000],
            str(said.get("next_step") or "Try again later.")[:1000],
        )


class _TooLargeError(ServerAwayError):
    """A gateway in front of the server lets no part of this size through."""

    def __init__(self, name: str) -> None:
        super().__init__(name, "does not take parts of this size")


@contextmanager
def _line_to(server: TeamServer) -> Iterator[_Line]:
    with _servers().client(server.id) as client:
        yield _Line(server, client)


def _servers() -> TeamServers:
    return registry.get(Desktop).servers


# --- The job -----------------------------------------------------------------------------------------------------


def _ended(job: jobs.Job) -> None:
    with db.session() as session:
        row = session.get(SendingRow, job.payload["sending_id"])
        if row is None or row.state not in ("sending", "stopped"):
            return
        if job.state is jobs.JobState.CANCELLED:
            row.state = "given_up"
            db.after_commit(lambda: _remove(row.id))
        else:
            row.state = "stopped"
            row.problem = job.reason or "The app was closed."
            row.next_step = job.next_step or "Let it go on."
        row.changed_at = utc_now()
        _note("publishing.version_sent", row, AuditResult.FAILED, session)


@jobs.handler(
    "publishing.send",
    title="Publish to a team server",
    resumable=True,
    retries=2,
    time_limit=timedelta(days=2),
    silent_limit=timedelta(minutes=5),
    on_end=_ended,
)
def send(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """Write the export to a file here once, then send what the server does not have yet."""
    sending_id: str = payload["sending_id"]
    job.progress(0, None, "Writing the export to one file")
    file = Path(job.in_engine(write_file, sending_id))
    total = file.stat().st_size
    patience: float = payload["patience"]
    part = None
    waiting_since: float | None = None
    pause = 1.0
    while True:
        try:
            if part is None:
                step = job.in_engine(open_arrival, sending_id)
                part = step.part_bytes
            elif step.state is ArrivalState.RECEIVING and step.received_bytes < total:
                step = job.in_engine(send_part, sending_id, step.received_bytes, part)
            elif step.state is ArrivalState.RECEIVING:
                step = job.in_engine(finish, sending_id)
            else:
                step = job.in_engine(look_after, sending_id)
            waiting_since, pause = None, 1.0
        except _TooLargeError:
            if part is None or part <= SMALLEST_PART:
                raise
            part = max(part // 2, SMALLEST_PART)
            continue
        except ServerAwayError:
            waiting_since = waiting_since or time.monotonic()
            if time.monotonic() - waiting_since >= patience:
                raise
            job.progress(0, total, "Waiting for the server")
            _wait(job, pause)
            pause = min(pause * 2, 30.0)
            part = None  # The server knows better what has arrived.
            continue
        job.save({"received": step.received_bytes})
        if step.state is ArrivalState.RECEIVING:
            job.progress(step.received_bytes, total, "Sending")
        elif step.state is ArrivalState.CHECKING:
            job.progress(total, total, "The server checks what has arrived")
            _wait(job, pause := min(pause * 1.5, 5.0))
        elif step.state is ArrivalState.REFUSED:
            raise jobs.JobFailedError(
                step.problem or "The server refused the version.",
                next_step=step.next_step or "Ask the person who runs the server.",
            )
        else:
            job.in_engine(arrived, sending_id, step)
            return {"version_there": step.version_id, "line_there": step.line_id}


def _wait(job: jobs.Running, seconds: float) -> None:
    until = time.monotonic() + seconds
    while time.monotonic() < until and not job.stopping:
        time.sleep(0.1)
    if job.stopping:
        job.save(job.checkpoint)


def write_file(sending_id: str) -> str:
    """Runs in the engine. The file stays until the server has all of it, so the parts always fit together."""
    with db.read_session() as session:
        row = _row(session, sending_id)
    file = _file(sending_id)
    if row.digest and file.is_file() and file.stat().st_size == row.size_bytes:
        return str(file)
    exports = registry.get(Exports)
    export = exports.get(row.export_id)
    disks.need_space(file.parent, export.size_bytes)
    found = hashlib.sha256()
    with file.open("wb") as opened:
        for block in exports.stream(export.id):
            found.update(block)
            opened.write(block)
        disks.sync(opened)
    with db.session() as session:
        row = _row(session, sending_id)
        row.size_bytes = file.stat().st_size
        row.digest = found.hexdigest()
        row.arrival_id = None
    return str(file)


def open_arrival(sending_id: str) -> Arrival:
    """Runs in the engine. The line on the server, and the upload that is open there or a new one."""
    row = get(sending_id)
    version = registry.get(Registry).get(row.version_id)
    said = _announcement(version, row.project_there, row.with_rows)
    with _open_line(row) as line:
        if row.arrival_id:
            there = _known(line, row.arrival_id)
            if there is not None:
                return there
        welcome = Welcome.model_validate(line.ask("POST", f"{API}/arrivals/check", said))
        line_id = welcome.line_id or row.line_there or _new_line(line, row, version, said)
        assert row.size_bytes
        assert row.digest
        new = NewArrival(
            announcement=said, line_id=line_id, size_bytes=row.size_bytes, digest=row.digest
        )
        there = Arrival.model_validate(line.ask("POST", f"{API}/arrivals", new))
    with db.session() as session:
        kept = _row(session, sending_id)
        kept.arrival_id, kept.line_there, kept.changed_at = there.id, line_id, utc_now()
    return there


def _known(line: _Line, arrival_id: str) -> Arrival | None:
    try:
        return Arrival.model_validate(line.ask("GET", f"{API}/arrivals/{arrival_id}"))
    except ServerProblemError as error:
        if error.code == "publishing.arrival_not_found":
            return None
        raise


class _NewLine(ContractModel):
    name: str
    task_description: str
    owner_name: str


def _new_line(line: _Line, row: SendingRow, version: Version, said: Announcement) -> str:
    here = registry.get(Projects).get_line(version.line_id)
    path = f"/api/v1/projects/{row.project_there}/lines"
    for name in _names(here.name, said.computer):
        try:
            made = line.ask(
                "POST",
                path,
                _NewLine(
                    name=name, task_description=here.task_description, owner_name=row.person_name
                ),
            )
        except ServerProblemError as error:
            if error.code != "projects.name_taken":
                raise
            continue
        with db.session() as session:
            _row(session, row.id).line_there = made["id"]
        return str(made["id"])
    raise ConflictError(
        f"The project on the server has a model line “{here.name}” already.",
        next_step="Give your model line another name, then publish again.",
        code="publishing.name_taken_there",
    )


def _names(name: str, computer: str) -> tuple[str, ...]:
    return (name, f"{name} ({computer})", f"{name} ({computer}, 2)")


def send_part(sending_id: str, start: int, size: int) -> Arrival:
    """Runs in the engine. One part, or the news that the server has more or less than we thought."""
    row = get(sending_id)
    with _file(sending_id).open("rb") as opened:
        opened.seek(start)
        content = opened.read(size)
    digest = hashlib.sha256(content).hexdigest()
    path = f"{API}/arrivals/{row.arrival_id}/parts?start={start}&digest={digest}"
    with _open_line(row) as line:
        try:
            there = Arrival.model_validate(line.ask("PUT", path, content))
        except ServerProblemError as error:
            if error.code not in ("publishing.wrong_place", "publishing.part_damaged"):
                raise
            there = Arrival.model_validate(line.ask("GET", f"{API}/arrivals/{row.arrival_id}"))
    with db.session() as session:
        kept = _row(session, sending_id)
        kept.received_bytes, kept.changed_at = there.received_bytes, utc_now()
    return there


def finish(sending_id: str) -> Arrival:
    """Runs in the engine."""
    row = get(sending_id)
    with _open_line(row) as line:
        return Arrival.model_validate(line.ask("POST", f"{API}/arrivals/{row.arrival_id}/finish"))


def look_after(sending_id: str) -> Arrival:
    """Runs in the engine. How far the server is with its check."""
    row = get(sending_id)
    with _open_line(row) as line:
        return Arrival.model_validate(line.ask("GET", f"{API}/arrivals/{row.arrival_id}"))


def arrived(sending_id: str, there: Arrival) -> None:
    """Runs in the engine."""
    with db.session() as session:
        row = _row(session, sending_id)
        row.state = "arrived"
        row.version_there = there.version_id
        row.received_bytes = there.size_bytes
        row.changed_at = utc_now()
        _note("publishing.version_sent", row, AuditResult.SUCCEEDED, session)
        db.after_commit(lambda: _remove(sending_id))


@contextmanager
def _open_line(row: SendingRow) -> Iterator[_Line]:
    server = next((it for it in _servers().all() if it.id == row.server_id), None)
    if server is None:
        raise ServerSignedOutError(row.server_name, "It is not set up in this workspace any more.")
    try:
        with _line_to(server) as line:
            yield line
    except ServerProblemError as error:
        # An upload is only visible to who may build in its project, so "not found" says the same.
        if error.status == 403 or error.code == "publishing.arrival_not_found":
            raise AccessLostError(row.server_name) from error
        raise


# --- Small things ------------------------------------------------------------------------------------------------


def tidy() -> None:
    """Remove the files of sendings that nobody went on with."""
    before = utc_now() - KEEP
    with db.session() as session:
        for row in session.scalars(
            select(SendingRow).where(SendingRow.state == "stopped", SendingRow.changed_at < before)
        ):
            row.state = "given_up"
            row.changed_at = utc_now()
        open_ones = set(
            session.scalars(
                select(SendingRow.id).where(SendingRow.state.in_(("sending", "stopped")))
            )
        )
    for file in _folder().glob("*.zip"):
        if file.stem not in open_ones:
            disks.remove(file)


def _row(session: Any, sending_id: str) -> SendingRow:
    row: SendingRow | None = session.get(SendingRow, sending_id)
    if row is None:
        raise SendingNotFoundError
    return row


def _note(action: str, row: SendingRow, result: AuditResult, session: Any) -> None:
    registry.get(Security).audit.record(
        action,
        "version",
        row.version_id,
        {
            "sending_id": row.id,
            "server_id": row.server_id,
            "project_there": row.project_there,
            "line_there": row.line_there,
            "version_there": row.version_there,
            "with_rows": row.with_rows,
            "size_bytes": row.size_bytes,
            "digest": row.digest,
        },
        result=result,
        project_id=row.project_id,
        session=session,
    )


def _folder() -> Path:
    folder = host.workspace().folder / "sendings"
    folder.mkdir(exist_ok=True)
    return folder


def _file(sending_id: str) -> Path:
    return _folder() / f"{sending_id}.zip"


def _remove(sending_id: str) -> None:
    try:
        disks.remove(_file(sending_id))
    except OSError:
        log.warning(
            "The file of a sending could not be removed yet. The app tries again in an hour."
        )
