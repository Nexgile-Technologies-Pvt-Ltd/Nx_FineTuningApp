"""Service accounts: programs that work on the team server without a person (#192, ADM-3)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nx_engine.contracts.security import (
    AuditCategory,
    AuditResult,
    OwnWorkError,
    Right,
)
from nx_engine.core import host
from nx_engine.modules.security.identity import job_caller, who
from nx_engine.modules.security.tests.test_custom_roles import Office, office, role, settings
from nx_engine.modules.security.tests.test_identity import _internet, server
from nx_engine.modules.security.tests.test_scim import Sender

__all__ = ["_internet", "office", "server", "settings"]

PLACE = "/service-accounts"


class Programs:
    """Ben is a Builder of Claims EU, and answers for a program there. Ana and Lea are admins."""

    def __init__(self, office: Office) -> None:
        self.office = office
        self.server = office.server
        office.give("claims-team", "builder", "Claims EU")
        self.ben = office.server.sign_in(office.provider, "ben-2")
        self.ids = {
            it["name"]: it["id"] for it in office.ask(office.ana, "GET", "/people")["people"]
        }
        self.claims = office.projects["Claims EU"]

    def at(self, days: float) -> str:
        return (datetime.now(UTC) + self.server.late + timedelta(days=days)).isoformat()

    def body(self, **changed: Any) -> dict[str, Any]:
        return {
            "name": "Night upload", "what_for": "Brings the claims of the day",
            "role": "builder", "ends_at": self.at(200), "owner_id": self.ids["Ben Osei"],
        } | changed  # fmt: skip

    def add(self, status: int = 201, by: str = "", **changed: Any) -> Any:
        body = {"project_id": self.claims} | self.body(**changed)
        return self.office.ask(by or self.office.lea, "POST", PLACE, body, status)

    def key(self, account: Any, days: float = 90, status: int = 201, by: str = "") -> Any:
        place = f"{PLACE}/{account['id']}/keys"
        return self.office.ask(by or self.ben, "POST", place, {"ends_at": self.at(days)}, status)

    def accounts(self, by: str = "") -> Any:
        return self.office.ask(by or self.office.lea, "GET", PLACE)["accounts"]

    def as_program(self, token: str, method: str, path: str, body: Any = None) -> Any:
        return self.server.client.request(
            method, f"/api/v1{path}", json=body, headers={"authorization": f"Bearer {token}"}
        )

    def works(self, token: str) -> bool:
        answer = self.as_program(token, "GET", f"/projects/{self.claims}")
        if answer.status_code == 401:
            assert answer.json()["code"] == "security.service_key_not_accepted"
            return False
        assert answer.status_code == 200, answer.text
        return True

    def refusals(self) -> list[object]:
        entries = self.server.log("security.service_key_refused")
        assert all(it.result is AuditResult.REFUSED for it in entries)
        return [it.details["reason_code"] for it in entries]


@pytest.fixture
def programs(office: Office) -> Programs:
    return Programs(office)


# -- acceptance criterion: a service account can never approve anything --------------------------- #


def test_a_program_works_only_in_its_project_and_with_its_role(programs: Programs) -> None:
    token = programs.key(programs.add())["token"]
    assert programs.works(token)
    cards = programs.office.projects["Cards"]
    identity = programs.server.security.identity
    with who.acting(identity.caller_with(token)):  # `test_separation.py` tests what this means
        assert identity.can(Right.BUILD, programs.claims)
        assert not identity.can(Right.LOOK, cards) and not identity.can(Right.LOOK)
    refused = programs.as_program(token, "GET", "/security/people")
    assert (refused.status_code, refused.json()["code"]) == (403, "security.right_required")
    mine = programs.as_program(token, "GET", "/security/my-rights").json()
    assert (mine["everywhere"], len(mine["projects"])) == ([], 1)
    assert set(mine["projects"][0]["rights"]) == {"look", "read_content", "build"}
    for path in ("/security/session", "/security/sessions"):
        assert programs.as_program(token, "GET", path).status_code == 401


@pytest.mark.parametrize("right", ["approve", "set_rules", "read_blind_test", "manage"])
def test_a_role_that_approves_or_manages_is_refused(programs: Programs, right: str) -> None:
    made = programs.office.make("Too much", "read_content", right)
    answer = programs.add(422, role=made["key"])
    assert answer["code"] == "security.service_account_not_valid"
    assert programs.accounts() == []


@pytest.mark.parametrize("name", ["approver", "admin"])
def test_the_roles_approver_and_admin_are_refused(programs: Programs, name: str) -> None:
    programs.add(422, role=name)


def test_a_role_that_gets_the_right_to_approve_later_still_approves_nothing(
    programs: Programs,
) -> None:
    made = programs.office.make("Uploads", "read_content", "build")
    token = programs.key(programs.add(role=made["key"], owner_id=programs.ids["Ana Diaz"]),
                         by=programs.office.ana)["token"]  # fmt: skip
    changed = role("Uploads", "read_content", "build", "review", "approve")
    place = f"/custom-roles/{made['id']}"
    programs.office.ask(programs.office.ana, "PUT", place, changed)
    caller = programs.server.security.identity.caller_with(token)
    with who.acting(caller):
        identity = programs.server.security.identity
        assert identity.can(Right.BUILD, programs.claims)
        assert not identity.can(Right.APPROVE, programs.claims)
        assert not identity.can(Right.REVIEW, programs.claims)
        said = job_caller.read()
    with job_caller.act_as(said, programs.claims):  # and the same in a job that it has started
        assert identity.can(Right.BUILD, programs.claims)
        assert not identity.can(Right.APPROVE, programs.claims)


def test_whoever_answers_for_a_program_does_not_approve_its_work(programs: Programs) -> None:
    account = programs.add()
    programs.key(account)
    programs.key(programs.add(name="Another", owner_id=programs.ids["Ana Diaz"]),
                 by=programs.office.ana)  # fmt: skip
    identity = programs.server.security.identity
    with who.acting(identity.sessions.find(programs.ben)), pytest.raises(OwnWorkError):
        identity.check_not_own_work([account["id"]])
    with who.acting(identity.sessions.find(programs.office.ana)):
        identity.check_not_own_work([account["id"]])


def test_what_a_program_does_is_in_the_log_under_its_own_name(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account)["token"]
    programs.as_program(token, "GET", "/security/people")
    entry = programs.server.log("security.request_refused")[-1]
    assert (entry.actor.kind, entry.actor.name) == ("agent", "Night upload")
    assert entry.actor.id == account["id"]


# -- acceptance criterion: an ended key is refused, and its use is logged ------------------------------- #


def test_an_ended_key_is_refused_and_logged(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account, days=10)["token"]
    assert programs.works(token)
    programs.server.late = timedelta(days=10, minutes=1)
    assert not programs.works(token)
    assert programs.refusals() == ["key_ended"]
    entry = programs.server.log("security.service_key_refused")[0]
    assert (entry.object_id, entry.project_id) == (account["id"], programs.claims)
    assert entry.actor.name == "Night upload" and entry.category is AuditCategory.SECURITY
    assert entry.details["ending"] == token[-4:] and token not in repr(entry)
    # A program that tries every second does not fill the log.
    for _ in range(5):
        assert not programs.works(token)
    assert len(programs.refusals()) == 1
    programs.server.late += timedelta(minutes=11)
    assert not programs.works(token)
    assert programs.refusals() == ["key_ended", "key_ended"]


def test_a_key_that_was_taken_back(programs: Programs) -> None:
    account = programs.add()
    first, second = programs.key(account), programs.key(account)
    place = f"{PLACE}/{account['id']}/keys/{first['key']['id']}"
    programs.office.ask(programs.ben, "DELETE", place, status=204)
    programs.office.ask(programs.ben, "DELETE", place, status=204)
    assert not programs.works(first["token"])
    assert programs.works(second["token"])
    assert programs.refusals() == ["taken_back"]
    assert len(programs.server.log("security.service_key_taken_back")) == 1


def test_an_account_that_has_ended(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account)["token"]
    programs.office.ask(programs.office.lea, "POST", f"{PLACE}/{account['id']}/end", status=204)
    assert not programs.works(token)
    assert programs.refusals() == ["account_ended"]
    shown = programs.accounts()[0]
    assert shown["has_ended"] and shown["name"] == "Night upload"
    programs.key(account, status=409)


def test_a_key_that_nobody_made(programs: Programs) -> None:
    assert not programs.works("nxsa_made-up")


def test_a_key_without_an_end_is_refused(programs: Programs) -> None:
    account = programs.add()
    place = f"{PLACE}/{account['id']}/keys"
    for body in ({}, {"ends_at": None}, {"ends_at": "never"}):
        programs.office.ask(programs.ben, "POST", place, body, 422)
    for days in (-1.0, 0.0, 201.0, 400.0):  # the account ends after 200 days
        programs.key(account, days=days, status=422)
    programs.add(422, name="Forever", ends_at=None)
    programs.add(422, name="Too long", ends_at=programs.at(400))
    assert programs.accounts()[0]["keys"] == []


# -- keys change without a break -------------------------------------------------------------------------------- #


def test_a_key_is_replaced_without_a_break(programs: Programs) -> None:
    account = programs.add()
    old = programs.key(account, days=90)
    place = f"{PLACE}/{account['id']}/keys/{old['key']['id']}/replace"
    body = {"ends_at": programs.at(180), "old_stops_in_days": 7}
    new = programs.office.ask(programs.ben, "POST", place, body, 201)
    assert programs.works(old["token"]) and programs.works(new["token"])
    programs.server.late = timedelta(days=6)
    assert programs.works(old["token"]) and programs.works(new["token"])
    programs.server.late = timedelta(days=8)
    assert not programs.works(old["token"])
    assert programs.works(new["token"])
    entry = programs.server.log("security.service_key_replaced")[0]
    assert entry.details["replaces"] == old["key"]["id"]
    body = {"ends_at": programs.at(100)}
    again = programs.server.call("POST", place, programs.server.sign_in(
        programs.office.provider, "ben-2"), json=body)  # fmt: skip
    assert again.status_code == 409


def test_a_replaced_key_never_works_longer_than_it_would_have(programs: Programs) -> None:
    account = programs.add()
    old = programs.key(account, days=2)
    place = f"{PLACE}/{account['id']}/keys/{old['key']['id']}/replace"
    programs.office.ask(
        programs.ben, "POST", place, {"ends_at": programs.at(90), "old_stops_in_days": 30}, 201
    )
    ends = {it["id"]: it["ends_at"] for it in programs.accounts()[0]["keys"]}
    assert ends[old["key"]["id"]] == old["key"]["ends_at"]


def test_a_program_has_five_keys_at_most(programs: Programs) -> None:
    account = programs.add()
    keys = [programs.key(account) for _ in range(5)]
    programs.key(account, status=409)
    place = f"{PLACE}/{account['id']}/keys/{keys[0]['key']['id']}"
    programs.office.ask(programs.ben, "DELETE", place, status=204)
    programs.key(account)


def test_the_app_keeps_no_key(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account)["token"]
    assert programs.works(token)
    assert token.startswith("nxsa_") and len(token) > 40
    assert token not in json.dumps(programs.accounts())
    secret = token.removeprefix("nxsa_").encode()
    for file in host.workspace().folder.rglob("*"):
        # SQLite's index of the `-wal` file has no text, and Windows keeps it locked.
        if file.is_file() and not file.name.endswith("-shm"):
            assert secret not in file.read_bytes(), file


# -- who may do what --------------------------------------------------------------------------------------------- #


def test_the_owner_makes_the_keys_and_an_admin_the_account(programs: Programs) -> None:
    office = programs.office
    programs.add(403, by=programs.ben)
    account = programs.add()
    assert [it["is_mine"] for it in programs.accounts(programs.ben)] == [True]
    assert [it["is_mine"] for it in programs.accounts(office.lea)] == [False]
    # Lea is an admin and cannot build, so she cannot get this right with a key.
    refused = programs.key(account, status=403, by=office.lea)
    assert "Ask the owner" in refused["next_step"]
    programs.key(account, by=office.ana)  # she is an admin and builds everywhere
    place = f"{PLACE}/{account['id']}"
    office.ask(programs.ben, "PUT", place, programs.body(name="Mine"), 403)
    office.ask(programs.ben, "POST", f"{place}/end", status=403)
    # Somebody else sees nothing of it.
    office.give("cards-team", "builder", "Cards")
    office.server.oidc.add("kim-5", name="Kim Roe", email="kim@example.com", groups=["cards-team"])
    kim = office.server.sign_in(office.provider, "kim-5")
    assert programs.accounts(kim) == []
    programs.key(account, status=404, by=kim)


def test_a_program_makes_no_keys(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account)["token"]
    place = f"/security{PLACE}"
    assert programs.as_program(token, "GET", place).json()["accounts"] == []
    answer = programs.as_program(token, "POST", f"{place}/{account['id']}/keys",
                                 {"ends_at": programs.at(9)})  # fmt: skip
    assert (answer.status_code, answer.json()["code"]) == (403, "security.person_required")


def test_a_change_counts_at_once(programs: Programs) -> None:
    account = programs.add()
    token = programs.key(account)["token"]
    place = f"{PLACE}/{account['id']}"
    programs.office.ask(programs.office.lea, "PUT", place, programs.body(role="viewer"))
    mine = programs.as_program(token, "GET", "/security/my-rights").json()
    assert mine["projects"][0]["rights"] == ["look"]
    programs.office.ask(
        programs.office.lea, "PUT", place, programs.body(ends_at=programs.at(-1)), 422
    )
    programs.add(422, name="night UPLOAD")
    programs.add(404, name="Elsewhere", project_id="01900000-0000-7000-8000-00000000000f")


def test_a_custom_role_that_a_program_has_is_not_removed(programs: Programs) -> None:
    made = programs.office.make("Uploads", "read_content", "build")
    account = programs.add(role=made["key"])
    place = f"/custom-roles/{made['id']}"
    refused = programs.office.ask(programs.office.ana, "DELETE", place, status=409)
    assert "Night upload" in refused["detail"]
    programs.office.ask(programs.office.lea, "POST", f"{PLACE}/{account['id']}/end", status=204)
    programs.office.ask(programs.office.ana, "DELETE", place, status=204)
    assert programs.accounts()[0]["role"] is None


# -- the list of accounts that nobody uses ---------------------------------------------------------------------------- #


def test_the_list_says_which_accounts_nobody_uses(programs: Programs) -> None:
    used, unused = programs.add(ends_at=programs.at(300)), programs.add(name="Old report")
    token = programs.key(used)["token"]
    programs.key(unused)
    assert programs.works(token)
    seen = {it["name"]: it for it in programs.accounts()}
    assert seen["Night upload"]["used_at"] and not seen["Old report"]["used_at"]
    assert not any(it["is_unused"] for it in seen.values())
    accounts = programs.server.security.identity.service_accounts
    later = datetime.now(UTC) + timedelta(days=31)
    programs.server.late = timedelta(days=20)
    assert programs.works(token)
    assert {it.name: it.is_unused(later) for it in accounts.all()} == {
        "Night upload": False, "Old report": True,
    }  # fmt: skip


def test_a_look_in_the_background_is_no_use(programs: Programs) -> None:
    token = programs.key(programs.add())["token"]
    programs.server.client.get(
        f"/api/v1/projects/{programs.claims}",
        headers={"authorization": f"Bearer {token}", "x-nx-background": "1"},
    )
    assert programs.accounts()[0]["used_at"] is None


# -- corner case: the owner leaves ------------------------------------------------------------------------------------- #


@pytest.fixture
def ben_leaves(programs: Programs) -> Callable[[], None]:
    sender = Sender(programs.server, programs.office.provider, programs.office.ana)
    listed = sender.entra_adds("ben-2", "Ben Osei")

    def leave() -> None:
        sender.entra_switches(listed, on=False)

    return leave


def test_the_owner_leaves(programs: Programs, ben_leaves: Callable[[], None]) -> None:
    accounts = programs.server.security.identity.service_accounts
    account = programs.add()
    token = programs.key(account)["token"]
    accounts.look_for_owners()
    assert programs.accounts()[0]["stops_at"] is None
    ben_leaves()
    accounts.look_for_owners()
    accounts.look_for_owners()
    assert len(programs.server.log("security.service_account_without_owner")) == 1
    assert programs.accounts()[0]["stops_at"], "the list asks for a new owner"
    assert programs.works(token), "the program goes on for now"
    programs.server.late = timedelta(days=13)
    assert programs.works(token)
    programs.server.late = timedelta(days=15)
    assert not programs.works(token)
    assert programs.refusals() == ["no_owner"]
    lea = programs.server.sign_in(programs.office.provider, "lea-4")
    ana = programs.ids["Ana Diaz"]
    place = f"{PLACE}/{account['id']}"
    programs.office.ask(lea, "PUT", place, programs.body(), 422)  # Ben again
    programs.office.ask(lea, "PUT", place, programs.body(owner_id=ana))
    accounts.look_for_owners()
    assert programs.works(token)
    assert programs.accounts(lea)[0]["stops_at"] is None


def test_an_owner_who_comes_back(programs: Programs) -> None:
    accounts = programs.server.security.identity.service_accounts
    token = programs.key(programs.add())["token"]
    # This login service sends no list, so nobody says that Ben has left.
    programs.server.late = timedelta(days=89)
    accounts.look_for_owners()
    assert accounts.all()[0].without_owner_since is None
    programs.server.late = timedelta(days=91)
    accounts.look_for_owners()
    assert accounts.all()[0].without_owner_since is not None
    programs.server.sign_in(programs.office.provider, "ben-2")
    accounts.look_for_owners()
    assert accounts.all()[0].without_owner_since is None
    assert not programs.works(token), "the key had 90 days"
    assert programs.refusals() == ["key_ended"]


def test_the_owner_goes_to_another_project(programs: Programs) -> None:
    accounts = programs.server.security.identity.service_accounts
    programs.add()
    programs.server.oidc.add(
        "ben-2", name="Ben Osei", email="ben@example.com", groups=["cards-team"]
    )
    programs.office.give("cards-team", "builder", "Cards")
    programs.server.sign_in(programs.office.provider, "ben-2")
    accounts.look_for_owners()
    assert accounts.all()[0].without_owner_since is not None


def test_an_owner_has_to_work_in_the_project(programs: Programs) -> None:
    cards = programs.office.projects["Cards"]
    programs.add(422, project_id=cards)
    programs.add(422, owner_id="01900000-0000-7000-8000-00000000000f")


# -- the project is deleted ------------------------------------------------------------------------------------------------ #


def test_the_accounts_go_with_the_project(programs: Programs) -> None:
    token = programs.key(programs.add())["token"]
    programs.server.security.identity.service_accounts.forget_project(programs.claims)
    assert programs.accounts() == []
    assert not programs.works(token)
    assert len(programs.server.log("security.service_account_ended")) == 1
