"""Stand-ins for Jira and ServiceNow. They answer like the documentation says (see
docs/decisions/E17.7.md), check what they get, and can be broken. All people are made up."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from nx_engine.modules.registry.tickets.tools import ToolKind, ToolSettings


@dataclass
class Account:
    id: str
    name: str
    mail: str
    is_program: bool = False


@dataclass
class Record:
    id: str
    key: str
    fields: dict[str, Any]
    comments: list[str] = field(default_factory=list)
    status: str = "To Do"
    changes: list[dict[str, Any]] = field(default_factory=list)
    """The changelog of Jira."""
    approvals: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The approvers of ServiceNow."""


class FakeTool:
    settings: ToolSettings
    password = "made-up-token"

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.clock = clock
        self.records: list[Record] = []
        self.hides_mail = False
        self.answers_with: Callable[[httpx.Request], httpx.Response | None] = lambda _request: None
        """Breaks the tool: what it returns goes out in place of the real answer."""
        self.loses_next_answer = False
        self.requests: list[httpx.Request] = []

    @property
    def host(self) -> str:
        return self.settings.url.removeprefix("https://")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == self.host
        broken = self.answers_with(request)
        if broken is not None:
            return broken
        if request.headers.get("authorization") != self.authorization():
            return httpx.Response(401, json={"errorMessages": ["You are not signed in."]})
        body = json.loads(request.content) if request.content else {}
        status, answer = self.respond(
            request.method, request.url.path, dict(request.url.params), body
        )
        if self.loses_next_answer and request.method == "POST":
            self.loses_next_answer = False
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(status, json=answer)

    def authorization(self) -> str:
        if not self.settings.account:
            return f"Bearer {self.password}"
        both = f"{self.settings.account}:{self.password}".encode()
        return f"Basic {base64.b64encode(both).decode()}"

    def respond(
        self, method: str, path: str, params: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, Any]:
        raise NotImplementedError

    def answer(self, record: Record, who: Account, approve: bool) -> None:
        """Somebody approves or refuses the ticket in the tool."""
        raise NotImplementedError

    def title(self, record: Record) -> str:
        raise NotImplementedError

    def text(self, record: Record) -> str:
        return str(record.fields["description"])

    def remove(self, record: Record) -> None:
        self.records.remove(record)

    def _find(self, id: str) -> Record | None:
        return next((it for it in self.records if id in (it.id, it.key)), None)


class FakeJira(FakeTool):
    is_cloud = True
    settings = ToolSettings(
        kind=ToolKind.JIRA,
        url="https://bank.atlassian.example",
        account="app@example.com",
        place="PAY",
        ticket_type="Approval",
        approved_status="Approved",
        refused_status="Declined",
    )

    def respond(
        self, method: str, path: str, params: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, Any]:
        path = path.removeprefix("/rest/api/2")
        if (method, path) == ("GET", "/myself"):
            return 200, {"displayName": "The app"}
        if (method, path) == ("GET", "/project/PAY/statuses"):
            names = ("To Do", "Approved", "Declined", "Done")
            statuses = [{"name": it} for it in names]
            return 200, [
                {"name": "Task", "statuses": []},
                {"name": "Approval", "statuses": statuses},
            ]
        if (method, path) == ("GET", "/search/jql" if self.is_cloud else "/search"):
            wanted = re.fullmatch(r'project = "PAY" AND summary ~ "(\w+)"', params["jql"])
            assert wanted is not None
            found = [it for it in self.records if wanted[1] in it.fields["summary"]]
            return 200, {"issues": [{"id": it.id, "key": it.key} for it in found]}
        if (method, path) == ("POST", "/issue"):
            fields = body["fields"]
            assert fields["project"] == {"key": "PAY"}
            assert fields["issuetype"] == {"name": "Approval"}
            assert 0 < len(fields["summary"]) <= 255
            number = 10_001 + len(self.requests)
            self.records.append(Record(id=str(number), key=f"PAY-{number}", fields=fields))
            return 201, {"id": str(number), "key": f"PAY-{number}", "self": "https://…"}
        match = re.fullmatch(r"/issue/([^/]+)(/comment)?", path)
        record = self._find(match[1]) if match else None
        if record is None:
            return 404, {"errorMessages": ["Issue does not exist or you do not have permission."]}
        if match and match[2]:
            record.comments.append(body["body"])
            return 201, {"id": "1", "created": self._now()}
        assert params["expand"] == "changelog"
        # Cloud starts with the newest change, Data Center with the oldest one.
        changes = record.changes[::-1] if self.is_cloud else record.changes
        return 200, {
            "id": record.id,
            "key": record.key,
            "fields": {"status": {"name": record.status}},
            "changelog": {"histories": changes},
        }

    def _now(self) -> str:
        return self.clock().strftime("%Y-%m-%dT%H:%M:%S.000+0000")

    def answer(self, record: Record, who: Account, approve: bool) -> None:
        self.move(record, who, "Approved" if approve else "Declined")

    def move(self, record: Record, who: Account, status: str) -> None:
        moved = {"field": "status", "fromString": record.status, "toString": status}
        record.changes.append(
            {
                "id": str(len(record.changes)),
                "author": self._author(who),
                "created": self._now(),
                "items": [{"field": "assignee", "toString": who.name}, moved],
            }
        )
        record.status = status

    def _author(self, who: Account) -> dict[str, Any]:
        author = {
            "accountId": who.id,
            "accountType": "app" if who.is_program else "atlassian",
            "displayName": who.name,
        }
        return author if self.hides_mail else {**author, "emailAddress": who.mail}

    def title(self, record: Record) -> str:
        return str(record.fields["summary"])


