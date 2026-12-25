"""What other modules may ask about people who are not there: for messages, tickets and stand-ins."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.security import Actor, ActorKind, Right
from nx_engine.modules.security.identity import job_caller, who
from nx_engine.modules.security.identity.rights import EVERYWHERE
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, Grant, Role
from nx_engine.modules.security.tests.team_server import ADDRESS
from nx_engine.modules.security.tests.test_custom_roles import Office, office, settings
from nx_engine.modules.security.tests.test_identity import Server, _internet, server
from nx_engine.modules.security.tests.test_scim import Sender

__all__ = ["_internet", "office", "server", "settings"]

SCRIPT = Actor(kind=ActorKind.AGENT, name="Script “Night upload”", id="key-1")


def names(people: Any) -> list[str]:
    return [person.name for person in people]


def test_who_has_a_right_in_a_project(office: Office) -> None:
    identity = office.server.security.identity
    claims, cards = office.projects["Claims EU"], office.projects["Cards"]
    office.give("claims-team", "approver", "Claims EU")
    office.server.sign_in(office.provider, "ben-2")
    assert names(identity.people_with(Right.APPROVE, claims)) == ["Ana Diaz", "Ben Osei"]
    assert names(identity.people_with(Right.APPROVE, cards)) == ["Ana Diaz"]
    assert names(identity.people_with(Right.APPROVE)) == ["Ana Diaz"], "for what all projects share"
    assert names(identity.people_with(Right.LOOK, claims)) == ["Ana Diaz", "Ben Osei", "Lea Marin"]
    ben = next(it for it in identity.people_with(Right.LOOK, claims) if it.name == "Ben Osei")
    assert (ben.email, ben.is_shared) == ("ben@example.com", False)
    assert identity.person(ben.id) == ben
    assert identity.person_can(ben.id, Right.APPROVE, claims)
    assert not identity.person_can(ben.id, Right.APPROVE, cards)
    assert not identity.person_can(ben.id, Right.MANAGE, claims)
    assert identity.person("nobody") is None and not identity.person_can("nobody", Right.LOOK)


def test_somebody_whom_the_login_service_switched_off_is_gone_at_once(office: Office) -> None:
    identity = office.server.security.identity
    office.give("claims-team", "approver")
    office.server.sign_in(office.provider, "ben-2")
    ben = next(it for it in identity.people_with(Right.APPROVE) if it.name == "Ben Osei")
    sender = Sender(office.server, office.provider, office.ana)
    listed = sender.entra_adds("ben-2", "Ben Osei")
    assert identity.person(ben.id)
    sender.entra_switches(listed, on=False)
    assert identity.person(ben.id) is None
    assert not identity.person_can(ben.id, Right.LOOK)
    assert names(identity.people_with(Right.APPROVE)) == ["Ana Diaz"]


def test_an_admin_marks_an_account_that_several_people_use(office: Office) -> None:
    identity = office.server.security.identity
    lea = next(it for it in identity.people_with(Right.LOOK) if it.name == "Lea Marin")
    place = f"/people/{lea.id}/shared"
    office.ask(office.ana, "PUT", place, {"is_shared": True}, 204)
    office.ask(office.ana, "PUT", place, {"is_shared": True}, 204)
    found = identity.person(lea.id)
    assert found and found.is_shared
    listed = office.ask(office.ana, "GET", "/people")["people"]
    assert [it["name"] for it in listed if it["is_shared"]] == ["Lea Marin"]
    log = office.server.security.audit.all()
    assert [it.object_id for it in log if it.action == "security.person_marked"] == [lea.id]
    office.server.sign_in(office.provider, "lea-4")
    found = identity.person(lea.id)
    assert found and found.is_shared, "a new sign-in does not take the mark away"
    unknown = "/people/00000000-0000-7000-8000-000000000000/shared"
    office.ask(office.ana, "PUT", unknown, {"is_shared": True}, 404)


def test_the_page_behind_a_link_needs_no_sign_in_and_nothing_else_opens(server: Server) -> None:
    page = server.client.get("/api/v1/projects/messages/open")
    assert page.status_code != 401
    for method, path in (
        ("POST", "/api/v1/projects/messages/open"),
        ("GET", "/api/v1/projects/messages/open/more"),
        ("GET", "/api/v1/projects/messages"),
    ):
        assert server.client.request(method, path).status_code == 401


def test_the_address_that_people_type(server: Server) -> None:
    assert server.security.identity.server_address() == ADDRESS


def test_a_program_with_a_key_of_its_own_is_named_in_the_log(server: Server) -> None:
    identity, audit = server.security.identity, server.security.audit
    before = identity.current()
    with identity.acting_as(SCRIPT):
        audit.record("sources.file_uploaded", "source", "s-1")
        with who.reaching(EVERYWHERE):
            assert identity.current() == SCRIPT
    assert identity.current() == before
    assert audit.search().entries[0].actor == SCRIPT


def test_a_program_may_do_no_more_than_whoever_is_acting(server: Server) -> None:
    identity = server.security.identity
    ben = who.Caller(
        actor=Actor(kind=ActorKind.USER, name="Ben", id="ben"),
        session_id="s",
        grants=(Grant(Role.BUILDER, EVERY_PROJECT),),
        ends_at=None,
    )
    with who.acting(ben), identity.acting_as(SCRIPT):
        assert not identity.can(Right.APPROVE)
        job = job_caller.read()
        with who.acting(ben):
            assert identity.current().name == "Ben", "another request is another actor"
    with job_caller.act_as(job):
        assert identity.current() == SCRIPT and not identity.can(Right.APPROVE)


def test_which_people_and_groups_the_login_service_knows(office: Office) -> None:
    identity = office.server.security.identity
    directory = identity.login_directory()
    assert directory
    office.give("claims-team", "viewer")
    office.server.sign_in(office.provider, "ben-2")
    asked = ["Ana@Example.com", "ben@example.com", "nobody@example.com", "nx-owners", "no-group"]
    assert directory.find(asked) == {
        "Ana@Example.com": "Ana Diaz", "ben@example.com": "Ben Osei", "nx-owners": "nx-owners",
    }  # fmt: skip
    assert [it.login for it in directory.groups()] == ["claims-team", "nx-admins", "nx-owners"]
    sender = Sender(office.server, office.provider, office.ana)
    ben = sender.entra_adds("ben-2", "Ben Osei")
    sender.entra_adds("kim-5", "Kim Roe")
    asked = ["ben@example.com", "kim@example.com"]
    found = directory.find(asked)
    assert found["kim@example.com"] == "Kim Roe", "in the list, and never signed in"
    sender.entra_switches(ben, on=False)
    assert directory.find(asked) == {"kim@example.com": "Kim Roe"}


def test_without_a_login_service_there_is_no_directory(server: Server) -> None:
    assert server.security.identity.login_directory() is None
