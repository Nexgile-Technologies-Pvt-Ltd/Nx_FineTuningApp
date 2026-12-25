"""People and groups from the login service: #195, ADM-8.

The messages have the form that Microsoft and Okta describe in their guides for SCIM. They were not
recorded from a real tenant, because the project has none:
https://learn.microsoft.com/en-us/entra/identity/app-provisioning/use-scim-to-provision-users-and-groups
https://developer.okta.com/docs/api/openapi/okta-scim/guides/scim-20/
All people and companies in here are made up.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nx_engine.core import db
from nx_engine.modules.security.identity.routes import SCIM_PLACE as PLACE
from nx_engine.modules.security.identity.scim import messages
from nx_engine.modules.security.tests.team_server import ADDRESS, CLAIMS
from nx_engine.modules.security.tests.test_identity import SETUP_CODE, Server, _internet, server

__all__ = ["_internet", "server"]

ENTERPRISE = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"


class Sender:
    """A login service that sends its people and groups."""

    def __init__(self, server: Server, provider: str, admin: str = SETUP_CODE) -> None:
        self.server = server
        self.provider = provider
        answer = server.call("POST", f"/identity/providers/{provider}/people-list/token", admin)
        assert answer.status_code == 201, answer.text
        made = answer.json()
        self.token = str(made["token"])
        self.place = str(made["address"])

    def ask(self, method: str, path: str, body: Any = None, status: int = 200, **more: Any) -> Any:
        headers = {
            "authorization": f"Bearer {self.token}",
            "content-type": "application/scim+json; charset=utf-8",
        } | more.pop("headers", {})
        content = json.dumps(body) if body is not None else None
        answer = self.server.client.request(
            method, f"{PLACE}{path}", content=content, headers=headers, **more
        )
        assert answer.status_code == status, answer.text
        if not answer.content:
            return None
        assert answer.headers["content-type"] == "application/scim+json"
        return answer.json()

    def patch(self, path: str, *operations: dict[str, Any], status: int = 200) -> Any:
        body = {"schemas": [messages.PATCH], "Operations": list(operations)}
        return self.ask("PATCH", path, body, status)

    def decide(self, decides: bool = True) -> Any:
        opened = self.server.security.identity.options.setup_is_open()
        token = SETUP_CODE if opened else self.server.sign_in(self.provider, "ana-1")
        return self.server.call(
            "PUT", f"/identity/providers/{self.provider}/people-list", token,
            json={"decides": decides},
        )  # fmt: skip

    def decides(self, decides: bool = True) -> None:
        answer = self.decide(decides)
        assert answer.status_code == 204, answer.text

    # -- in the words of Microsoft Entra ID ------------------------------------------- #

    def entra_adds(self, subject: str, name: str = "Ana Diaz") -> str:
        given, family = name.split(" ")
        mail = f"{given.lower()}@example.com"
        found = self.ask("GET", "/Users", params={"filter": f'userName eq "{mail}"'})
        assert (found["totalResults"], found["Resources"]) == (0, [])
        made = self.ask(
            "POST",
            "/Users",
            {
                "schemas": [messages.USER, ENTERPRISE],
                "externalId": subject,
                "userName": mail,
                "active": True,
                "emails": [{"primary": True, "type": "work", "value": mail}],
                "meta": {"resourceType": "User"},
                "name": {"formatted": name, "familyName": family, "givenName": given},
                "roles": [],
            },
            201,
        )
        return str(made["id"])

    def entra_adds_group(self, name: str, *members: str) -> str:
        params = {"excludedAttributes": "members", "filter": f'displayName eq "{name}"'}
        assert self.ask("GET", "/Groups", params=params)["totalResults"] == 0
        body = {
            "schemas": [
                messages.GROUP,
                "http://schemas.microsoft.com/2006/11/ResourceManagement/ADSCIM/2.0/Group",
            ],
            "externalId": f"id-of-{name}",
            "displayName": name,
            "meta": {"resourceType": "Group"},
        }
        group = str(self.ask("POST", "/Groups", body, 201)["id"])
        for member in members:
            self.entra_changes_members(group, "Add", member)
        return group

    def entra_changes_members(self, group: str, op: str, *members: str) -> None:
        value = [{"$ref": None, "value": it} for it in members]
        self.patch(f"/Groups/{group}", {"op": op, "path": "members", "value": value}, status=204)

    def entra_switches(self, person: str, on: bool) -> None:
        # Without a flag in the address of the tenant, Entra sends the text "False".
        self.patch(f"/Users/{person}", {"op": "Replace", "path": "active", "value": str(on)})

    def members(self, group: str) -> list[str]:
        return [it["value"] for it in self.ask("GET", f"/Groups/{group}")["members"]]


@pytest.fixture
def provider(server: Server) -> str:
    """Ana is an admin and Ben a builder, by the groups that the login itself sends."""
    provider = server.add_oidc()
    server.give(provider, "nx-admins", "admin")
    server.give(provider, "claims-builders", "builder", CLAIMS)
    server.oidc.add("ana-1", name="Ana Diaz", email="ana@example.com", groups=["nx-admins"])
    server.oidc.add("ben-2", name="Ben Osei", email="ben@example.com", groups=["claims-builders"])
    return provider


@pytest.fixture
def sender(server: Server, provider: str) -> Sender:
    return Sender(server, provider)


def may_work(server: Server, token: str) -> bool:
    answer = server.call("GET", "/session", token)
    assert answer.status_code in (200, 401)
    return bool(answer.status_code == 200)


def refusal(server: Server, provider: str, subject: str) -> str:
    """Try to sign in, and return the reason in the activity log."""
    url, _ = server.begin(provider)
    assert server.bring_back(server.oidc.sign_in(url, subject)).status_code == 403
    return str(server.refusals()[-1])


# -- acceptance criterion: somebody who is removed loses access within 5 minutes ------------- #


@pytest.mark.parametrize("decides", [False, True])
@pytest.mark.parametrize("how", ["switched off", "deleted"])
def test_whoever_is_removed_at_the_login_service_is_out_at_once(
    server: Server, provider: str, sender: Sender, how: str, decides: bool
) -> None:
    ana, ben = sender.entra_adds("ana-1"), sender.entra_adds("ben-2", "Ben Osei")
    sender.entra_adds_group("nx-admins", ana)
    sender.entra_adds_group("claims-builders", ben)
    of_ana, of_ben = server.sign_in(provider, "ana-1"), server.sign_in(provider, "ben-2")
    sender.decides(decides)
    assert may_work(server, of_ben)
    if how == "deleted":
        sender.ask("DELETE", f"/Users/{ben}", status=204)
    else:
        sender.entra_switches(ben, False)
    # Not "within 5 minutes" but with the next request after the message. When the login service
    # sends the message is up to it (docs/sign-in.md).
    assert not may_work(server, of_ben)
    assert may_work(server, of_ana)
    assert [it.details["session_count"] for it in server.log("security.person_shut_out")] == [1]
    if how == "switched off":
        assert refusal(server, provider, "ben-2") == "switched_off"
    elif decides:
        assert refusal(server, provider, "ben-2") == "not_in_list"


def test_a_sign_in_that_is_on_its_way_ends_too(
    server: Server, provider: str, sender: Sender
) -> None:
    ben = sender.entra_adds("ben-2", "Ben Osei")
    url, verifier = server.begin(provider)
    answer = server.bring_back(server.oidc.sign_in(url, "ben-2"))
    sender.ask("DELETE", f"/Users/{ben}", status=204)
    refused = server.exchange(answer, verifier)
    assert (refused.status_code, refused.json()["code"]) == (403, "security.sign_in_refused")


def test_somebody_who_loses_a_group_loses_its_role(
    server: Server, provider: str, sender: Sender
) -> None:
    ana, ben = sender.entra_adds("ana-1"), sender.entra_adds("ben-2", "Ben Osei")
    admins = sender.entra_adds_group("nx-admins", ana, ben)
    server.sign_in(provider, "ana-1")
    sender.decides()
    # The login still says "claims-builders". The list says "nx-admins", and the list decides.
    of_ben = server.sign_in(provider, "ben-2")
    assert server.call("GET", "/identity", of_ben).status_code == 200
    sender.entra_changes_members(admins, "Remove", ben)
    assert not may_work(server, of_ben)
    assert refusal(server, provider, "ben-2") == "no_role"


# -- corner case: somebody comes back --------------------------------------------------------- #


@pytest.mark.parametrize("decides", [False, True])
def test_whoever_comes_back_does_not_get_the_old_rights_by_themselves(
    server: Server, provider: str, sender: Sender, decides: bool
) -> None:
    ana, ben = sender.entra_adds("ana-1"), sender.entra_adds("ben-2", "Ben Osei")
    sender.entra_adds_group("nx-admins", ana, ben)
    of_ana = server.sign_in(provider, "ana-1")
    sender.decides(decides)
    sender.entra_switches(ben, False)
    place = f"/identity/providers/{provider}/people-list/people/{ben}/access"
    refused = server.call("POST", place, of_ana)
    assert refused.status_code == 404, "the login service has not switched Ben on again"
    sender.entra_switches(ben, True)
    assert refusal(server, provider, "ben-2") == "was_away"
    assert server.call("POST", place, of_ana).status_code == 204
    of_ben = server.sign_in(provider, "ben-2")
    assert may_work(server, of_ben)
    [given_back] = server.log("security.access_given_back")
    assert given_back.actor.name == "Ana Diaz"


def test_somebody_who_was_never_on_is_not_somebody_who_was_away(
    server: Server, provider: str, sender: Sender
) -> None:
    body = {"userName": "ben@example.com", "externalId": "ben-2", "active": False}
    ben = sender.ask("POST", "/Users", body, 201)["id"]
    assert refusal(server, provider, "ben-2") == "switched_off"
    sender.entra_switches(ben, True)
    assert may_work(server, server.sign_in(provider, "ben-2"))


def test_deleted_and_added_again_has_no_groups(
    server: Server, provider: str, sender: Sender
) -> None:
    ana, ben = sender.entra_adds("ana-1"), sender.entra_adds("ben-2", "Ben Osei")
    group = sender.entra_adds_group("nx-admins", ana, ben)
    server.sign_in(provider, "ana-1")
    sender.decides()
    sender.ask("DELETE", f"/Users/{ben}", status=204)
    assert sender.members(group) == [ana]
    sender.entra_adds("ben-2", "Ben Osei")
    assert refusal(server, provider, "ben-2") == "no_role"


# -- corner case: a large group --------------------------------------------------------------------- #


def add_people(server: Server, provider: str, count: int) -> Sequence[str]:
    """Straight into the database, because this is not what the test is about."""
    ids = [f"01900000-0000-7000-9000-{number:012d}" for number in range(count)]
    now = server.security.identity.now()
    with db.current().session() as session:
        session.execute(
            sa.text(
                "INSERT INTO security_synced_people (id, provider_id, user_name_key, data, active,"
                " paused, version, created_at, changed_at) VALUES (:id, :provider, :name, :data,"
                " :yes, :no, 1, :now, :now)"
            ).bindparams(sa.bindparam("now", type_=_time_type())),
            [
                {
                    "id": it, "provider": provider, "name": f"person{number}@example.com",
                    "data": json.dumps({"userName": f"person{number}@example.com"}),
                    "yes": True, "no": False, "now": now,
                }
                for number, it in enumerate(ids)
            ],
        )  # fmt: skip
    return ids


def _time_type() -> Any:
    from nx_engine.modules.security.models import SyncedPersonRow

    return SyncedPersonRow.__table__.c.created_at.type


def test_a_group_with_10000_people_comes_in_parts_and_can_go_on_after_a_break(
    server: Server, provider: str, sender: Sender
) -> None:
    people = add_people(server, provider, 10_000)
    group = sender.entra_adds_group("everybody")
    parts = [people[start : start + 500] for start in range(0, len(people), 500)]
    for part in parts[:12]:
        sender.entra_changes_members(group, "Add", *part)
    # Here the connection broke. The login service begins again, two parts before the break.
    for part in parts[10:]:
        sender.entra_changes_members(group, "Add", *part)
    assert sender.members(group) == people
    entries = server.log("security.synced_group_changed")
    assert [it.details["added"] for it in entries] == [500] * 20, "what is there is not added again"
    # Okta can send all of them at once.
    value = [{"value": it, "display": it} for it in people[1:]]
    sender.patch(
        f"/Groups/{group}", {"op": "replace", "path": "members", "value": value}, status=204
    )
    assert sender.members(group) == people[1:]


# -- corner case: twice, or in the wrong order ------------------------------------------------------- #


def test_messages_that_come_twice_or_in_the_wrong_order(
    server: Server, provider: str, sender: Sender
) -> None:
    ana = sender.entra_adds("ana-1")
    group = sender.entra_adds_group("nx-admins")
    # The members come before the person: the message is refused as a whole, and sent again later.
    both = [{"value": ana}, {"value": "not-here-yet"}]
    answer = sender.patch(
        f"/Groups/{group}", {"op": "Add", "path": "members", "value": both}, status=400
    )
    assert answer["scimType"] == "invalidValue"
    assert sender.members(group) == []
    for _ in range(3):
        sender.entra_changes_members(group, "Add", ana)
    assert sender.members(group) == [ana]
    for _ in range(3):
        sender.entra_changes_members(group, "Remove", ana)
    assert sender.members(group) == []
    # Somebody who is there cannot be added again, and the login service then finds them.
    again = {"userName": "ANA@example.com", "externalId": "ana-1"}
    assert sender.ask("POST", "/Users", again, 409)["scimType"] == "uniqueness"
    found = sender.ask("GET", "/Users", params={"filter": 'userName eq "ANA@example.com"'})
    assert [it["id"] for it in found["Resources"]] == [ana]
    body = {"displayName": "NX-Admins"}
    assert sender.ask("POST", "/Groups", body, 409)["scimType"] == "uniqueness"
    # Removed twice: the second time there is nothing left, which is what the sender wants.
    sender.ask("DELETE", f"/Users/{ana}", status=204)
    sender.ask("DELETE", f"/Users/{ana}", status=404)
    sender.patch(f"/Users/{ana}", {"op": "Replace", "path": "active", "value": True}, status=404)
    before = len(server.log("security.synced_group_changed"))
    sender.patch(f"/Groups/{group}", {"op": "Replace", "path": "displayName", "value": "nx-admins"},
                 status=204)  # fmt: skip
    assert len(server.log("security.synced_group_changed")) == before, "nothing changed"


def test_an_old_version_does_not_overwrite_a_new_one(server: Server, sender: Sender) -> None:
    ana = sender.entra_adds("ana-1")
    old = sender.ask("GET", f"/Users/{ana}")["meta"]["version"]
    sender.entra_switches(ana, False)
    body = {"userName": "ana@example.com", "active": True}
    sender.ask("PUT", f"/Users/{ana}", body, 412, headers={"if-match": old})
    new = sender.ask("GET", f"/Users/{ana}")
    assert new["active"] is False
    sender.ask("PUT", f"/Users/{ana}", body, headers={"if-match": new["meta"]["version"]})


# -- the messages of two login services -------------------------------------------------------------------- #


def test_changes_from_entra(sender: Sender) -> None:
    ana = sender.entra_adds("ana-1")
    changed = sender.patch(
        f"/Users/{ana}",
        {"op": "Replace", "path": 'emails[type eq "work"].value', "value": "ana.r@example.com"},
        {"op": "Replace", "path": "name.familyName", "value": "Ruiz"},
        {"op": "Add", "path": f"{ENTERPRISE}:department", "value": "Claims"},
    )
    assert changed["emails"] == [{"value": "ana.r@example.com", "type": "work", "primary": True}]
    assert changed["name"]["familyName"] == "Ruiz"
    assert "Claims" not in json.dumps(changed)
    changed = sender.patch(
        f"/Users/{ana}",
        {
            "op": "replace",
            "value": {
                "displayName": "Ana Ruiz",
                "name.givenName": "Anna",
                f"{ENTERPRISE}:employeeNumber": "701984",
                "active": "False",
            },
        },
    )
    assert (changed["displayName"], changed["name"]["givenName"]) == ("Ana Ruiz", "Anna")
    assert changed["active"] is False
    changed = sender.patch(f"/Users/{ana}", {"op": "Remove", "path": "displayName"})
    assert "displayName" not in changed


def test_messages_from_okta(server: Server, provider: str, sender: Sender) -> None:
    params: dict[str, Any] = {"filter": 'userName eq "ben@example.com"', "startIndex": 1}
    assert sender.ask("GET", "/Users", params=params | {"count": 100})["totalResults"] == 0
    whole = {
        "schemas": [messages.USER],
        "userName": "ben@example.com",
        "name": {"givenName": "Ben", "familyName": "Osei"},
        "emails": [{"primary": True, "value": "ben@example.com", "type": "work"}],
        "displayName": "Ben Osei",
        "locale": "en-US",
        "externalId": "ben-2",
        "groups": [],
        "password": "made-up-1mz050nq",
        "active": True,
    }
    ben = sender.ask("POST", "/Users", whole, 201)
    assert ben["meta"]["location"] == f"{ADDRESS}{PLACE}/Users/{ben['id']}"
    ana = sender.ask(
        "POST", "/Users", whole | {"userName": "ana@example.com", "externalId": "a"}, 201
    )
    with db.current().read_session() as session:
        kept = str(session.execute(sa.text("SELECT * FROM security_synced_people")).all())
    assert "Osei" in kept
    assert "made-up-1mz050nq" not in kept, "a password is never kept"
    renamed = sender.ask(
        "PUT", f"/Users/{ben['id']}", whole | {"id": ben["id"], "displayName": "B."}
    )
    assert renamed["displayName"] == "B."

    body = {"schemas": [messages.GROUP], "displayName": "claims-builders", "members": []}
    group = sender.ask("POST", "/Groups", body, 201)["id"]
    place = f"/Groups/{group}"
    sender.patch(
        place,
        {"op": "remove", "path": f'members[value eq "{ana["id"]}"]'},
        {"op": "add", "path": "members", "value": [{"value": ben["id"], "display": "ben@…"}]},
        status=204,
    )
    assert sender.members(group) == [ben["id"]]
    sender.patch(
        place, {"op": "replace", "value": {"id": group, "displayName": "Claims team"}}, status=204
    )
    listed = sender.ask("GET", "/Groups", params={"startIndex": 1, "count": 100})
    assert [it["displayName"] for it in listed["Resources"]] == ["Claims team"]
    members = [{"value": ana["id"], "display": "ana@…"}]
    changed = sender.ask("PUT", place, body | {"id": group, "members": members})
    assert [it["value"] for it in changed["members"]] == [ana["id"]]
    assert changed["displayName"] == "claims-builders"

    of_ben = server.sign_in(provider, "ben-2")
    sender.patch(f"/Users/{ben['id']}", {"op": "replace", "value": {"active": False}})
    assert not may_work(server, of_ben)
    sender.ask("DELETE", place, status=204)
    sender.ask("GET", place, status=404)


def test_pages(sender: Sender) -> None:
    for number in range(5):
        sender.ask("POST", "/Users", {"userName": f"person{number}@example.com"}, 201)
    seen = []
    for start in (1, 3, 5, 7):
        page = sender.ask("GET", "/Users", params={"startIndex": start, "count": 2})
        assert (page["totalResults"], page["startIndex"]) == (5, start)
        assert page["itemsPerPage"] == len(page["Resources"])
        seen += [it["userName"] for it in page["Resources"]]
    assert sorted(seen) == [f"person{number}@example.com" for number in range(5)]
    assert sender.ask("GET", "/Users", params={"count": 0})["Resources"] == []
    some = sender.ask("GET", "/Users", params={"attributes": "userName", "count": 1})
    assert set(some["Resources"][0]) == {"schemas", "id", "userName"}


def test_the_server_describes_itself(sender: Sender) -> None:
    abilities = sender.ask("GET", "/ServiceProviderConfig")
    assert (abilities["patch"]["supported"], abilities["bulk"]["supported"]) == (True, False)
    assert [it["id"] for it in sender.ask("GET", "/ResourceTypes")["Resources"]] == [
        "User",
        "Group",
    ]
    assert sender.ask("GET", "/ResourceTypes/Group")["endpoint"] == "/Groups"
    kept = {it["id"] for it in sender.ask("GET", "/Schemas")["Resources"]}
    assert kept == {messages.USER, messages.GROUP}
    assert sender.ask("GET", f"/Schemas/{messages.USER}")["name"] == "User"
    sender.ask("GET", "/Schemas/urn:made-up", status=404)


# -- messages that make no sense ------------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("operation", "kind"),
    [
        ({"op": "destroy", "path": "active"}, "invalidSyntax"),
        ({"op": "remove"}, "noTarget"),
        ({"op": "remove", "path": "userName"}, "mutability"),
        ({"op": "replace", "path": "active", "value": "perhaps"}, "invalidValue"),
        ({"op": "replace", "path": "active", "value": None}, "mutability"),
        ({"op": "replace", "path": "userName", "value": ["a"]}, "invalidValue"),
        ({"op": "replace", "path": "userName", "value": "x" * 301}, "invalidValue"),
        ({"op": "replace", "path": "emails[type gt 3].value", "value": "a"}, "invalidFilter"),
        ({"op": "replace", "path": "a b", "value": "a"}, "invalidPath"),
        ({"op": "replace", "value": "active"}, "invalidSyntax"),
    ],
)
def test_a_change_that_makes_no_sense_changes_nothing(
    sender: Sender, operation: dict[str, Any], kind: str
) -> None:
    ana = sender.entra_adds("ana-1")
    before = sender.ask("GET", f"/Users/{ana}")
    good = {"op": "replace", "path": "displayName", "value": "Somebody else"}
    answer = sender.patch(f"/Users/{ana}", good, operation, status=400)
    assert (answer["schemas"], answer["status"]) == ([messages.ERROR], "400")
    assert answer["scimType"] == kind
    assert sender.ask("GET", f"/Users/{ana}") == before


@pytest.mark.parametrize(
    "where",
    [
        'userName sw "a"',
        'userName eq "a" or userName eq "b"',
        "userName",
        'secret eq "a"',
        'eq "a"',
    ],
)
def test_a_filter_that_nobody_uses_is_refused(sender: Sender, where: str) -> None:
    answer = sender.ask("GET", "/Users", params={"filter": where}, status=400)
    assert answer["scimType"] == "invalidFilter"


def test_a_filter_with_quotes_and_several_terms(sender: Sender) -> None:
    name = 'o"brien\\ @example.com'
    ana = sender.ask("POST", "/Users", {"userName": name, "externalId": "x"}, 201)["id"]
    where = 'userName eq "O\\"Brien\\\\ @example.com" and externalId eq "x" and active eq true'
    found = sender.ask("GET", "/Users", params={"filter": where})
    assert [it["id"] for it in found["Resources"]] == [ana]


def test_a_message_that_is_no_message(sender: Sender) -> None:
    for content in (b"", b"[]", b"{", b'"text"', b"\xff"):
        answer = sender.server.client.post(
            f"{PLACE}/Users", content=content, headers={"authorization": f"Bearer {sender.token}"}
        )
        assert (answer.status_code, answer.json()["scimType"]) == (400, "invalidSyntax")
    long = {"userName": "a", "displayName": "x" * (5 * 1024 * 1024)}
    sender.ask("POST", "/Users", long, 413)


# -- the token ----------------------------------------------------------------------------------------------- #


def test_the_token_opens_only_the_list_of_its_own_login_service(
    server: Server, provider: str, sender: Sender
) -> None:
    for path in ("/session", "/identity", "/console", "/my-rights"):
        answer = server.call("GET", path, sender.token)
        assert (answer.status_code, answer.json()["code"]) == (
            403,
            "security.sync_token_not_allowed",
        )
    ana = sender.entra_adds("ana-1")
    other = Sender(server, server.add_saml())
    assert other.ask("GET", "/Users")["totalResults"] == 0
    other.ask("GET", f"/Users/{ana}", status=404)
    other.ask("DELETE", f"/Users/{ana}", status=404)
    group = other.entra_adds_group("nx-admins")
    other.patch(f"/Groups/{group}", {"op": "Add", "path": "members", "value": [{"value": ana}]},
                status=400)  # fmt: skip


def test_nobody_else_gets_to_the_list(server: Server, provider: str, sender: Sender) -> None:
    for who in ("setup", "ana-1"):
        token = SETUP_CODE if who == "setup" else server.sign_in(provider, who)
        answer = server.client.get(f"{PLACE}/Users", headers={"authorization": f"Bearer {token}"})
        assert (answer.status_code, answer.json()["schemas"]) == (403, [messages.ERROR])
    answer = server.client.get(f"{PLACE}/Users", headers={"authorization": "Bearer nxsync_made-up"})
    assert (answer.status_code, answer.json()["status"]) == (401, "401")


def test_a_new_token_ends_the_old_one(server: Server, provider: str, sender: Sender) -> None:
    ana = sender.entra_adds("ana-1")
    new = Sender(server, provider)
    sender.ask("GET", "/Users", status=401)
    assert new.ask("GET", f"/Users/{ana}")["userName"] == "ana@example.com"
    with db.current().read_session() as session:
        kept = str(session.execute(sa.text("SELECT * FROM security_syncs")).all())
    assert new.token not in kept
    server.set_up("DELETE", f"/identity/providers/{provider}/people-list")
    new.ask("GET", "/Users", status=401)
    with db.current().read_session() as session:
        for table in ("people", "groups", "members"):
            count = session.scalar(sa.text(f"SELECT count(*) FROM security_synced_{table}"))
            assert count == 0


def test_the_list_goes_with_its_login_service(server: Server, provider: str) -> None:
    second = server.add_saml()
    sender = Sender(server, second)
    sender.entra_adds_group("nx-admins", sender.entra_adds("ana-1"))
    server.set_up("DELETE", f"/identity/providers/{second}")
    sender.ask("GET", "/Users", status=401)
    with db.current().read_session() as session:
        assert session.scalar(sa.text("SELECT count(*) FROM security_synced_members")) == 0


# -- the list decides ------------------------------------------------------------------------------------------ #


def test_the_list_cannot_lock_out_every_admin(
    server: Server, provider: str, sender: Sender
) -> None:
    def refused() -> bool:
        answer = sender.decide()
        code = "security.sync_admin_required"
        return bool(answer.status_code == 403) and answer.json()["code"] == code

    assert refused(), "the list is empty"
    # The list has other IDs than the login. That is the usual mistake, and it would lock out all.
    ana = sender.ask("POST", "/Users", {"userName": "ana", "externalId": "adiaz"}, 201)["id"]
    sender.entra_adds_group("nx-admins", ana)
    server.sign_in(provider, "ana-1")
    assert refused(), "nobody could be found by the ID of the login"
    sender.patch(f"/Users/{ana}", {"op": "Replace", "path": "externalId", "value": "ana-1"})
    sender.decides()
    assert may_work(server, server.sign_in(provider, "ana-1"))


def test_a_mail_address_makes_nobody_somebody_else(
    server: Server, provider: str, sender: Sender
) -> None:
    """In some login services people can change their own mail address."""
    sender.entra_adds_group("nx-admins", sender.entra_adds("ana-1"))
    server.sign_in(provider, "ana-1")
    sender.decides()
    server.oidc.add("eve-3", name="Eve", email="ana@example.com", groups=["nx-admins"])
    assert refusal(server, provider, "eve-3") == "not_in_list"
    # The sign for Kelvin looks like a K, and turns into a small k.
    sender.ask("POST", "/Users", {"userName": "kim@example.com"}, 201)
    for name in ("KIM@example.com", "\u212aim@example.com"):
        server.oidc.add(name, name="Kim", email="kim@example.com", groups=["nx-admins"])
    assert refusal(server, provider, "KIM@example.com") == "no_role", "this is Kim, without a group"
    assert refusal(server, provider, "\u212aim@example.com") == "not_in_list"


def test_a_rule_can_name_the_id_of_a_group(server: Server, provider: str, sender: Sender) -> None:
    server.give(provider, "id-of-All approvers", "approver")
    ana, ben = sender.entra_adds("ana-1"), sender.entra_adds("ben-2", "Ben Osei")
    sender.entra_adds_group("nx-admins", ana)
    sender.entra_adds_group("All approvers", ben)
    server.sign_in(provider, "ana-1")
    sender.decides()
    of_ben = server.sign_in(provider, "ben-2")
    assert "approve" in server.call("GET", "/my-rights", of_ben).json()["everywhere"]


def test_the_admin_sees_when_the_login_service_last_wrote(
    server: Server, provider: str, sender: Sender
) -> None:
    def shown() -> Any:
        [found] = server.set_up("GET", "/identity")["providers"]
        return found["people_list"]

    assert shown()["heard_at"] is None
    sender.entra_adds_group("nx-admins", sender.entra_adds("ana-1"))
    first = shown()
    assert (first["people"], first["groups"], first["decides"]) == (1, 1, False)
    server.late += timedelta(minutes=2)
    sender.ask("GET", "/Users")
    assert shown()["heard_at"] > first["heard_at"]
