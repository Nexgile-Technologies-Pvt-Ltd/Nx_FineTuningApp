"""Which tool gets a copy of the runs of a project, and what is in the copy."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from ipaddress import IPv6Address, ip_address
from typing import Annotated
from urllib.parse import urlsplit

import sqlalchemy as sa
from pydantic import Field, StringConstraints
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import LineAction, LineBlocker, LineHolding, Projects
from nx_engine.contracts.security import (
    Audit,
    AuditCategory,
    Egress,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    Secrets,
    Security,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now
from nx_engine.modules.api.models import RunCopyRow, TargetRow

from .tool import NAMES, Kind, ToolError, Trouble

NOTE = "Copies of runs of"
SCREEN = "/api/runs"
NEXT_TRIES = [30, 60, 120, 300, 600, 1800]
"""(proposed) Seconds until the app tries again. The last one goes on for ever."""

Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class OutsideNotConfirmedError(ConflictError):
    code = "api.outside_not_confirmed"
    title = "This address is outside your network"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} is outside your network, so the runs would leave your company.",
            next_step="Confirm that you want this, or enter the address of a tool of your own.",
        )


class AddressNotAllowedError(ConflictError):
    code = "api.address_not_allowed"
    title = "The app may not connect there yet"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The app may not connect to {host} for this yet.",
            next_step="Allow the address, if you trust it.",
        )


class TargetInvalidError(InvalidError):
    code = "api.run_target_invalid"


class TargetNotFoundError(NotFoundError):
    code = "api.run_target_not_found"

    def __init__(self) -> None:
        super().__init__(
            "The runs of this project go to no other tool.",
            next_step="Choose MLflow or Weights & Biases first.",
        )


class RunCopyParts(ContractModel):
    """What is in the copy of a run. The name of the run and its state always are."""

    settings: bool = True
    metrics: bool = True
    results: bool = True
    links: bool = True


class TargetWanted(ContractModel):
    """Which tool gets a copy of the runs of a project."""

    tool: Kind
    address: Line
    place: Line = Field(
        description="MLflow: the name of the experiment. Weights & Biases: `team/project`, or only the project"
    )
    user_name: Line | None = Field(
        default=None, description="For an MLflow server that asks for a name and a password"
    )
    key: str | None = Field(
        default=None, max_length=5000, description="Empty keeps the key that the app has"
    )
    session_only: bool = Field(
        default=False, description="Forget the key when the app closes, because it cannot be stored"
    )
    sends: RunCopyParts = RunCopyParts()
    earlier_runs: bool = Field(default=False, description="Also send the runs that ended before")
    allow_address: bool = Field(
        default=False, description="The user lets the app connect to this address for this"
    )
    outside_confirmed: bool = Field(
        default=False, description="The user knows that the runs leave the company"
    )


class TargetProblem(ContractModel):
    """Why nothing arrives now. Training goes on all the same."""

    trouble: Trouble
    detail: str
    next_step: str
    since: UtcDatetime
    tries: int
    next_try_at: UtcDatetime | None = None


class RunTarget(ContractModel):
    project_id: str
    tool: Kind
    address: str
    place: str
    user_name: str | None
    has_key: bool
    sends: RunCopyParts
    is_on: bool
    earlier_runs: bool
    address_allowed: bool
    outside_confirmed_at: UtcDatetime | None = None
    problem: TargetProblem | None = None
    run_count: int
    """How many runs have a copy there."""


class Targets:
    """Keeps the choice. `wake` lets the sender look at once."""

    def __init__(self, wake: Callable[[], None]) -> None:
        self._wake = wake

    # --- reading ---------------------------------------------------------------------

    def get(self, project_id: str) -> RunTarget | None:
        registry.get(Projects).get(project_id)
        with db.read_session() as session:
            row = find(session, project_id)
            return self._view(session, row) if row else None

    def _view(self, session: Session, row: TargetRow) -> RunTarget:
        count = session.scalar(
            sa.select(sa.func.count())
            .select_from(RunCopyRow)
            .where(RunCopyRow.target_id == row.id, RunCopyRow.is_gone.is_(False))
        )
        return RunTarget(
            project_id=row.project_id,
            tool=Kind(row.kind),
            address=row.address,
            place=row.place,
            user_name=row.user_name,
            has_key=row.has_key,
            sends=sends_of(row),
            is_on=row.is_on,
            earlier_runs=row.runs_from is None,
            address_allowed=_may_connect(_egress(), row.address),
            outside_confirmed_at=row.outside_confirmed_at,
            problem=_problem(row),
            run_count=count or 0,
        )

    # --- changing ----------------------------------------------------------------------

    def save(self, project_id: str, wanted: TargetWanted) -> RunTarget:
        project = registry.get(Projects).get(project_id)
        address, place = clean_address(wanted.address), clean_place(wanted.tool, wanted.place)
        with db.read_session() as session:
            old = find(session, project_id)
        same_place = old is not None and (old.kind, old.address, old.place) == (
            wanted.tool,
            address,
            place,
        )
        if old and old.has_key and wanted.key is None and _host(old.address) != _host(address):
            raise TargetInvalidError(
                "The new address is another computer, so the app does not send it the old key.",
                next_step="Enter the key for the new address.",
            )
        has_key = bool(wanted.key) or (wanted.key is None and old is not None and old.has_key)
        if wanted.tool is Kind.WANDB and not has_key:
            raise TargetInvalidError(
                "Weights & Biases needs a key.",
                next_step="Copy your key from the settings of your account there, and enter it here.",
            )
        confirmed_at = old.outside_confirmed_at if old and _same_host(old, address) else None
        self._allow(
            address, wanted, confirmed=confirmed_at is not None, note=f"{NOTE} “{project.name}”"
        )
        if wanted.outside_confirmed and confirmed_at is None and leads_outside(_egress(), address):
            confirmed_at = utc_now()
        target_id = old.id if old and same_place else new_id()
        if wanted.key:
            _secrets().put(
                secret_name(project_id),
                wanted.key,
                label=f"Key for {NAMES[wanted.tool]}, for the runs of “{project.name}”",
                screen_path=f"{SCREEN}?project={project_id}",
                session_only=wanted.session_only,
            )
        elif wanted.key == "":
            _secrets().delete(secret_name(project_id))
        now = utc_now()
        with db.session() as session:
            row = find(session, project_id)
            if row is not None and row.id != target_id:
                session.execute(sa.delete(RunCopyRow).where(RunCopyRow.project_id == project_id))
                session.delete(row)
                session.flush()
                row = None
            if row is None:
                row = TargetRow(
                    id=target_id,
                    project_id=project_id,
                    created_at=now,
                    is_on=True,
                    tries=0,
                    runs_from=now,
                )
                session.add(row)
            row.kind, row.address, row.place = wanted.tool.value, address, place
            row.user_name, row.has_key = wanted.user_name or None, has_key
            for name, value in wanted.sends.model_dump().items():
                setattr(row, name, value)
            if wanted.earlier_runs:
                row.runs_from = None
            elif row.runs_from is None:
                row.runs_from = now
            row.is_on = True
            row.outside_confirmed_at = confirmed_at
            forget_problem(row)
            self._note("api.run_target_saved", row, session)
        if old and not _same_host(old, address):
            self._take_back(old.address)
        self._wake()
        return self.need(project_id)

    def turn(self, project_id: str, *, on: bool) -> RunTarget:
        """Stop sending for a while, or go on. What is there stays there."""
        with db.session() as session:
            row = need_row(session, project_id)
            if row.is_on != on:
                row.is_on = on
                forget_problem(row)
                self._note("api.run_target_turned", row, session)
        self._wake()
        return self.need(project_id)

    def remove(self, project_id: str) -> None:
        """Forget the tool, its key and its address. The copies there stay."""
        with db.session() as session:
            row = need_row(session, project_id)
            address = row.address
            self._note("api.run_target_removed", row, session)
            session.execute(sa.delete(RunCopyRow).where(RunCopyRow.project_id == project_id))
            session.delete(row)
        _secrets().delete(secret_name(project_id))
        self._take_back(address)

    def need(self, project_id: str) -> RunTarget:
        found = self.get(project_id)
        if found is None:
            raise TargetNotFoundError
        return found

    def _allow(self, address: str, wanted: TargetWanted, *, confirmed: bool, note: str) -> None:
        """Let the app connect to this address, when the user said so, and find out where it is."""
        egress = _egress()
        host, port = _host(address)
        was_allowed = _may_connect(egress, address)
        rule = None
        if wanted.allow_address:
            rule = egress.allow(host, port, EgressPurpose.EXPORT, internal=True, note=note)
        elif not was_allowed:
            raise AddressNotAllowedError(host)
        try:
            outside = leads_outside(egress, address)
            if outside and not (confirmed or wanted.outside_confirmed):
                raise OutsideNotConfirmedError(host)
        except (EgressRefusedError, OutsideNotConfirmedError):
            if not was_allowed:
                self._take_back(address)
            raise
        if outside and rule:
            # An address outside has no reason to lead inside one day.
            egress.take_back(rule.id)
            egress.allow(host, port, EgressPurpose.EXPORT, internal=False, note=note)

    def _take_back(self, address: str) -> None:
        """Close the address again, unless another project uses it."""
        with db.read_session() as session:
            others = session.scalars(sa.select(TargetRow.address)).all()
        if _host(address) in map(_host, others):
            return
        egress = _egress()
        host, port = _host(address)
        for rule in egress.rules():
            mine = rule.purpose is EgressPurpose.EXPORT and rule.note.startswith(NOTE)
            if mine and not rule.managed and (rule.host, rule.port) == (host, port):
                egress.take_back(rule.id)

    def _note(self, action: str, row: TargetRow, session: Session) -> None:
        _audit().record(
            action,
            "run_target",
            row.id,
            {
                "tool": row.kind,
                "host": _host(row.address)[0],
                "is_on": row.is_on,
                "settings": row.settings,
                "metrics": row.metrics,
                "results": row.results,
                "links": row.links,
                "earlier_runs": row.runs_from is None,
                "outside_confirmed": row.outside_confirmed_at is not None,
            },
            project_id=row.project_id,
            category=AuditCategory.POLICY_CHANGE,
            session=session,
        )

    # --- what `projects` asks before it deletes something ----------------------------------

    module = "api"

    def project_blockers(self, _project_id: str, _action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        with db.read_session() as session:
            row = find(session, project_id)
        kind = f"connections to {NAMES[Kind(row.kind)]} (the runs there stay)" if row else ""
        return [LineHolding(kind=kind, count=1)] if row else []

    def delete_project(self, project_id: str) -> None:
        with db.read_session() as session:
            there = find(session, project_id) is not None
        if there:
            self.remove(project_id)


# --- small helpers ----------------------------------------------------------------------


def secret_name(project_id: str) -> str:
    return f"api/{project_id}/run_target_key"


def sends_of(row: TargetRow) -> RunCopyParts:
    return RunCopyParts(
        settings=row.settings, metrics=row.metrics, results=row.results, links=row.links
    )


def clean_address(text: str) -> str:
    """The address without what belongs to a page in the browser, such as `/#/experiments/1`."""
    parts = urlsplit(text if "://" in text else f"https://{text}")
    try:
        good = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        good = False
    if not good:
        raise TargetInvalidError(
            "This is not an address of a server.",
            next_step="Enter it as in a browser, for example http://localhost:5000.",
        )
    if parts.username or parts.password:
        raise TargetInvalidError(
            "The address holds a name or a password.",
            next_step="Enter them in their own fields. The app keeps the password in the secret store.",
        )
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def clean_place(kind: Kind, text: str) -> str:
    if not text:
        what = "experiment" if kind is Kind.MLFLOW else "project"
        raise TargetInvalidError(
            f"The name of the {what} is empty.", next_step="Write where the runs should go."
        )
    if kind is Kind.MLFLOW:
        return text
    project = text.rpartition("/")[2]
    if text.count("/") > 1 or not project or text.startswith("/"):
        raise TargetInvalidError(
            "This is not a project of Weights & Biases.",
            next_step="Write it as team/project, or only the project for your own account.",
        )
    if len(project) > 128 or re.search(r"[\\#?%:]", text):
        raise TargetInvalidError(
            "Weights & Biases does not take this name for a project.",
            next_step="Use up to 128 characters, without \\ # ? % and :",
        )
    return text


def leads_outside(egress: Egress, address: str) -> bool:
    """Whether the runs would leave the network. When nobody can say, they would.

    A rule that lets the app connect to addresses inside must stand already."""
    try:
        permit = egress.check(address, EgressPurpose.EXPORT)
    except EgressRefusedError as error:
        # No encryption is only refused for an address outside.
        if error.refusal in (EgressRefusal.NAME_NOT_FOUND, EgressRefusal.OFFLINE_MODE):
            return False  # nothing leaves now, and the sender asks again before it sends
        raise
    return not permit.addresses or any(map(_is_public, permit.addresses))


def _is_public(address: str) -> bool:
    ip = ip_address(address)
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global


def problem_seconds(tries: int) -> timedelta:
    return timedelta(seconds=NEXT_TRIES[min(tries, len(NEXT_TRIES)) - 1])


def note_problem(row: TargetRow, error: ToolError, now: datetime) -> bool:
    """Returns True when this is a new problem, so that people hear of it once."""
    is_new = row.trouble != error.trouble.value
    if is_new:
        row.trouble_since = now
    row.trouble = error.trouble.value
    row.trouble_detail, row.trouble_next_step = error.detail, error.next_step
    row.tries += 1
    wait = problem_seconds(row.tries)
    if error.wait_seconds is not None:
        wait = min(max(wait, timedelta(seconds=error.wait_seconds)), timedelta(hours=1))
    row.next_try_at = now + wait
    return is_new


def forget_problem(row: TargetRow) -> None:
    row.tries, row.next_try_at = 0, None
    row.trouble = row.trouble_detail = row.trouble_next_step = None
    row.trouble_since = None


def _problem(row: TargetRow) -> TargetProblem | None:
    if row.trouble is None or row.trouble_since is None:
        return None
    return TargetProblem(
        trouble=Trouble(row.trouble),
        detail=row.trouble_detail or "",
        next_step=row.trouble_next_step or "",
        since=row.trouble_since,
        tries=row.tries,
        next_try_at=row.next_try_at,
    )


def find(session: Session, project_id: str) -> TargetRow | None:
    return session.scalars(
        sa.select(TargetRow).where(TargetRow.project_id == project_id)
    ).one_or_none()


def need_row(session: Session, project_id: str) -> TargetRow:
    row = find(session, project_id)
    if row is None:
        raise TargetNotFoundError
    return row


def _host(address: str) -> tuple[str, int]:
    parts = urlsplit(address)
    return parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)


def _same_host(row: TargetRow, address: str) -> bool:
    return _host(row.address) == _host(address)


def _may_connect(egress: Egress, address: str) -> bool:
    """Whether the app may connect to this address for this."""
    host, port = _host(address)
    return any(
        rule.purpose is EgressPurpose.EXPORT
        and rule.port == port
        and (rule.host == host or (rule.host[:2] == "*." and host.endswith(rule.host[1:])))
        for rule in egress.rules()
    )


def _egress() -> Egress:
    return registry.get(Security).egress


def _secrets() -> Secrets:
    return registry.get(Security).secrets


def _audit() -> Audit:
    return registry.get(Security).audit
