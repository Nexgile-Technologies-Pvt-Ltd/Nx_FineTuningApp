"""Which user of the app an account in the ticket tool belongs to (INT-5).

An answer in a ticket counts only for somebody whom the app knows. The mail of the account finds
the person the first time. From then on the account belongs to this person, so nobody can take
the place of somebody else later by changing a mail. An admin says who it is when the tool does
not show the mail, which is the normal case in Jira Cloud, and in Jira Data Center, where people
can change their own mail without a proof.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select

from nx_engine.contracts.registry import GateRefusedError
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.modules.registry.models import TicketAccountRow
from nx_engine.modules.registry.ports import Clock, OpenSession, People, Person, one_line
from nx_engine.modules.registry.tickets.tools import TicketPerson, ToolSettings


@dataclass(frozen=True, slots=True, kw_only=True)
class Account:
    id: str
    name: str
    person_id: str | None
    person_name: str | None
    matched_by: str | None
    """The admin who said so. None when both have the same mail, or while nobody is known. With no
    person beside it, the admin said that it is nobody of this project."""


class NobodyError(Exception):
    """The app does not know who this is. Says why."""


class Accounts:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        people: People,
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._audit = audit
        self._people = people
        self._clock = clock

    def of(self, project_id: str) -> tuple[Account, ...]:
        with self._read() as session:
            rows = session.scalars(
                select(TicketAccountRow)
                .where(TicketAccountRow.project_id == project_id)
                .order_by(TicketAccountRow.name, TicketAccountRow.account_id)
            )
            return tuple(
                Account(
                    id=row.account_id,
                    name=row.name,
                    person_id=row.person_id,
                    person_name=row.person_name,
                    matched_by=row.matched_by,
                )
                for row in rows
            )

    def person(self, project_id: str, who: TicketPerson, tool: ToolSettings) -> Person:
        """Raises NobodyError when the answer of this account cannot count."""
        everybody = self._people.of(project_id)
        known = next((it for it in self.of(project_id) if it.id == who.id), None)
        if known is not None and known.person_id is not None:
            person = next((it for it in everybody if it.actor.id == known.person_id), None)
            if person is None:
                raise NobodyError(f"{known.person_name} has no role in this project any more.")
            return person
        if known is not None and known.matched_by is not None:
            raise NobodyError(
                f"{known.matched_by} said that the account “{who.name}” belongs to nobody here."
            )
        try:
            person = self._by_mail(project_id, who, tool, everybody)
        except NobodyError:
            if known is None:
                self._keep(project_id, who.id, who.name, None, None)
            raise
        self._keep(project_id, who.id, who.name, person, None)
        return person

    def _by_mail(
        self, project_id: str, who: TicketPerson, tool: ToolSettings, everybody: Sequence[Person]
    ) -> Person:
        if tool.is_data_center:
            raise NobodyError(
                f"People can change their own email in Jira Data Center, so an admin has to say "
                f"once in the settings for tickets who {who.name} is."
            )
        if who.mail is None:
            raise NobodyError(
                f"{tool.name} does not show the email of {who.name}, so the app does not know who it "
                "is. An admin can say so in the settings for tickets."
            )
        mail = who.mail.strip().casefold()
        found = [it for it in everybody if it.mail and it.mail.strip().casefold() == mail]
        if not found:
            raise NobodyError(
                f"Nobody with the email of {who.name} has a role in this project. An admin can "
                "say in the settings for tickets who it is."
            )
        if len(found) > 1:
            raise NobodyError(f"Several people of this project have the email of {who.name}.")
        taken = self._taken(project_id, who.id, found[0].actor.id)
        if taken is not None:
            raise NobodyError(
                f"Another account in {tool.name} (“{taken.name}”) belongs to {found[0].actor.name} "
                "already."
            )
        return found[0]

    def match(self, project_id: str, account_id: str, person_id: str | None, by: str) -> None:
        """An admin says who it is, or takes it back."""
        account = next((it for it in self.of(project_id) if it.id == account_id), None)
        if account is None:
            raise GateRefusedError(
                "This account has not answered a ticket yet.", next_step="Load the page again."
            )
        person = None
        if person_id is not None:
            person = self._people.find(person_id, project_id)
            if person is None:
                raise GateRefusedError(
                    "This person has no role in this project.",
                    next_step="Choose somebody else, or give them a role first.",
                )
            taken = self._taken(project_id, account_id, person_id)
            if taken is not None:
                raise GateRefusedError(
                    f"The account “{taken.name}” belongs to {person.actor.name} already.",
                    next_step="Take that one away first, if it is wrong.",
                )
        self._keep(project_id, account_id, account.name, person, by)

    def forget(self, project_id: str) -> None:
        """The accounts of one tool mean nothing in another one."""
        with self._session() as session:
            for row in session.scalars(
                select(TicketAccountRow).where(TicketAccountRow.project_id == project_id)
            ):
                session.delete(row)

    def _taken(self, project_id: str, account_id: str, person_id: str) -> Account | None:
        return next(
            (it for it in self.of(project_id) if it.person_id == person_id and it.id != account_id),
            None,
        )

    def _keep(
        self, project_id: str, account_id: str, name: str, person: Person | None, by: str | None
    ) -> None:
        with self._session() as session:
            row = session.get(TicketAccountRow, (project_id, account_id), with_for_update=True)
            if row is None:
                row = TicketAccountRow(
                    project_id=project_id, account_id=account_id, seen_at=self._clock()
                )
                session.add(row)
            row.name = name
            row.person_id = None if person is None else person.actor.id
            row.person_name = None if person is None else person.actor.name
            row.matched_by = by
            self._audit.record(
                "registry.ticket_account_matched"
                if person is not None
                else "registry.ticket_account_unknown",
                "ticket_account",
                account_id,
                {
                    "account": one_line(name),
                    "person_id": row.person_id,
                    "person": None if person is None else one_line(person.actor.name),
                    "by_mail": person is not None and by is None,
                },
                project_id=project_id,
                category=AuditCategory.SECURITY,
                session=session,
            )
