"""ServiceNow, through its Table API.

The app makes a change request, or a record of another table with approvals. Who has to approve
it is decided by the rules of the customer in ServiceNow, which make a record in
``sysapproval_approver`` for each approver. The links to the documentation are in
docs/decisions/E17.7.md.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from nx_engine.modules.registry.tickets.tools import (
    Http,
    NewTicket,
    TicketAnswer,
    TicketGoneError,
    TicketPerson,
    TicketRef,
    TicketState,
    ToolDownError,
    ToolRefusedError,
    ToolSettings,
    moment,
)

TABLE = re.compile(r"[a-z][a-z0-9_]{0,79}")
_APPROVALS = "sysapproval_approver"
_ID = re.compile(r"[0-9a-f]{32}")
_ANSWERS = {"approved": True, "rejected": False}
_LONGEST_TITLE = 160
_FIELDS = (
    "sys_id,state,approver,approver.name,approver.email,approver.user_name,"
    "sys_updated_on,sys_updated_by"
)


class ServiceNow:
    def __init__(self, http: Http, settings: ToolSettings) -> None:
        self._http = http
        self._settings = settings

    def check(self) -> None:
        for table in (self._settings.place, _APPROVALS):
            try:
                self._get(table, {"sysparm_limit": "1", "sysparm_fields": "sys_id"})
            except TicketGoneError as error:
                raise ToolRefusedError(
                    f"ServiceNow does not show the table “{table}” to this account.",
                    next_step="Check the name of the table, and the rights of the account.",
                ) from error

    def create(self, ticket: NewTicket) -> TicketRef:
        record = {
            "short_description": " ".join(ticket.title.split())[:_LONGEST_TITLE],
            "description": ticket.text,
            "correlation_id": ticket.code,
            "correlation_display": "Nx FineTuningApp",
        }
        if self._settings.group:
            record["assignment_group"] = self._settings.group
        made = self._http.call(
            "POST",
            f"/api/now/table/{self._settings.place}",
            body=record,
            # The group is given by its name, as people see it.
            params={"sysparm_input_display_value": "true", "sysparm_fields": "sys_id,number"},
        )
        return self._ref(_result(made, dict))

    def find(self, code: str) -> TicketRef | None:
        found = self._get(
            self._settings.place,
            {
                "sysparm_query": f"correlation_id={code}",
                "sysparm_limit": "1",
                "sysparm_fields": "sys_id,number",
            },
        )
        return self._ref(found[0]) if found else None

    def read(self, ticket: TicketRef) -> TicketState:
        record = _result(
            self._http.call(
                "GET",
                f"/api/now/table/{self._settings.place}/{ticket.id}",
                params={"sysparm_fields": "number,approval"},
            ),
            dict,
        )
        approvals = self._get(
            _APPROVALS,
            {
                "sysparm_query": f"sysapproval={ticket.id}^ORDERBYsys_updated_on",
                "sysparm_fields": _FIELDS,
                "sysparm_exclude_reference_link": "true",
                "sysparm_limit": "200",
            },
        )
        try:
            answers = tuple(_answer(it) for it in approvals if it.get("state") in _ANSWERS)
        except (KeyError, ValueError) as error:
            raise _strange() from error
        return TicketState(status=str(record.get("approval") or ""), answers=answers)

    def comment(self, ticket: TicketRef, text: str) -> None:
        self._http.call(
            "PATCH",
            f"/api/now/table/{self._settings.place}/{ticket.id}",
            # Between these marks ServiceNow would show HTML.
            body={"comments": re.sub(r"\[(/?code)\]", r"(\1)", text, flags=re.IGNORECASE)},
            params={"sysparm_fields": "sys_id"},
        )

    def _get(self, table: str, params: Mapping[str, str]) -> list[Any]:
        found = _result(self._http.call("GET", f"/api/now/table/{table}", params=params), list)
        assert isinstance(found, list)
        return found

    def _ref(self, record: Any) -> TicketRef:
        table = self._settings.place
        try:
            sys_id = str(record["sys_id"])
            if not _ID.fullmatch(sys_id):
                raise ValueError("not an ID")
            return TicketRef(
                id=sys_id,
                key=str(record.get("number") or sys_id),
                url=f"{self._settings.url}/{table}.do?sys_id={sys_id}",
            )
        except (KeyError, TypeError, ValueError) as error:
            raise _strange() from error


def _answer(record: Mapping[str, Any]) -> TicketAnswer:
    person = TicketPerson(
        id=str(record["approver"]),
        name=str(record.get("approver.name") or "Somebody"),
        mail=str(record["approver.email"]) if record.get("approver.email") else None,
        is_person=bool(record["approver"]),
    )
    changed_by = str(record.get("sys_updated_by") or "")
    is_own = bool(changed_by) and changed_by == str(record.get("approver.user_name") or "")
    return TicketAnswer(
        is_approved=_ANSWERS[str(record["state"])],
        person=person,
        at=moment(record["sys_updated_on"]),
        problem=None
        if is_own
        else f"Not {person.name}, but the account “{changed_by}” gave this answer in ServiceNow.",
    )


def _result(answer: Any, kind: type) -> Any:
    found = answer.get("result") if isinstance(answer, dict) else None
    if not isinstance(found, kind):
        raise _strange()
    return found


def _strange() -> ToolDownError:
    return ToolDownError(
        "ServiceNow answered in a way that the app does not understand.",
        next_step="Decide in the app, and report this answer of ServiceNow.",
    )