class FakeJiraDataCenter(FakeJira):
    is_cloud = False
    settings = ToolSettings(
        kind=ToolKind.JIRA,
        url="https://jira.bank.example",
        account="",
        place="PAY",
        ticket_type="Approval",
        approved_status="Approved",
        refused_status="Declined",
    )

    def _author(self, who: Account) -> dict[str, Any]:
        author = {"key": who.id, "name": who.id.casefold(), "displayName": who.name}
        return author if self.hides_mail else {**author, "emailAddress": who.mail}


class FakeServiceNow(FakeTool):
    settings = ToolSettings(
        kind=ToolKind.SERVICENOW,
        url="https://bank.service-now.example",
        account="nx.app",
        place="change_request",
        group="Model approvals",
    )

    def respond(
        self, method: str, path: str, params: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, Any]:
        match = re.fullmatch(r"/api/now/table/(\w+)(?:/(\w+))?", path)
        assert match is not None
        table, sys_id = match[1], match[2]
        if table == "sysapproval_approver":
            wanted = re.match(r"sysapproval=(\w+)", params.get("sysparm_query", ""))
            record = self._find(wanted[1]) if wanted else None
            return 200, {"result": list(record.approvals.values()) if record else []}
        if table != "change_request":
            return 400, {"error": {"message": "Invalid table", "detail": None}, "status": "failure"}
        if method == "POST":
            assert params["sysparm_input_display_value"] == "true"
            assert body["assignment_group"] == "Model approvals"
            number = len(self.requests)
            self.records.append(Record(id=f"{number:032x}", key=f"CHG{number:07}", fields=body))
            return 201, {"result": {"sys_id": f"{number:032x}", "number": f"CHG{number:07}"}}
        if sys_id is None:
            code = re.fullmatch(r"correlation_id=(\w+)", params.get("sysparm_query", ""))
            found = [it for it in self.records if code and it.fields["correlation_id"] == code[1]]
            return 200, {"result": [{"sys_id": it.id, "number": it.key} for it in found]}
        record = self._find(sys_id)
        if record is None:
            return 404, {
                "error": {"message": "No Record found", "detail": "ACL"},
                "status": "failure",
            }
        if method == "PATCH":
            record.comments.append(body["comments"])
            return 200, {"result": {"sys_id": record.id}}
        return 200, {"result": {"number": record.key, "approval": record.status}}

    def answer(self, record: Record, who: Account, approve: bool, by: str | None = None) -> None:
        record.approvals[who.id] = {
            "sys_id": who.id,
            "state": "approved" if approve else "rejected",
            "approver": who.id,
            "approver.name": who.name,
            "approver.email": "" if self.hides_mail else who.mail,
            "approver.user_name": who.id.casefold(),
            "sys_updated_on": self.clock().strftime("%Y-%m-%d %H:%M:%S"),
            "sys_updated_by": "workflow" if who.is_program else by or who.id.casefold(),
        }
        record.status = "approved" if approve else "rejected"

    def title(self, record: Record) -> str:
        return str(record.fields["short_description"])
