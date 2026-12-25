"""The GPU servers that the user has added: their settings, checks, software and files."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.orm import Session

from nx_engine.contracts.compute import (
    ComputeError,
    Gpu,
    InstalledPack,
    PackKind,
    PackMissingError,
    PackProgress,
    RunState,
    Target,
    TargetBusyError,
    TargetKind,
    TargetNotFoundError,
    TargetUnreachableError,
)
from nx_engine.contracts.security import (
    AuditResult,
    EgressPurpose,
    EgressRefusedError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Security,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.compute.models import RunRow, ServerRow
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import allow_hosts, hosts_of
from nx_engine.modules.compute.packs.progress import CancelledError, Work
from nx_engine.modules.compute.servers import software
from nx_engine.modules.compute.servers.agent import KeyFileError, KeyPasswordError, read_key
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.machine import (
    IN_USE_BYTES,
    OWN_SHARE,
    Looked,
    gpu_for_a_run,
    look,
)
from nx_engine.modules.compute.servers.place import Others
from nx_engine.modules.compute.servers.software import ServerPack
from nx_engine.modules.compute.servers.ssh import (
    HostKeyError,
    ServerSettingsError,
    ShownKey,
    Ssh,
    Stop,
    Way,
)
from nx_engine.modules.compute.settings import Sessions
from nx_engine.modules.compute.verdicts import choose_gpu

log = logging.getLogger(__name__)

FOLDER = "~/.nx-finetuning"
"""Where the app keeps its files on a server, unless the user names another folder."""
NEEDED = (RunState.QUEUED, RunState.RUNNING, RunState.PAUSED)
"""The runs in these states need their server."""


class ServerState(StrEnum):
    NOT_CHECKED = "not_checked"
    CONFIRM_KEY = "confirm_key"
    """The server shows a key that nobody has confirmed yet."""
    KEY_CHANGED = "key_changed"
    """The server shows another key than the confirmed one. It is refused."""
    KEY_PASSWORD = "key_password"
    """The password of the key file is missing or wrong."""
    UNREACHABLE = "unreachable"
    UNFIT = "unfit"
    """It can be reached, and runs cannot work there."""
    NO_SOFTWARE = "no_software"
    READY = "ready"


class ServerInUseError(ComputeError):
    code = "compute.server_in_use"
    next_step = "Cancel these runs, or wait until they have ended. Then remove the server."


class ServerHasFilesError(ComputeError):
    code = "compute.server_has_files"
    status = 409
    next_step = (
        "Check the server again. The app then brings the results back and removes the files. "
        "Or remove the server anyway."
    )


class KeyDiffersError(ComputeError):
    code = "compute.server_key_differs"
    status = 409
    next_step = "Check the server again, and compare the key that it shows now."


@dataclass(frozen=True, slots=True, kw_only=True)
class NewServer:
    """What the user fills in."""

    name: str
    host: str
    port: int = 22
    user: str
    key_path: str | None = None
    key_password: str | None = field(default=None, repr=False)
    session_only: bool = False
    """Keep the password only until the app closes."""
    jump_host: str | None = None
    jump_port: int | None = None
    jump_user: str | None = None
    folder: str = FOLDER
    removes_runs: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyToConfirm:
    at: str
    """The address of the server, or of the jump host."""
    kind: str
    fingerprint: str
    is_jump_host: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Checked:
    """What the last successful check found."""

    looked: Looked
    python: str
    packs: tuple[ServerPack, ...] = ()

    @property
    def pack(self) -> ServerPack | None:
        return next((p for p in reversed(self.packs) if not p.damaged_files), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Server:
    """One server as the screens show it."""

    id: str
    name: str
    host: str
    port: int
    user: str
    key_path: str | None
    has_password: bool
    jump_host: str | None
    jump_port: int | None
    jump_user: str | None
    folder: str
    removes_runs: bool
    gpu_id: str | None
    state: ServerState
    key: KeyToConfirm | None = None
    known_key: str | None = None
    """The fingerprint of the confirmed key."""
    problem: str | None = None
    next_step: str | None = None
    checked_at: datetime | None = None
    checked: Checked | None = None
    installing: PackProgress | None = None
    install_problem: str | None = None
    install_next_step: str | None = None
    software_offered: str | None = None
    """The version that the app would install."""
    software_hosts: tuple[str, ...] = ()
    """Where this computer would load it from."""
    download_bytes: int | None = None
    runs: tuple[str, ...] = ()
    """The names of the runs that need this server."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    """One thing of the app on the server."""

    path: str
    kind: str
    """software, model or run."""
    name: str
    bytes: int
    files: int
    in_use: bool = False


@dataclass(slots=True)
class _Task:
    progress: PackProgress = field(default_factory=lambda: PackProgress(step="Starting"))
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def work(self) -> Work:
        def report(step: str, done: int, total: int) -> None:
            self.progress = PackProgress(step=step, done_bytes=done, total_bytes=total)

        return Work(report=report, is_cancelled=self.stop.is_set)


_CHECKED = TypeAdapter(Checked)


class Servers:
    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        security: Callable[[], Security],
        lists: PackLists,
        downloads: Downloader,
        *,
        ssh: Ssh | None = None,
        reached: Callable[[str], None] = lambda server_id: None,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        """`reached` is called after a successful check, for runs that left files there."""
        self._session = session
        self._read_session = read_session
        self._security = security
        self._lists = lists
        self._downloads = downloads
        self._ssh = ssh or Ssh(security)
        self._reached = reached
        self._wait = wait
        self._lock = threading.Lock()
        self._tasks: dict[str, _Task] = {}
        self._endings: dict[str, tuple[str, str]] = {}

    # --- what there is ---

    def all(self) -> list[Server]:
        with self._read_session() as session:
            rows = list(session.scalars(sa.select(ServerRow).order_by(ServerRow.name)))
        return [self._server(row) for row in rows]

    def get(self, server_id: str) -> Server:
        return self._server(self.row(server_id))

    def row(self, server_id: str) -> ServerRow:
        with self._read_session() as session:
            row = session.get(ServerRow, server_id)
        if row is None:
            raise TargetNotFoundError(f"There is no computer or server with the ID {server_id}.")
        return row

    def _server(self, row: ServerRow) -> Server:
        checked = _checked(row)
        task, ending = self._tasks.get(row.id), self._endings.get(row.id)
        offered = None
        if checked:
            with contextlib.suppress(ComputeError):
                offered = software.offered(self._lists, checked.looked.machine)
        return Server(
            id=row.id,
            name=row.name,
            host=row.host,
            port=row.port,
            user=row.user,
            key_path=row.key_path,
            has_password=row.has_password,
            jump_host=row.jump_host,
            jump_port=row.jump_port,
            jump_user=row.jump_user,
            folder=row.folder,
            removes_runs=row.removes_runs,
            gpu_id=row.gpu_id,
            state=ServerState(row.state),
            key=_key_to_confirm(row),
            known_key=ShownKey(line=row.known_key).fingerprint if row.known_key else None,
            problem=row.problem,
            next_step=row.next_step,
            checked_at=row.checked_at,
            checked=checked,
            installing=task.progress if task else None,
            install_problem=ending[0] if ending and not task else None,
            install_next_step=ending[1] if ending and not task else None,
            software_offered=offered.manifest.version if offered else None,
            software_hosts=hosts_of(offered) if offered else (),
            download_bytes=self._downloads.missing_bytes(offered.manifest.parts)
            if offered
            else None,
            runs=tuple(name for name, _ in self._runs(row.id, *NEEDED)),
        )

    def _runs(self, server_id: str, *states: RunState) -> list[tuple[str, str]]:
        """Name and ID of the runs on this server."""
        query = sa.select(RunRow.name, RunRow.id).where(
            RunRow.target_id == server_id, RunRow.state.in_([state.value for state in states])
        )
        with self._read_session() as session:
            return [(name, run_id) for name, run_id in session.execute(query)]

    # --- for runs ---

    def targets(self) -> list[Target]:
        return [_target(server) for server in self.all()]

    def machine(self, server_id: str) -> tuple[Checked, Gpu | None]:
        """What an estimate counts with. Raises TargetUnreachableError before a check."""
        row = self.row(server_id)
        checked = _checked(row)
        if checked is None:
            raise TargetUnreachableError(
                f"{row.name} was not checked yet.",
                next_step="Open Compute, choose the server, and check it.",
            )
        gpu = choose_gpu(checked.looked.machine, row.gpu_id)
        if gpu and gpu.memory_total_bytes and gpu.memory_free_bytes is not None:
            # A run starts only when nobody else uses the GPU, so it gets all of it.
            most = max(IN_USE_BYTES, round(gpu.memory_total_bytes * OWN_SHARE))
            used = min(gpu.memory_total_bytes - gpu.memory_free_bytes, most)
            gpu = replace(gpu, memory_free_bytes=gpu.memory_total_bytes - used)
        return checked, gpu

    def pack(self, server_id: str) -> InstalledPack:
        """The training software there, as the last check found it."""
        server = self.get(server_id)
        found = server.checked.pack if server.checked else None
        if found is None:
            raise PackMissingError(
                f"The training software is not installed on {server.name}.",
                next_step="Open Compute, choose the server, and install the training software.",
            )
        return InstalledPack(
            kind=software.KIND, version=found.version, root=Path(server.folder), programs={}
        )

    def access(self, server_id: str) -> SavedAccess:
        return SavedAccess(self, server_id)

    def open(self, server_id: str) -> Link:
        """Raises TargetUnreachableError, KeyFileError and EgressRefusedError."""
        row = self.row(server_id)
        return Link.open(self._ssh, self._way(row), row.folder)

    def _way(self, row: ServerRow) -> Way:
        password = None
        if row.has_password:
            try:
                password = self._security().secrets.get(_secret(row.id)).reveal()
            except (SecretNotFoundError, SecretNeedsEntryError):
                raise KeyPasswordError("The password of the key is not on this computer.") from None
        jump = None
        if row.jump_host:
            jump = Stop(
                host=row.jump_host,
                port=row.jump_port or 22,
                user=row.jump_user or row.user,
                known_key=row.known_jump_key,
            )
        return Way(
            server=Stop(host=row.host, port=row.port, user=row.user, known_key=row.known_key),
            jump=jump,
            key=read_key(Path(row.key_path).expanduser(), password) if row.key_path else None,
        )

    # --- changes ---

    def add(self, new: NewServer) -> Server:
        row = ServerRow(
            id=new_id(),
            state=ServerState.NOT_CHECKED.value,
            has_password=False,
            created_at=utc_now(),
            **_fields(new),
        )
        self._check_fields(row)
        self._allow(row)
        self._keep_password(row, new)
        with self._session() as session:
            session.add(row)
            self._audit(row.id, "added", {"host": row.host}, session=session)
        return self.get(row.id)

    def change(self, server_id: str, new: NewServer) -> Server:
        """Another address or folder needs a new check. Another key file needs none."""
        before = self.row(server_id)
        values = _fields(new)
        moved = [name for name in _ADDRESS if values[name] != getattr(before, name)]
        if moved:
            self._refuse_when_needed(before, "changed")
        changed = ServerRow(id=server_id, has_password=before.has_password, **values)
        self._check_fields(changed)
        self._allow(changed)
        self._keep_password(changed, new)
        with self._session() as session:
            row = session.get_one(ServerRow, server_id)
            for name, value in values.items():
                setattr(row, name, value)
            row.has_password = changed.has_password
            if {"host", "port"} & set(moved):
                row.known_key = None
            if {"jump_host", "jump_port"} & set(moved):
                row.known_jump_key = None
            if moved:
                row.state, row.machine = ServerState.NOT_CHECKED.value, None
                row.problem = row.next_step = row.shown_key = row.gpu_id = None
            names = [name for name in values if values[name] != getattr(before, name)]
            self._audit(server_id, "changed", {"fields": ", ".join(names)}, session=session)
        return self.get(server_id)

    def choose_gpu(self, server_id: str, gpu_id: str | None) -> Server:
        """None means one that is free."""
        checked = _checked(self.row(server_id))
        known = [gpu.id for gpu in checked.looked.machine.gpus] if checked else []
        if gpu_id is not None and gpu_id not in known:
            raise ServerSettingsError(
                "This GPU is not in the server any more.", next_step="Check the server again."
            )
        with self._session() as session:
            session.get_one(ServerRow, server_id).gpu_id = gpu_id
            self._audit(server_id, "gpu_chosen", {"gpu_id": gpu_id}, session=session)
        return self.get(server_id)

    def remove(self, server_id: str, *, also_there: bool = False, anyway: bool = False) -> None:
        """Forget the server. `also_there` removes the folder of the app from it first."""
        row = self.row(server_id)
        self._refuse_when_needed(row, "removed")
        with self._lock:
            if server_id in self._tasks:
                raise ServerInUseError(
                    f"The training software is being installed on {row.name}.",
                    next_step="Cancel the installation first.",
                )
        if also_there:
            with self.open(server_id) as link:
                for folder in ("runs", "models", "packs"):
                    if link.remove(folder):
                        raise ComputeError(
                            f"Some files on {row.name} cannot be removed.",
                            next_step=f"Remove the folder {row.folder} on the server yourself.",
                        )
        elif not anyway and (left := self._left(server_id)):
            raise ServerHasFilesError(
                f"Files of {len(left)} ended runs are still on {row.name}: {', '.join(left[:3])}."
            )
        with self._session() as session:
            session.execute(
                sa.update(RunRow).where(RunRow.target_id == server_id).values(is_there=False)
            )
            session.delete(session.get_one(ServerRow, server_id))
            self._audit(server_id, "removed", {"files_too": also_there}, session=session)
        self._security().secrets.delete(_secret(server_id))
        self._endings.pop(server_id, None)

    def with_files(self) -> list[str]:
        """The servers on which ended runs have left files, because the line was down."""
        ended = [state.value for state in RunState if state.is_final]
        query = sa.select(RunRow.target_id).where(RunRow.is_there, RunRow.state.in_(ended))
        with self._read_session() as session:
            return list(session.scalars(query.distinct()))

    def _left(self, server_id: str) -> list[str]:
        query = sa.select(RunRow.name).where(RunRow.target_id == server_id, RunRow.is_there)
        with self._read_session() as session:
            return list(session.scalars(query))

    def _refuse_when_needed(self, row: ServerRow, verb: str) -> None:
        names = [name for name, _ in self._runs(row.id, *NEEDED)]
        if names:
            more = f" and {len(names) - 3} more" if len(names) > 3 else ""
            raise ServerInUseError(
                f"{row.name} cannot be {verb}, because these runs need it: "
                f"{', '.join(f'“{name}”' for name in names[:3])}{more}."
            )

    @staticmethod
    def _check_fields(row: ServerRow) -> None:
        if not row.name:
            raise ServerSettingsError("The server needs a name.")
        Stop(host=row.host, port=row.port, user=row.user).check()
        if row.jump_host:
            Stop(
                host=row.jump_host, port=row.jump_port or 22, user=row.jump_user or row.user
            ).check()
        if not row.folder.startswith(("~/", "/")) or len(row.folder) < 3 or "\n" in row.folder:
            raise ServerSettingsError(
                f"The folder on the server has to begin with “/” or “~/”, for example “{FOLDER}”."
            )

    def _allow(self, row: ServerRow) -> None:
        """The user typed this address and pressed the button, so it is allowed now. A rule
        of the company still wins: then this raises the refusal."""
        egress = self._security().egress
        host, port = (row.jump_host, row.jump_port or 22) if row.jump_host else (row.host, row.port)
        address = f"ssh://{f'[{host}]' if ':' in host else host}:{port}"
        try:
            egress.check(address, EgressPurpose.TRAINING_SERVER)
        except EgressRefusedError as refusal:
            if not refusal.can_be_allowed:
                raise
            egress.allow(
                host,
                port,
                EgressPurpose.TRAINING_SERVER,
                internal=True,
                note=f"GPU server “{row.name}”",
            )

    def _keep_password(self, row: ServerRow, new: NewServer) -> None:
        """An empty field keeps the password that is there, as long as the key is the same."""
        secrets = self._security().secrets
        if new.key_path is None:
            secrets.delete(_secret(row.id))
            row.has_password = False
        elif new.key_password:
            read_key(Path(new.key_path).expanduser(), new.key_password)
            secrets.put(
                _secret(row.id),
                new.key_password,
                label=f"Password of the SSH key for “{row.name}”",
                screen_path=f"/compute/servers/{row.id}",
                session_only=new.session_only,
            )
            row.has_password = True

    def _audit(
        self,
        server_id: str,
        verb: str,
        details: Mapping[str, str | int | None],
        *,
        result: AuditResult = AuditResult.SUCCEEDED,
        session: Session | None = None,
    ) -> None:
        self._security().audit.record(
            f"compute.server_{verb}",
            "server",
            server_id,
            dict(details),
            result=result,
            session=session,
        )

    # --- the check ---

    def check(self, server_id: str) -> Server:
        """Connect, look at the machine, and remember the result. A problem is a result too."""
        row = self.row(server_id)
        try:
            way = self._way(row)
            if way.server.known_key is None or (way.jump and way.jump.known_key is None):
                self._show_key(row, way, ServerState.CONFIRM_KEY)
            else:
                self._look(row)
        except HostKeyError as error:
            self._show_key(row, way, ServerState.KEY_CHANGED, error)
        except KeyPasswordError as error:
            self._note(server_id, ServerState.KEY_PASSWORD, error)
        except (KeyFileError, TargetUnreachableError) as error:
            self._note(server_id, ServerState.UNREACHABLE, error)
        except (EgressRefusedError, SecurityError) as error:
            self._note(server_id, ServerState.UNREACHABLE, error)
        except ComputeError as error:
            self._note(server_id, ServerState.UNFIT, error)
        found = self.get(server_id)
        if found.state in (ServerState.READY, ServerState.NO_SOFTWARE):
            self._reached(server_id)
        return found

    def _look(self, row: ServerRow) -> None:
        with Link.open(self._ssh, self._way(row), row.folder) as link:
            looked = look(link)
            checked = Checked(
                looked=looked, python=link.hello.python, packs=tuple(software.installed(link))
            )
        try:
            software.offered(self._lists, looked.machine)
            state, problem = ServerState.READY if checked.pack else ServerState.NO_SOFTWARE, None
        except ComputeError as error:
            state, problem = ServerState.UNFIT, error
        self._note(row.id, state, problem, checked=checked)

    def _show_key(
        self, row: ServerRow, way: Way, state: ServerState, error: ComputeError | None = None
    ) -> None:
        """Raises TargetUnreachableError."""
        try:
            found = self._ssh.show_key(way)
        except TargetUnreachableError as lost:
            self._note(row.id, ServerState.UNREACHABLE, lost)
            return
        if found is None:
            self._note(row.id, ServerState.UNREACHABLE, error)
            return
        stop, key = found
        with self._session() as session:
            changed = session.get_one(ServerRow, row.id)
            changed.shown_key, changed.shown_by_jump = key.line, stop == way.jump
        self._note(row.id, state, error)

    def _note(
        self,
        server_id: str,
        state: ServerState,
        error: ComputeError | SecurityError | None = None,
        *,
        checked: Checked | None = None,
    ) -> None:
        with self._session() as session:
            row = session.get_one(ServerRow, server_id)
            row.state, row.checked_at = state.value, utc_now()
            row.problem = error.detail if error else None
            row.next_step = error.next_step if error else None
            if state not in (ServerState.CONFIRM_KEY, ServerState.KEY_CHANGED):
                row.shown_key = None
            if checked is not None:
                row.machine = _CHECKED.dump_json(checked).decode()

    def confirm_key(self, server_id: str, shown: str) -> Server:
        """The user has compared the fingerprint `shown` and trusts it. Then check again."""
        with self._session() as session:
            row = session.get_one(ServerRow, server_id)
            if row.shown_key is None or ShownKey(line=row.shown_key).fingerprint != shown:
                raise KeyDiffersError("The server shows another key than the one on the screen.")
            before = row.known_jump_key if row.shown_by_jump else row.known_key
            if row.shown_by_jump:
                row.known_jump_key = row.shown_key
            else:
                row.known_key = row.shown_key
            row.shown_key = None
            self._audit(
                server_id,
                "key_confirmed",
                {
                    "fingerprint": shown,
                    "before": ShownKey(line=before).fingerprint if before else None,
                    "jump_host": bool(row.shown_by_jump),
                },
                session=session,
            )
        return self.check(server_id)

    # --- the training software ---

    def install(self, server_id: str) -> Server:
        """In the background. What can be known before the download is checked here."""
        row = self.row(server_id)
        checked = _checked(row)
        if checked is None or row.state in (ServerState.CONFIRM_KEY, ServerState.KEY_CHANGED):
            raise TargetUnreachableError(
                f"{row.name} was not checked yet.", next_step="Check the server first."
            )
        signed = software.offered(self._lists, checked.looked.machine)
        version = signed.manifest.version
        at_work = self._runs(server_id, RunState.RUNNING)
        there = next((pack for pack in checked.packs if pack.version == version), None)
        if there and there.damaged_files == 0:
            return self.get(server_id)
        if there and at_work:
            raise TargetBusyError(
                f"“{at_work[0][0]}” uses the training software on {row.name} now.",
                next_step="Wait until the run has ended, then install it again.",
            )
        allow_hosts(self._security(), signed)
        installation = software.Installation(
            signed,
            self._downloads,
            lambda: self.open(server_id),
            name=row.name,
            wait=self._wait,
        )
        task = _Task()
        task.thread = threading.Thread(
            target=self._install,
            args=(server_id, version, task, installation),
            name=f"server-software-{server_id[-6:]}",
            daemon=True,
        )
        with self._lock:
            if server_id in self._tasks:
                return self.get(server_id)
            self._tasks[server_id] = task
            self._endings.pop(server_id, None)
        details = {"version": version}
        self._audit(server_id, "software_installed", details, result=AuditResult.STARTED)
        task.thread.start()
        return self.get(server_id)

    def _install(
        self, server_id: str, version: str, task: _Task, installation: software.Installation
    ) -> None:
        details: dict[str, str | int | None] = {"version": version}
        result = AuditResult.FAILED
        try:
            installation.run(task.work())
            result = AuditResult.SUCCEEDED
            self.check(server_id)
        except CancelledError:
            result = AuditResult.CANCELLED
            self._endings[server_id] = (
                "The installation was cancelled.",
                "Install it again. What was loaded is kept.",
            )
        except (ComputeError, SecurityError) as error:
            self._endings[server_id] = (error.detail, error.next_step or "Try again.")
            details["code"] = error.code
        except Exception as error:
            log.exception("The software of a server could not be installed")
            details["code"] = type(error).__name__
            self._endings[server_id] = (
                "The installation ended with an error that the app does not know "
                f"({type(error).__name__}).",
                "Try again. If it happens again, send the diagnostics file to support.",
            )
        finally:
            with self._lock:
                del self._tasks[server_id]
        self._audit(server_id, "software_installed", details, result=result)

    def cancel_install(self, server_id: str) -> Server:
        task = self._tasks.get(server_id)
        if task:
            task.stop.set()
        return self.get(server_id)

    def join(self, server_id: str, seconds: float = 60.0) -> Server:
        """Wait for the end of an installation. For tests and scripts."""
        task = self._tasks.get(server_id)
        if task and task.thread:
            task.thread.join(seconds)
        return self.get(server_id)

    def close(self, seconds: float = 5.0) -> None:
        for task in list(self._tasks.values()):
            task.stop.set()
        for task in list(self._tasks.values()):
            if task.thread:
                task.thread.join(seconds)

    # --- the files of the app on the server ---

    def contents(self, server_id: str) -> list[Item]:
        """A listing, made now. It is also the proof that nothing of a run is left."""
        needed = {run_id for _, run_id in self._runs(server_id, *NEEDED)}
        used = self._used_versions(server_id)
        with self.open(server_id) as link:
            items = [
                Item(
                    path=f"{software.PLACE}/{pack.version}",
                    kind="software",
                    name=pack.version,
                    bytes=pack.bytes,
                    files=pack.files,
                    in_use=pack.version in used,
                )
                for pack in software.installed(link)
            ]
            for folder, kind in (("models", "model"), ("runs", "run")):
                for name, sizes in _by_folder(link.files(folder)):
                    in_use = name in needed if kind == "run" else bool(needed)
                    items.append(
                        Item(
                            path=f"{folder}/{name}",
                            kind=kind,
                            name=name,
                            bytes=sum(sizes),
                            files=len(sizes),
                            in_use=in_use,
                        )
                    )
        return items

    def _used_versions(self, server_id: str) -> set[str]:
        query = sa.select(RunRow.pack_version).where(
            RunRow.target_id == server_id, RunRow.state.in_([state.value for state in NEEDED])
        )
        with self._read_session() as session:
            return set(session.scalars(query))

    def remove_item(self, server_id: str, path: str) -> list[Item]:
        name = self.row(server_id).name
        found = next((item for item in self.contents(server_id) if item.path == path), None)
        if found is None:
            return self.contents(server_id)
        if found.in_use:
            raise ServerInUseError(f"A run on {name} still needs this.")
        with self.open(server_id) as link:
            if found.kind == "software":
                software.remove(link, found.name)
            else:
                link.remove(path)
        self._audit(server_id, "file_removed", {"kind": found.kind, "name": found.name})
        if found.kind == "run":
            self._is_gone(found.name)
        elif found.kind == "software":
            self.check(server_id)
        return self.contents(server_id)

    # --- what `SavedAccess` writes down ---

    def begun(self, run_id: str) -> None:
        with self._session() as session:
            session.get_one(RunRow, run_id).is_there = True

    def settled(self, server_id: str, run_id: str, left: Mapping[str, int] | None) -> None:
        """`left` is the listing of the folder of the run after it was removed."""
        if left is not None:
            self._audit(
                server_id,
                "run_files_removed",
                {"run_id": run_id, "files_left": len(left)},
                result=AuditResult.FAILED if left else AuditResult.SUCCEEDED,
            )
        if left:
            log.warning("%d files of a run could not be removed from a server", len(left))
        else:
            self._is_gone(run_id)

    def _is_gone(self, run_id: str) -> None:
        with self._session() as session:
            row = session.get(RunRow, run_id)
            if row:
                row.is_there = False


class SavedAccess:
    """One saved server for one run. It reads the settings each time, because the user can
    change them while the run goes on."""

    keeps_nothing = False

    def __init__(self, servers: Servers, server_id: str) -> None:
        self._servers = servers
        self._id = server_id

    @property
    def name(self) -> str:
        return self._servers.row(self._id).name

    @property
    def removes_runs(self) -> bool:
        return self._servers.row(self._id).removes_runs

    def open(self) -> Link:
        return self._servers.open(self._id)

    def install(self, link: Link) -> Iterator[str]:
        raise NotImplementedError("The user installs the software on a saved server.")

    def python(self, link: Link, kind: PackKind, version: str) -> str:
        return software.python(link, self.name, version)

    def free_gpu(self, link: Link) -> tuple[Gpu | None, Others | None]:
        return gpu_for_a_run(link, self._servers.row(self._id).gpu_id)

    def begun(self, run_id: str) -> None:
        self._servers.begun(run_id)

    def settled(self, run_id: str, left: Mapping[str, int] | None) -> None:
        self._servers.settled(self._id, run_id, left)


_ADDRESS = ("host", "port", "user", "jump_host", "jump_port", "jump_user", "folder")


def _fields(new: NewServer) -> dict[str, object]:
    has_jump = bool(new.jump_host and new.jump_host.strip())
    return {
        "name": new.name.strip(),
        "host": new.host.strip(),
        "port": new.port,
        "user": new.user.strip(),
        "key_path": new.key_path.strip() if new.key_path and new.key_path.strip() else None,
        "jump_host": new.jump_host.strip() if new.jump_host and has_jump else None,
        "jump_port": (new.jump_port or 22) if has_jump else None,
        "jump_user": ((new.jump_user or "").strip() or new.user.strip()) if has_jump else None,
        "folder": new.folder.strip().rstrip("/") or FOLDER,
        "removes_runs": new.removes_runs,
    }


def _secret(server_id: str) -> str:
    return f"compute/{server_id}/key_password"


def _checked(row: ServerRow) -> Checked | None:
    return _CHECKED.validate_json(row.machine) if row.machine else None


def _key_to_confirm(row: ServerRow) -> KeyToConfirm | None:
    if row.shown_key is None:
        return None
    key = ShownKey(line=row.shown_key)
    at = row.jump_host if row.shown_by_jump and row.jump_host else row.host
    return KeyToConfirm(
        at=at, kind=key.kind, fingerprint=key.fingerprint, is_jump_host=bool(row.shown_by_jump)
    )


def _target(server: Server) -> Target:
    reached = (ServerState.READY, ServerState.NO_SOFTWARE, ServerState.UNFIT)
    problem, next_step = server.problem, server.next_step
    if server.state is ServerState.NO_SOFTWARE:
        problem = f"The training software is not installed on {server.name}."
        next_step = "Open Compute, choose the server, and install it."
    elif server.state in (ServerState.CONFIRM_KEY, ServerState.NOT_CHECKED):
        problem = f"{server.name} was not checked yet."
        next_step = "Open Compute, choose the server, and check it."
    return Target(
        id=server.id,
        kind=TargetKind.SSH,
        name=server.name,
        gpus=server.checked.looked.machine.gpus if server.checked else (),
        is_reachable=None if server.state is ServerState.NOT_CHECKED else server.state in reached,
        checked_at=server.checked_at,
        problem=problem,
        next_step=next_step,
    )


def _by_folder(files: Mapping[str, int]) -> Iterator[tuple[str, Sequence[int]]]:
    found: dict[str, list[int]] = {}
    for path, size in files.items():
        found.setdefault(path.split("/")[0], []).append(size)
    yield from sorted(found.items())
