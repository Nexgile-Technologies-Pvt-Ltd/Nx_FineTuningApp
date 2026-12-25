"""Keeps one ticket for each open gate, and brings the answers back (INT-5).

The app stays the place of the decision. A ticket is only another door to it: an answer there goes
through the same rules as a click in the app. When the tool is down, people decide in the app, and
the ticket is brought up to date later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit

from sqlalchemy import select

from nx_engine.contracts.registry import (
    MAX_LIMIT,
    TOPIC_GATE_CHANGED,
    Gate,
    GateClosedError,
    GateKind,
    Gates,
    GateState,
    RegistryError,
)
from nx_engine.contracts.security import (
    Audit,
    AuditCategory,
    AuditResult,
    Details,
    Egress,
    EgressPurpose,
    Identity,
    Secrets,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.registry.models import TicketRow, TicketToolRow
from nx_engine.modules.registry.ports import Clock, OpenSession, People, Publish, one_line
from nx_engine.modules.registry.tickets import text
from nx_engine.modules.registry.tickets.accounts import Accounts, NobodyError
from nx_engine.modules.registry.tickets.jira import PROJECT_KEY, Jira
from nx_engine.modules.registry.tickets.servicenow import TABLE, ServiceNow
from nx_engine.modules.registry.tickets.tools import (
    TOOL_NAMES,
    Http,
    TicketAnswer,
    TicketGoneError,
    TicketRef,
    TicketTool,
    TicketToolError,
    ToolKind,
    ToolRefusedError,
    ToolSettings,
)

_log = logging.getLogger(__name__)

PURPOSE = EgressPurpose.TICKETS
MOST_NEW = 20
"""Tickets that one round makes in one project, so that a tool with a limit is not flooded."""
_FIRST_WAIT, _LONGEST_WAIT = timedelta(minutes=1), timedelta(minutes=30)
_SHORTEST_BREAK, _LONGEST_BREAK = timedelta(seconds=30), timedelta(minutes=15)
_NOTE = "Tickets for decisions"
_MISTAKE = "The app made a mistake while it looked at the tickets."
_REPORT = "Decide in the app, and report this mistake with the log of the engine."


class TicketStep(StrEnum):
    NEW = "new"
    """It has to be made."""
    OPEN = "open"
    DONE = "done"
    """Nobody has to answer it any more, and the ticket says why."""
    GONE = "gone"
    """Somebody deleted it, or took it away from the account."""


class TicketToolNotSetUpError(RegistryError):
    code = "registry.ticket_tool_not_set_up"
    status = 422
    next_step = "Check the settings for tickets."


@dataclass(frozen=True, slots=True, kw_only=True)
class Tool:
    project_id: str
    settings: ToolSettings
    gates: tuple[GateKind, ...]
    changed_by: str
    changed_at: datetime
    worked_at: datetime | None
    """When the tool last answered."""
    problem: str | None
    next_step: str | None
    failed_since: datetime | None
    next_try_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Ticket:
    id: str
    gate_id: str
    project_id: str
    digest: str
    tool: ToolKind
    step: TicketStep
    asked_at: datetime | None
    ref: TicketRef | None
    status: str | None
    added_at: datetime
    read_at: datetime | None
    note: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Draft:
    settings: ToolSettings
    gates: tuple[GateKind, ...]
    password: str | None = None
    """None keeps the one that is stored."""
    allow_address: bool = False
    """The person said yes to a connection to this address."""
    is_internal: bool = False
    """It leads to a computer inside the network of the company."""


class Tickets:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        gates: Gates,
        identity: Identity,
        people: People,
        audit: Audit,
        secrets: Secrets,
        egress: Egress,
        publish: Publish,
        clock: Clock,
        is_team: Callable[[], bool],
        as_the_app: Callable[[], AbstractContextManager[object]],
        is_on_hold: Callable[[], bool],
    ) -> None:
        self._session = session
        self._read = read_session
        self._gates = gates
        self._identity = identity
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._publish = publish
        self._clock = clock
        self._is_team = is_team
        self._as_the_app = as_the_app
        self._is_on_hold = is_on_hold
        self.accounts = Accounts(
            session=session, read_session=read_session, audit=audit, people=people, clock=clock
        )
        self.wake: Callable[[], None] = lambda: None
        """Do not wait for the next round. The start of the app puts the real one in."""

    # Settings

    def tool(self, project_id: str) -> Tool | None:
        with self._read() as session:
            row = session.get(TicketToolRow, project_id)
            return None if row is None else _tool(row)

    def set_up(self, project_id: str, draft: Draft) -> Tool:
        """Tries the connection first. Nothing is saved when it does not work."""
        if not self._is_team():
            raise TicketToolNotSetUpError(
                "In the desktop app one person decides, so there is nobody to ask by ticket.",
                next_step="Use the team server to work with several people.",
            )
        settings = draft.settings
        check_settings(settings)
        if not draft.gates:
            raise TicketToolNotSetUpError(
                "No kind of decision was chosen.", next_step="Choose at least one."
            )
        old = self.tool(project_id)
        is_same_place = old is not None and _place(old.settings) == _place(settings)
        password = draft.password
        if password is None:
            if old is None or not is_same_place or old.settings.account != settings.account:
                # Otherwise somebody could have the stored one sent to an address of their own.
                raise TicketToolNotSetUpError(
                    "The password or access token is missing.",
                    next_step="Enter it again, because the address or the account is new.",
                )
            password = self._secrets.get(_secret(project_id)).reveal()
        rule = None
        if draft.allow_address:
            host, port = _address(settings)
            before = {it.id for it in self._egress.rules()}
            rule = self._egress.allow(
                host, port, PURPOSE, internal=draft.is_internal, note=f"{_NOTE} of {project_id}"
            )
        try:
            with self._open(settings, password) as tool:
                tool.check()
        except TicketToolError as error:
            if rule is not None and rule.id not in before:
                self._egress.take_back(rule.id)
            raise TicketToolNotSetUpError(error.detail, next_step=error.next_step) from error
        if draft.password is not None:
            self._secrets.put(
                _secret(project_id), draft.password, label=f"Password of the app in {settings.name}"
            )
        if old is not None and not is_same_place:
            self._leave(old)
        self._save(project_id, draft)
        self.wake()
        saved = self.tool(project_id)
        assert saved is not None
        return saved

    def _save(self, project_id: str, draft: Draft) -> None:
        settings, now = draft.settings, self._clock()
        with self._session() as session:
            row = session.get(TicketToolRow, project_id, with_for_update=True)
            if row is None:
                row = TicketToolRow(project_id=project_id)
                session.add(row)
            values = asdict(settings)
            values["assignment_group"] = values.pop("group")
            for name, value in values.items():
                setattr(row, name, value)
            row.gates = [kind.value for kind in draft.gates]
            row.changed_by, row.changed_at = self._identity.current().name, now
            row.worked_at, row.tries = now, 0
            row.problem = row.next_step = row.failed_since = row.next_try_at = None
            details: Details = {
                "tool": settings.kind.value,
                "host": _address(settings)[0],
                "place": settings.place,
                "gates": one_line(", ".join(row.gates)),
            }
            self._audit.record(
                "registry.ticket_tool_set",
                "project",
                project_id,
                details,
                project_id=project_id,
                category=AuditCategory.POLICY_CHANGE,
                session=session,
            )

    def end(self, project_id: str) -> None:
        """No more tickets. Those that are there stay in the tool, and an answer there does not
        count any more."""
        old = self.tool(project_id)
        if old is None:
            return
        self._leave(old)
        self._secrets.delete(_secret(project_id))
        with self._session() as session:
            row = session.get(TicketToolRow, project_id, with_for_update=True)
            if row is not None:
                session.delete(row)
            self._audit.record(
                "registry.ticket_tool_ended",
                "project",
                project_id,
                {"tool": old.settings.kind.value},
                project_id=project_id,
                category=AuditCategory.POLICY_CHANGE,
                session=session,
            )

    def _leave(self, old: Tool) -> None:
        name = old.settings.name
        for ticket in self._unfinished(old.project_id):
            self._update(
                ticket, state=TicketStep.DONE, note=f"The app does not use this {name} any more."
            )
        self.accounts.forget(old.project_id)
        host, port = _address(old.settings)
        with self._read() as session:
            others = [
                _address(_tool(row).settings)
                for row in session.scalars(select(TicketToolRow))
                if row.project_id != old.project_id
            ]
        if (host, port) in others:
            return
        for rule in self._egress.rules():
            is_ours = rule.purpose is PURPOSE and rule.note.startswith(_NOTE) and not rule.managed
            if is_ours and (rule.host, rule.port) == (host, port):
                self._egress.take_back(rule.id)

    def match(self, project_id: str, account_id: str, person_id: str | None) -> None:
        self.accounts.match(project_id, account_id, person_id, self._identity.current().name)
        self._read_again(project_id)

    # Look

    def of_gate(self, gate_id: str) -> Ticket | None:
        """The newest one."""
        with self._read() as session:
            row = session.scalar(
                select(TicketRow)
                .where(TicketRow.gate_id == gate_id)
                .order_by(TicketRow.added_at.desc(), TicketRow.id.desc())
                .limit(1)
            )
            return None if row is None else _ticket(row)

    def look_now(self, gate_id: str) -> None:
        """Somebody waits in front of the page. A ticket that is gone gets a new one."""
        ticket = self.of_gate(gate_id)
        if ticket is None:
            return
        if ticket.step is TicketStep.GONE:
            self._update(ticket, state=TicketStep.DONE)
        self._read_again(ticket.project_id)

    def _read_again(self, project_id: str) -> None:
        with self._session() as session:
            tool = session.get(TicketToolRow, project_id, with_for_update=True)
            if tool is not None:
                tool.next_try_at = None
            for row in session.scalars(
                select(TicketRow).where(
                    TicketRow.project_id == project_id, TicketRow.state == TicketStep.OPEN
                )
            ):
                row.read_at = None
        self.wake()

    # The rounds

    def tick(self) -> None:
        if not self._is_team() or self._is_on_hold():
            return
        with self._as_the_app():
            with self._read() as session:
                tools = [_tool(row) for row in session.scalars(select(TicketToolRow))]
            for tool in tools:
                if tool.next_try_at is not None and tool.next_try_at > self._clock():
                    continue
                try:
                    self._round(tool)
                except Exception:  # the other projects go on, and the screen says so
                    _log.exception("The tickets of the project %s failed", tool.project_id)
                    self._failed(tool.project_id, _MISTAKE, _REPORT, None)

    def _round(self, tool: Tool) -> None:
        try:
            password = self._secrets.get(_secret(tool.project_id)).reveal()
            with self._open(tool.settings, password) as remote:
                refused = _Round(self, tool, remote).run()
            if refused is not None:
                raise refused
        except TicketToolError as error:
            self._failed(tool.project_id, error.detail, error.next_step, error.wait_seconds)
        except SecurityError as error:  # for example, the secret store is locked
            self._failed(tool.project_id, error.detail, error.next_step, None)
        else:
            self._worked(tool)

    def _failed(self, project_id: str, detail: str, next_step: str, wait: float | None) -> None:
        now = self._clock()
        with self._session() as session:
            row = session.get(TicketToolRow, project_id, with_for_update=True)
            if row is None:
                return
            pause = min(_FIRST_WAIT * 2 ** min(row.tries, 10), _LONGEST_WAIT)
            row.next_try_at = now + max(pause, timedelta(seconds=min(wait or 0.0, 86_400.0)))
            row.tries += 1
            row.problem, row.next_step = detail, next_step
            if row.failed_since is None:
                row.failed_since = now
                self._audit.record(
                    "registry.ticket_tool_failed",
                    "project",
                    project_id,
                    {"tool": row.kind, "reason": one_line(detail)},
                    project_id=project_id,
                    category=AuditCategory.SYSTEM,
                    result=AuditResult.FAILED,
                    session=session,
                )

    def _worked(self, tool: Tool) -> None:
        with self._session() as session:
            row = session.get(TicketToolRow, tool.project_id, with_for_update=True)
            if row is not None and row.changed_at == tool.changed_at:
                row.worked_at, row.tries = self._clock(), 0
                row.problem = row.next_step = row.failed_since = row.next_try_at = None

    def _open(self, settings: ToolSettings, password: str) -> _Connection:
        return _Connection(self._egress, self._secrets, settings, password)

    # Tickets

    def _unfinished(self, project_id: str) -> tuple[Ticket, ...]:
        with self._read() as session:
            rows = session.scalars(
                select(TicketRow)
                .where(
                    TicketRow.project_id == project_id,
                    TicketRow.state.in_((TicketStep.NEW, TicketStep.OPEN)),
                )
                .order_by(TicketRow.added_at, TicketRow.id)
            )
            return tuple(_ticket(row) for row in rows)

    def _add(self, gate: Gate, tool: ToolKind) -> None:
        """One for each state of the evidence, unless there is one that is not finished."""
        with self._session() as session:
            there = session.scalar(
                select(TicketRow.id).where(
                    TicketRow.gate_id == gate.id,
                    TicketRow.digest == gate.request.digest,
                    TicketRow.state != TicketStep.DONE,
                )
            )
            if there is None:
                session.add(
                    TicketRow(
                        id=new_id(),
                        gate_id=gate.id,
                        project_id=gate.request.project_id,
                        digest=gate.request.digest,
                        tool=tool,
                        state=TicketStep.NEW,
                        added_at=self._clock(),
                    )
                )

    def _update(
        self,
        ticket: Ticket,
        *,
        audit: str | None = None,
        details: Details | None = None,
        **to: object,
    ) -> None:
        with self._session() as session:
            row = session.get(TicketRow, ticket.id, with_for_update=True)
            if row is None:
                return
            is_new = any(getattr(row, name) != value for name, value in to.items())
            for name, value in to.items():
                setattr(row, name, value)
            if audit is not None:
                self._audit.record(
                    audit,
                    "ticket",
                    ticket.id,
                    {"gate_id": ticket.gate_id, "key": row.key, **(details or {})},
                    project_id=ticket.project_id,
                    category=AuditCategory.APPROVAL,
                    session=session,
                )
        if is_new and set(to) != {"read_at"}:
            self._publish(TOPIC_GATE_CHANGED, self._gates.get_gate(ticket.gate_id).as_dict())


class _Connection:
    """Opens the tool, and closes it again."""

    def __init__(
        self, egress: Egress, secrets: Secrets, settings: ToolSettings, password: str
    ) -> None:
        # ServiceNow and Jira Cloud take an account and its password, Data Center a token.
        if settings.account:
            self._client = egress.client(PURPOSE, auth=(settings.account, password))
        else:
            self._client = egress.client(PURPOSE, headers={"Authorization": f"Bearer {password}"})
        self._http = Http(self._client, settings, secrets.mask)
        self._settings = settings

    def __enter__(self) -> TicketTool:
        self._client.__enter__()
        is_jira = self._settings.kind is ToolKind.JIRA
        return (Jira if is_jira else ServiceNow)(self._http, self._settings)

    def __exit__(self, *_error: object) -> None:
        self._client.close()


class _Round:
    """One look at everything that is open in one project."""

    def __init__(self, tickets: Tickets, tool: Tool, remote: TicketTool) -> None:
        self._all = tickets
        self._tool = tool
        self._remote = remote
        self._settings = tool.settings
        self._name = tool.settings.name

    def run(self) -> ToolRefusedError | None:
        """Raises when the tool is down. A refusal concerns one ticket, so the others go on, and
        the first refusal is returned."""
        for gate in tuple(self._open_gates()):
            now = self._all._gates.get_gate(gate.id)  # with the evidence of this moment
            if now.state is GateState.OPEN:
                self._all._add(now, self._tool.settings.kind)
        refused: ToolRefusedError | None = None
        made = 0
        waiting = self._all._unfinished(self._tool.project_id)
        # New ones first, so that the last comment on an old ticket can name the new one.
        for ticket in sorted(waiting, key=lambda it: it.step is not TicketStep.NEW):
            if ticket.step is TicketStep.NEW:
                if refused is not None or made == MOST_NEW:
                    continue
                made += 1
            try:
                self._go_on(ticket)
            except TicketGoneError as error:
                note = f"{error.detail} {error.next_step}"
                self._all._update(ticket, state=TicketStep.GONE, note=note)
            except ToolRefusedError as error:
                refused = refused or error
        return refused

    def _open_gates(self) -> Iterator[Gate]:
        cursor = None
        while True:
            page = self._all._gates.list_gates(
                project_id=self._tool.project_id,
                kinds=self._tool.gates,
                states=(GateState.OPEN,),
                cursor=cursor,
                limit=MAX_LIMIT,
            )
            yield from page.items
            cursor = page.next_cursor
            if cursor is None:
                return

    def _go_on(self, ticket: Ticket) -> None:
        gate = self._all._gates.get_gate(ticket.gate_id)
        if ticket.step is TicketStep.NEW:
            if not _is_about(ticket, gate) and ticket.asked_at is None:
                self._all._update(ticket, state=TicketStep.DONE)
                return
            ref = self._make(ticket, gate)
        else:
            assert ticket.ref is not None, "an open ticket has a key"
            ref = ticket.ref
        if _is_about(ticket, gate) and self._is_due(ticket):
            gate = self._take(ticket, ref, gate)
        if not _is_about(ticket, gate):
            self._finish(ticket, ref, gate)

    def _is_due(self, ticket: Ticket) -> bool:
        """An old ticket is read less often, so that many of them do not use up what the tool
        allows. "Look now" on the page does not wait."""
        if ticket.step is TicketStep.NEW:
            return False
        now = self._all._clock()
        pause = min(max((now - ticket.added_at) / 60, _SHORTEST_BREAK), _LONGEST_BREAK)
        return ticket.read_at is None or now - ticket.read_at >= pause

    def _make(self, ticket: Ticket, gate: Gate) -> TicketRef:
        ref = None
        if ticket.asked_at is not None:
            # The app asked before and got no answer, but the ticket may be there.
            ref = self._remote.find(text.code_of(ticket.id))
        if ref is None:
            self._all._update(ticket, asked_at=self._all._clock())
            ref = self._remote.create(text.new_ticket(gate, ticket.id, self._tool.settings))
        self._all._update(
            ticket,
            audit="registry.ticket_made",
            details={"tool": ticket.tool.value, "evidence_digest": ticket.digest},
            state=TicketStep.OPEN,
            ticket_id=ref.id,
            key=ref.key,
            url=ref.url,
        )
        return ref

    def _take(self, ticket: Ticket, ref: TicketRef, gate: Gate) -> Gate:
        state = self._remote.read(ref)
        notes = []
        for answer in sorted(state.answers, key=lambda it: it.at):
            why_not = self._apply(ticket, ref, gate, answer)
            gate = self._all._gates.get_gate(gate.id)
            if why_not is not None:
                notes.append(f"The answer of {answer.person.name} does not count. {why_not}")
            if not _is_about(ticket, gate):
                break
        is_new = " ".join(notes) not in (ticket.note or "")
        if notes and is_new:
            self._all._update(
                ticket,
                audit="registry.ticket_answer_refused",
                details={"reason": one_line(" ".join(notes))},
            )
        good = sum(not it.is_outdated for it in gate.approvals)
        if good and _is_about(ticket, gate):
            notes.append(
                f"{good} of {gate.approvals_needed} people have approved it. Another person has "
                "to approve it too, in the app."
            )
        note = " ".join(notes) or None
        if note is not None and note != ticket.note and _is_about(ticket, gate):
            self._say(ref, note)
        self._all._update(ticket, status=state.status[:200], note=note, read_at=self._all._clock())
        return gate

    def _apply(
        self, ticket: Ticket, ref: TicketRef, gate: Gate, answer: TicketAnswer
    ) -> str | None:
        """Why this answer does not count. None when it does."""
        if not answer.person.is_person:
            return "It came from a rule or a program, and a person has to decide."
        if answer.problem is not None:
            return answer.problem
        try:
            person = self._all.accounts.person(
                gate.request.project_id, answer.person, self._settings
            )
        except NobodyError as error:
            return str(error)
        who = person.actor
        if answer.is_approved and any(
            it.by.id == who.id and not it.is_outdated for it in gate.approvals
        ):
            return None  # it was counted in an earlier round
        did = "Approved" if answer.is_approved else "Refused"
        try:
            self._all._gates.decide(
                gate.id,
                seen=ticket.digest,
                approve=answer.is_approved,
                reason=f"{did} in {self._name}, {ref.key}.",
                actor=who,
            )
        except GateClosedError:
            return None  # somebody decided in the app a moment ago
        except (RegistryError, SecurityError) as error:
            return f"{error.detail} {error.next_step}"
        self._all._update(
            ticket,
            audit="registry.ticket_answered",
            details={
                "approved": answer.is_approved,
                "person_id": who.id,
                "account": answer.person.id,
            },
        )
        return None

    def _finish(self, ticket: Ticket, ref: TicketRef, gate: Gate) -> None:
        newest = self._all.of_gate(gate.id)
        new_key = (
            newest.ref.key if newest and newest.id != ticket.id and newest.ref is not None else None
        )
        self._say(ref, text.last_comment(gate, new_key))
        self._all._update(ticket, state=TicketStep.DONE)

    def _say(self, ref: TicketRef, comment: str) -> None:
        """Some tools take no comment on a closed ticket. The decision does not depend on it."""
        try:
            self._remote.comment(ref, comment)
        except (ToolRefusedError, TicketGoneError) as error:
            _log.info("%s took no comment on %s: %s", self._name, ref.key, error.detail)


def _is_about(ticket: Ticket, gate: Gate) -> bool:
    return gate.state is GateState.OPEN and gate.request.digest == ticket.digest


def check_settings(settings: ToolSettings) -> None:
    def refuse(detail: str, next_step: str) -> TicketToolNotSetUpError:
        return TicketToolNotSetUpError(detail, next_step=next_step)

    parts = urlsplit(settings.url)
    if (
        parts.scheme not in ("https", "http")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or settings.url.endswith("/")
    ):
        raise refuse(
            "This is not the address of a ticket tool.",
            "Copy the first part from the browser, for example https://bank.atlassian.net",
        )
    if settings.kind is ToolKind.JIRA:
        if not PROJECT_KEY.fullmatch(settings.place):
            raise refuse(
                "This is not the key of a Jira project.",
                "It stands in front of the number of each ticket: PAY in PAY-12.",
            )
        needed: Sequence[tuple[str, str]] = (
            (settings.ticket_type, "the issue type"),
            (settings.approved_status, "the status for “approved”"),
            (settings.refused_status, "the status for “refused”"),
        )
        for value, name in needed:
            if not value.strip():
                raise refuse(f"Jira needs {name}.", "Enter its name as Jira shows it.")
        if settings.approved_status.casefold() == settings.refused_status.casefold():
            raise refuse(
                "Yes and no have the same status.", "Choose two different statuses of Jira."
            )
        return
    if not TABLE.fullmatch(settings.place):
        raise refuse(
            "This is not the name of a ServiceNow table.",
            "Use change_request, or another table with approvals.",
        )
    if not settings.account.strip():
        raise refuse("The user name in ServiceNow is missing.", "Enter the name of the account.")


def _address(settings: ToolSettings) -> tuple[str, int]:
    parts = urlsplit(settings.url)
    return (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


def _place(settings: ToolSettings) -> tuple[object, ...]:
    """What stays the same as long as the tickets are the same tickets."""
    return (settings.kind, settings.url, settings.place)


def _secret(project_id: str) -> str:
    return f"registry/{project_id}/ticket_password"


def _tool(row: TicketToolRow) -> Tool:
    return Tool(
        project_id=row.project_id,
        settings=ToolSettings(
            kind=ToolKind(row.kind),
            url=row.url,
            account=row.account,
            place=row.place,
            ticket_type=row.ticket_type,
            approved_status=row.approved_status,
            refused_status=row.refused_status,
            group=row.assignment_group,
        ),
        gates=tuple(GateKind(it) for it in row.gates),
        changed_by=row.changed_by,
        changed_at=row.changed_at,
        worked_at=row.worked_at,
        problem=row.problem,
        next_step=row.next_step,
        failed_since=row.failed_since,
        next_try_at=row.next_try_at,
    )


def _ticket(row: TicketRow) -> Ticket:
    ref = None
    if row.ticket_id is not None:
        ref = TicketRef(id=row.ticket_id, key=row.key or "", url=row.url or "")
    return Ticket(
        id=row.id,
        gate_id=row.gate_id,
        project_id=row.project_id,
        digest=row.digest,
        tool=ToolKind(row.tool),
        step=TicketStep(row.state),
        asked_at=row.asked_at,
        ref=ref,
        status=row.status,
        added_at=row.added_at,
        read_at=row.read_at,
        note=row.note,
    )


__all__ = ["TOOL_NAMES", "Draft", "Ticket", "TicketStep", "Tickets", "Tool"]
