"""Decisions through tickets in Jira and ServiceNow (INT-5, #163), with stand-ins for both."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import Gate, GateKind, GateState
from nx_engine.contracts.security import Right
from nx_engine.core.types import utc_now
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID as PROJECT
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.registry.tickets.jira import plain
from nx_engine.modules.registry.tickets.service import (
    Draft,
    Ticket,
    TicketStep,
    TicketToolNotSetUpError,
)

from .gate_suite import ANA, LENA, OMAR
from .team import BEN, FAY, Team
from .ticket_tools import (
    Account,
    FakeJira,
    FakeJiraDataCenter,
    FakeServiceNow,
    FakeTool,
    Record,
)

SECRET = f"registry/{PROJECT}/ticket_password"
ACCOUNTS = {
    who.id: Account(
        id=f"{number:032x}", name=who.name, mail=f"{who.name.split()[0].lower()}@example.com"
    )
    for number, who in enumerate((ANA, OMAR, LENA, FAY, BEN), start=10)
}


class Office:
    """A team that works with a ticket tool."""

    def __init__(self, path: Path, tool: type[FakeTool]) -> None:
        self.now = utc_now()
        self.team = Team(path, clock=lambda: self.now)
        self.tool = tool(lambda: self.now)
        self.team.security.egress.respond = self.tool
        self.tickets = self.team.service.tickets
        self.gates = self.team.service.gates
        self.version = self.team.built()

    def connect(self, **changes: object) -> None:
        draft = Draft(
            settings=self.tool.settings,
            gates=(GateKind.PROMOTION,),
            password=self.tool.password,
            allow_address=True,
        )
        with self.team.acting(LENA):
            self.tickets.set_up(PROJECT, replace(draft, **changes))  # type: ignore[arg-type]

    def introduce(self) -> None:
        """As if everybody had answered before, and Lena had said who each one is."""
        people = self.team.service.people
        for person_id, account in ACCOUNTS.items():
            person = people.find(person_id, PROJECT)
            self.tickets.accounts._keep(PROJECT, account.id, account.name, person, LENA.name)

    def ask(self) -> Gate:
        return self.team.service.ask_release(self.version.id)

    def round(self, minutes: int = 1) -> None:
        self.now += timedelta(minutes=minutes)
        self.tickets.tick()

    def answer(self, who: str, approve: bool = True, record: Record | None = None) -> None:
        self.tool.answer(record or self.tool.records[-1], ACCOUNTS[who], approve)

    def ticket(self, gate: Gate) -> Ticket:
        ticket = self.tickets.of_gate(gate.id)
        assert ticket is not None
        return ticket

    def problem(self) -> str | None:
        tool = self.tickets.tool(PROJECT)
        assert tool is not None
        return tool.problem

    def actions(self) -> list[str]:
        return self.team.security.audit.actions()


@pytest.fixture(params=[FakeJira, FakeJiraDataCenter, FakeServiceNow])
def office(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Office]:
    office = Office(tmp_path / "nx.db", request.param)
    office.connect()
    if request.param is FakeJiraDataCenter:
        office.introduce()
    yield office


@pytest.fixture(params=[FakeJira, FakeServiceNow])
def by_mail(tmp_path: Path, request: pytest.FixtureRequest) -> Office:
    """A tool whose emails say who somebody is."""
    office = Office(tmp_path / "nx.db", request.param)
    office.connect()
    return office


@pytest.fixture
def jira(tmp_path: Path) -> Office:
    office = Office(tmp_path / "nx.db", FakeJira)
    office.connect()
    return office


@pytest.fixture
def servicenow(tmp_path: Path) -> Office:
    office = Office(tmp_path / "nx.db", FakeServiceNow)
    office.connect()
    return office


# From the question to the answer


def test_an_open_question_becomes_a_ticket_with_a_link(office: Office) -> None:
    gate = office.ask()
    office.round()
    [record] = office.tool.records
    ticket = office.ticket(gate)
    assert ticket.step is TicketStep.OPEN
    assert ticket.ref is not None
    assert ticket.ref.key == record.key
    assert ticket.ref.url.startswith(office.tool.settings.url)
    assert record.key in ticket.ref.url or record.id in ticket.ref.url
    assert gate.request.title in office.tool.title(record)
    assert gate.request.evidence[0].label in office.tool.text(record)
    assert "registry.ticket_made" in office.actions()
    office.round()
    assert len(office.tool.records) == 1


def test_an_approval_in_the_ticket_comes_back(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.answer(FAY.id)
    office.round()
    [decision] = office.gates.decisions_about(office.version.id)
    [record] = office.tool.records
    assert decision.is_approved
    assert decision.decided_by == FAY
    assert record.key in decision.reason
    assert not decision.same_person
    assert office.team.service.can_serve(office.version.id).allowed
    assert office.ticket(gate).step is TicketStep.DONE
    assert "Decided: Fay Sample approved it" in record.comments[-1]
    assert "registry.ticket_answered" in office.actions()


def test_a_refusal_in_the_ticket_comes_back(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.answer(FAY.id, approve=False)
    office.round()
    decision = office.gates.get_gate(gate.id).decision
    assert decision is not None
    assert not decision.is_approved
    assert "Fay Sample refused it" in office.tool.records[0].comments[-1]


# Who counts


def test_the_builder_cannot_approve_in_the_ticket(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.answer(ANA.id)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.OPEN
    note = office.ticket(gate).note or ""
    assert "does not count. Ana Sample trained it" in note
    [comment] = office.tool.records[0].comments
    assert "another person has to approve it" in comment
    assert office.actions().count("registry.ticket_answer_refused") == 1
    office.round()
    # It says so once, and goes on looking.
    assert len(office.tool.records[0].comments) == 1
    assert office.actions().count("registry.ticket_answer_refused") == 1


def test_who_may_not_approve_here(office: Office) -> None:
    office.team.rights[BEN.id] = frozenset({Right.LOOK})
    gate = office.ask()
    office.round()
    office.answer(BEN.id)
    office.round()
    assert "may not approve in this project" in (office.ticket(gate).note or "")
    # As soon as they may, the same answer counts.
    office.team.rights[BEN.id] = frozenset({Right.LOOK, Right.APPROVE})
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.APPROVED


def test_somebody_who_stands_in_can_answer_the_ticket(office: Office) -> None:
    office.team.rights[BEN.id] = frozenset({Right.LOOK})
    until = office.now + timedelta(days=3)
    with office.team.acting(FAY):
        office.team.service.stand_ins.name(PROJECT, BEN.id, until=until, reason="I am away.")
    office.ask()
    office.round()
    office.answer(BEN.id)
    office.round()
    [decision] = office.gates.decisions_about(office.version.id)
    assert decision.approvals[0].named_by == "Fay Sample"


def test_a_stranger_does_not_count(by_mail: Office) -> None:
    gate = by_mail.ask()
    by_mail.round()
    stranger = Account(id="f" * 32, name="Kim Sample", mail="kim@example.com")
    by_mail.tool.answer(by_mail.tool.records[0], stranger, True)
    by_mail.round()
    assert by_mail.gates.get_gate(gate.id).state is GateState.OPEN
    assert "Nobody with the email of Kim Sample" in (by_mail.ticket(gate).note or "")


def test_the_same_mail_twice_does_not_count(by_mail: Office) -> None:
    by_mail.team.mails[BEN.id] = by_mail.team.mails[FAY.id].upper()
    gate = by_mail.ask()
    by_mail.round()
    by_mail.answer(FAY.id)
    by_mail.round()
    assert "Several people" in (by_mail.ticket(gate).note or "")


def test_nobody_takes_the_place_of_somebody_else_by_a_new_mail(by_mail: Office) -> None:
    by_mail.ask()
    by_mail.round()
    by_mail.answer(FAY.id)
    by_mail.round()
    # Ana gives her account the mail of Fay, and approves her next version.
    by_mail.version = by_mail.team.service.register(sample_new_version("run-2"))
    by_mail.team.evaluation.set_gate(by_mail.version.id, GateStatus.PASSED)
    gate = by_mail.ask()
    by_mail.round()
    ana = replace(ACCOUNTS[ANA.id], mail="fay@example.com")
    by_mail.tool.answer(by_mail.tool.records[-1], ana, True)
    by_mail.round()
    assert by_mail.gates.get_gate(gate.id).state is GateState.OPEN
    assert "belongs to Fay Sample already" in (by_mail.ticket(gate).note or "")


def test_a_program_does_not_count(jira: Office) -> None:
    gate = jira.ask()
    jira.round()
    robot = Account(id="robot", name="Automation", mail="fay@example.com", is_program=True)
    jira.tool.answer(jira.tool.records[0], robot, True)
    jira.round()
    assert "a rule or a program" in (jira.ticket(gate).note or "")


def test_an_answer_in_the_name_of_somebody_else_does_not_count(servicenow: Office) -> None:
    gate = servicenow.ask()
    servicenow.round()
    assert isinstance(servicenow.tool, FakeServiceNow)
    servicenow.tool.answer(servicenow.tool.records[0], ACCOUNTS[FAY.id], True, by="admin")
    servicenow.round()
    note = servicenow.ticket(gate).note or ""
    assert "Not Fay Sample, but the account “admin” gave this answer" in note
    assert servicenow.gates.get_gate(gate.id).state is GateState.OPEN


def test_an_admin_says_who_it_is_when_the_tool_hides_the_mail(by_mail: Office) -> None:
    by_mail.tool.hides_mail = True
    gate = by_mail.ask()
    by_mail.round()
    by_mail.answer(FAY.id)
    by_mail.round()
    assert "does not show the email of Fay Sample" in (by_mail.ticket(gate).note or "")
    [account] = by_mail.tickets.accounts.of(PROJECT)
    assert (account.name, account.person_id) == ("Fay Sample", None)
    with by_mail.team.acting(LENA):
        by_mail.tickets.match(PROJECT, account.id, FAY.id)
    by_mail.tickets.tick()
    [decision] = by_mail.gates.decisions_about(by_mail.version.id)
    assert decision.decided_by == FAY
    [account] = by_mail.tickets.accounts.of(PROJECT)
    assert (account.person_name, account.matched_by) == ("Fay Sample", "Lena Sample")


def test_an_email_in_jira_data_center_proves_nothing(tmp_path: Path) -> None:
    """Ana built the version. She gives her account the email of Fay before Fay ever answered."""
    office = Office(tmp_path / "nx.db", FakeJiraDataCenter)
    office.connect()
    gate = office.ask()
    office.round()
    ana = replace(ACCOUNTS[ANA.id], name="Fay Sample", mail="fay@example.com")
    office.tool.answer(office.tool.records[0], ana, True)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.OPEN
    assert "an admin has to say once" in (office.ticket(gate).note or "")
    office.answer(FAY.id)
    office.round()
    with office.team.acting(LENA):
        office.tickets.match(PROJECT, ACCOUNTS[FAY.id].id, FAY.id)
    office.tickets.tick()
    [decision] = office.gates.decisions_about(office.version.id)
    assert decision.decided_by == FAY


def test_an_admin_says_that_an_account_is_nobody(by_mail: Office) -> None:
    gate = by_mail.ask()
    by_mail.round()
    by_mail.answer(ANA.id)
    by_mail.round()
    [account] = by_mail.tickets.accounts.of(PROJECT)
    with by_mail.team.acting(LENA):
        by_mail.tickets.match(PROJECT, account.id, None)
    by_mail.tickets.tick()
    assert "Lena Sample said that" in (by_mail.ticket(gate).note or "")


# Two people


def test_two_people_are_needed(office: Office) -> None:
    office.gates.set_gate(
        PROJECT, GateKind.PROMOTION, is_on=True, approvals_needed=2, reason="A rule of the bank."
    )
    gate = office.ask()
    office.round()
    office.answer(FAY.id)
    office.round()
    office.round()
    now = office.gates.get_gate(gate.id)
    assert (now.state, len(now.approvals)) == (GateState.OPEN, 1)
    assert "1 of 2 people have approved it" in (office.ticket(gate).note or "")
    assert len(office.tool.records[0].comments) == 1
    office.team.approve(office.version, BEN)
    office.round()
    assert "Fay Sample and Ben Sample approved it" in office.tool.records[0].comments[-1]


def test_two_approvers_in_servicenow(servicenow: Office) -> None:
    servicenow.gates.set_gate(
        PROJECT, GateKind.PROMOTION, is_on=True, approvals_needed=2, reason="A rule of the bank."
    )
    gate = servicenow.ask()
    servicenow.round()
    servicenow.answer(FAY.id)
    servicenow.answer(ANA.id)
    servicenow.answer(BEN.id)
    servicenow.round()
    decision = servicenow.gates.get_gate(gate.id).decision
    assert decision is not None
    assert {it.by for it in decision.approvals} == {FAY, BEN}


# The model changed


def test_the_model_changed_after_the_approval(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.answer(FAY.id)
    # Before the app looks at the ticket, the tests of the model have another result.
    result = office.team.evaluation.gate(office.version.id)
    office.team.evaluation.gates[office.version.id] = replace(result, summary="Worse than before.")
    office.round()
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.OPEN
    [old, new] = office.tool.records
    assert "an answer here does not count any more" in old.comments[-1]
    assert f"look at ticket {new.key}" in old.comments[-1]
    assert office.ticket(gate).ref is not None
    assert office.ticket(gate).ref.key == new.key  # type: ignore[union-attr]
    office.answer(FAY.id, record=new)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.APPROVED


def test_moved_on_or_back_before_the_app_looked(jira: Office) -> None:
    gate = jira.ask()
    jira.round()
    assert isinstance(jira.tool, FakeJira)
    [record] = jira.tool.records
    jira.answer(FAY.id)
    jira.tool.move(record, ACCOUNTS[FAY.id], "To Do")
    jira.round()
    assert jira.gates.get_gate(gate.id).state is GateState.OPEN


# The tool is down


def down(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, text="<html>Maintenance</html>")


def test_the_app_still_decides_and_the_ticket_is_updated_later(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.tool.answers_with = down
    office.round()
    assert "busy or broken" in (office.problem() or "")
    assert office.team.approve(office.version, FAY)
    office.round()
    [record] = office.tool.records
    assert record.comments == []
    office.tool.answers_with = lambda _request: None
    office.round(minutes=31)
    assert "Decided: Fay Sample approved it" in record.comments[-1]
    assert office.ticket(gate).step is TicketStep.DONE
    assert office.problem() is None
    assert office.actions().count("registry.ticket_tool_failed") == 1


def test_it_was_down_when_the_question_came(office: Office) -> None:
    office.tool.answers_with = down
    gate = office.ask()
    office.round()
    ticket = office.ticket(gate)
    assert (ticket.step, ticket.ref) == (TicketStep.NEW, None)
    office.tool.answers_with = lambda _request: None
    office.round(minutes=31)
    assert office.ticket(gate).step is TicketStep.OPEN


def test_the_pauses_get_longer(office: Office) -> None:
    office.ask()
    office.tool.answers_with = down
    before = len(office.tool.requests)
    for _ in range(120):  # one hour
        office.now += timedelta(seconds=30)
        office.tickets.tick()
    assert 5 <= len(office.tool.requests) - before <= 7


def test_the_tool_says_how_long_to_wait(office: Office) -> None:
    office.ask()
    office.tool.answers_with = lambda _: httpx.Response(429, headers={"Retry-After": "7200"})
    office.round()
    before = len(office.tool.requests)
    office.round(minutes=100)
    assert len(office.tool.requests) == before
    office.round(minutes=21)
    assert len(office.tool.requests) > before


def test_an_answer_that_got_lost_makes_no_second_ticket(office: Office) -> None:
    gate = office.ask()
    office.tool.loses_next_answer = True
    office.round()
    assert office.ticket(gate).step is TicketStep.NEW
    office.round(minutes=5)
    [record] = office.tool.records
    ticket = office.ticket(gate)
    assert ticket.ref is not None
    assert (ticket.step, ticket.ref.key) == (TicketStep.OPEN, record.key)


def test_a_question_decided_while_the_answer_was_lost(office: Office) -> None:
    office.ask()
    office.tool.loses_next_answer = True
    office.round()
    office.team.approve(office.version, FAY)
    office.round(minutes=5)
    [record] = office.tool.records
    assert "Decided" in record.comments[-1]


def test_a_question_decided_before_there_was_a_ticket(office: Office) -> None:
    office.tool.answers_with = down
    gate = office.ask()
    office.round()
    office.team.approve(office.version, FAY)
    office.tool.answers_with = lambda _request: None
    office.round(minutes=5)
    office.round()
    # The app asked for it before, so it looks once whether the ticket is there.
    assert len(office.tool.records) <= 1
    assert office.ticket(gate).step is TicketStep.DONE


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>Your instance is hibernating</html>"),
        httpx.Response(200, json=["something", "else"]),
        httpx.Response(200, json={"result": 7, "fields": 7}),
        httpx.Response(200, content=b"[" + b" " * 6_000_000),
    ],
)
def test_strange_answers_are_no_answers(office: Office, answer: httpx.Response) -> None:
    gate = office.ask()
    office.round()
    office.tool.answers_with = lambda _: httpx.Response(
        answer.status_code, headers=answer.headers, content=answer.content
    )
    office.round()
    assert office.problem() is not None
    assert office.gates.get_gate(gate.id).state is GateState.OPEN


# Tickets that are gone, and tools that refuse


def test_a_deleted_ticket_can_be_made_again(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.tool.remove(office.tool.records[0])
    office.round()
    ticket = office.ticket(gate)
    assert ticket.step is TicketStep.GONE
    assert office.problem() is None
    office.round()
    assert office.tool.records == []
    office.tickets.look_now(gate.id)
    office.tickets.tick()
    assert len(office.tool.records) == 1
    assert office.ticket(gate).step is TicketStep.OPEN


def test_a_wrong_password_is_shown(office: Office) -> None:
    office.ask()
    office.tool.password = "another one"
    office.round()
    assert "did not accept the account" in (office.problem() or "")


def test_the_tool_takes_no_comment_on_a_closed_ticket(office: Office) -> None:
    def no_comments(request: httpx.Request) -> httpx.Response | None:
        is_comment = request.url.path.endswith("/comment") or request.method == "PATCH"
        return (
            httpx.Response(400, json={"errorMessages": ["It is closed."]}) if is_comment else None
        )

    gate = office.ask()
    office.round()
    office.tool.answers_with = no_comments
    office.answer(FAY.id)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.APPROVED
    assert office.ticket(gate).step is TicketStep.DONE


def test_a_withdrawn_question_closes_its_ticket(office: Office) -> None:
    gate = office.ask()
    office.round()
    office.gates.withdraw_gate(gate.id, reason="Not needed.")
    office.round()
    assert "withdrawn" in office.tool.records[0].comments[-1]


def test_a_problem_needs_the_app(office: Office) -> None:
    office.team.evaluation.set_gate(office.version.id, GateStatus.NOT_PASSED)
    gate = office.ask()
    assert gate.request.problems
    office.round()
    assert "can only be refused here" in office.tool.text(office.tool.records[0])
    office.answer(FAY.id)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.OPEN
    assert "does not count" in (office.ticket(gate).note or "")


# Settings


def test_the_password_is_only_in_the_secret_store(office: Office) -> None:
    assert office.tool.password not in str(office.tickets.tool(PROJECT))
    assert SECRET in {it.name for it in office.team.security.secrets.list()}
    entries = office.team.security.audit.entries
    entry = next(it for it in entries if it.action == "registry.ticket_tool_set")
    assert office.tool.password not in str(entry)


def test_nothing_is_saved_when_it_does_not_work(tmp_path: Path) -> None:
    office = Office(tmp_path / "nx.db", FakeJira)
    settings = office.tool.settings
    egress = office.team.security.egress
    wrongs: list[tuple[dict[str, object], str]] = [
        ({"password": "wrong"}, "did not accept"),
        ({"settings": replace(settings, place="PAYMENTS")}, "does not show a project"),
        ({"settings": replace(settings, ticket_type="Bug")}, "no issue type “Bug”"),
        ({"settings": replace(settings, approved_status="OK")}, "no status “OK”"),
        ({"settings": replace(settings, place='PAY" OR 1=1')}, "not the key"),
        ({"settings": replace(settings, url="https://bank.example/?a=b")}, "not the address"),
        ({"settings": replace(settings, refused_status="approved")}, "the same status"),
        ({"gates": ()}, "No kind of decision"),
        ({"password": None}, "password or access token is missing"),
        ({"allow_address": False}, "bank.atlassian.example"),
    ]
    for wrong, match in wrongs:
        with pytest.raises(TicketToolNotSetUpError, match=match):
            office.connect(**wrong)
    assert office.tickets.tool(PROJECT) is None
    assert list(egress.rules()) == []
    assert SECRET not in {it.name for it in office.team.security.secrets.list()}


def test_a_stored_password_goes_to_no_other_address(office: Office) -> None:
    other = replace(office.tool.settings, url="https://elsewhere.example")
    with pytest.raises(TicketToolNotSetUpError, match="password or access token is missing"):
        office.connect(settings=other, password=None)
    office.connect(password=None)


def test_the_end_of_the_connection(office: Office) -> None:
    gate = office.ask()
    office.round()
    with office.team.acting(LENA):
        office.tickets.end(PROJECT)
    assert office.tickets.tool(PROJECT) is None
    assert list(office.team.security.egress.rules()) == []
    assert SECRET not in {it.name for it in office.team.security.secrets.list()}
    office.answer(FAY.id)
    office.round()
    assert office.gates.get_gate(gate.id).state is GateState.OPEN
    assert office.ticket(gate).step is TicketStep.DONE


def test_the_desktop_app_has_no_tickets(tmp_path: Path) -> None:
    from .support import World

    alone = World(tmp_path / "nx.db")
    draft = Draft(settings=FakeJira.settings, gates=(GateKind.PROMOTION,), password="x")
    with pytest.raises(TicketToolNotSetUpError, match="one person decides"):
        alone.service.tickets.set_up(PROJECT, draft)


def test_names_are_no_commands_for_jira() -> None:
    assert plain("[here|https://x.example] {noformat} *a*") == (
        r"\[here\|https://x.example\] \{noformat\} \*a\*"
    )


def test_old_tickets_are_read_less_often(office: Office) -> None:
    office.ask()
    office.round()
    office.round(minutes=60 * 24)
    before = len(office.tool.requests)
    for _ in range(14):
        office.round()
    assert len(office.tool.requests) == before
    office.round(minutes=2)
    assert len(office.tool.requests) > before


def test_a_mistake_in_one_project_is_shown(office: Office, monkeypatch: pytest.MonkeyPatch) -> None:
    office.ask()

    def broken(*_args: object, **_more: object) -> None:
        raise KeyError("a bug")

    monkeypatch.setattr(office.tickets, "_add", broken)
    office.round()
    assert "The app made a mistake" in (office.problem() or "")
