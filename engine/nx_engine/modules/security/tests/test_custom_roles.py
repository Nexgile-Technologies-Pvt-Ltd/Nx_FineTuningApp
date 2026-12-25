"""Custom roles, and "what may this person do, and why?": #195, ADM-8."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

import pytest

from nx_engine.contracts.security import OwnWorkError, Right
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity import job_caller, who
from nx_engine.modules.security.identity.roles import CustomRole, Grant
from nx_engine.modules.security.tests.test_identity import Server, _internet, server
from nx_engine.modules.security.tests.test_scim import Sender

__all__ = ["_internet", "server"]


@dataclass(slots=True)
class Office:
    """Ana is Admin, Builder and Approver. Lea is only Admin. Ben is in the group `claims-team`."""

    server: Server
    provider: str
    ana: str
    lea: str
    projects: Mapping[str, str]

    def ask(self, who: str, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        answer = self.server.call(method, path, who, json=body)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def make(self, title: str, *rights: str, status: int = 201, by: str = "", **limits: Any) -> Any:
        return self.ask(
            by or self.ana, "POST", "/custom-roles", role(title, *rights, **limits), status
        )

    def give(self, group: str, key: str, project: str | None = None, status: int = 201) -> Any:
        body = {"provider_id": self.provider, "group": group, "role": key}
        project_id = self.projects[project] if project else None
        return self.ask(
            self.ana, "POST", "/identity/role-rules", body | {"project_id": project_id}, status
        )

    def label(self, project: str, **labels: str) -> None:
        self.ask(self.ana, "PUT", f"/project-labels/{self.projects[project]}", labels, 204)

    def rights_of(self, token: str) -> dict[str, set[str]]:
        """By the name of the project. "every" is every project."""
        mine = self.ask(token, "GET", "/my-rights")
        names = {project_id: name for name, project_id in self.projects.items()}
        found = {names[it["project_id"]]: set(it["rights"]) for it in mine["projects"]}
        return found | ({"every": set(mine["everywhere"])} if mine["everywhere"] else {})


def role(title: str, *rights: str, **limits: Any) -> dict[str, Any]:
    empty: dict[str, Any] = {"business_units": [], "data_classes": [], "regions": []}
    return {"title": title, "rights": list(rights), **empty, **limits}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(
        settings,
        enable_modules=settings.enable_modules | {"projects"},
        disable_modules=settings.disable_modules - {"projects"},
    )


@pytest.fixture
def office(server: Server) -> Office:
    provider = server.add_oidc()
    for name in ("admin", "builder", "approver"):
        server.give(provider, "nx-owners", name)
    server.give(provider, "nx-admins", "admin")
    server.oidc.add("ana-1", name="Ana Diaz", email="ana@example.com", groups=["nx-owners"])
    server.oidc.add("lea-4", name="Lea Marin", email="lea@example.com", groups=["nx-admins"])
    server.oidc.add("ben-2", name="Ben Osei", email="ben@example.com", groups=["claims-team"])
    ana = server.sign_in(provider, "ana-1")
    projects = {}
    for name, unit in (("Claims EU", "Claims"), ("Claims US", "Claims"), ("Cards", "Payments")):
        answer = server.client.post(
            "/api/v1/projects",
            json={"name": name, "business_unit": unit, "owner_name": "Made up"},
            headers={"authorization": f"Bearer {ana}"},
        )
        assert answer.status_code == 201, answer.text
        projects[name] = answer.json()["id"]
    return Office(server, provider, ana, server.sign_in(provider, "lea-4"), projects)


# -- acceptance criterion: no more rights than whoever makes it ------------------------------------ #


def test_a_custom_role_cannot_have_more_rights_than_whoever_makes_it(office: Office) -> None:
    refused = office.make("Claims builder", "build", "approve", by=office.lea, status=403)
    assert refused["code"] == "security.right_required"
    assert "“Connect sources, prepare data, train and compare”" in refused["detail"]
    assert "“Approve datasets, models and routing”" in refused["detail"]
    assert office.ask(office.ana, "GET", "/custom-roles") == []
    # Lea can make a role from her own rights, and cannot slip others in afterwards.
    made = office.make("Budgets", "manage", by=office.lea)
    assert made["rights"] == ["look", "manage"], "without seeing a project nobody can manage it"
    place = f"/custom-roles/{made['id']}"
    office.ask(office.lea, "PUT", place, role("Budgets", "manage", "read_content"), 403)
    assert office.ask(office.ana, "GET", "/custom-roles")[0]["rights"] == ["look", "manage"]
    # Ana has all of them, each for every project.
    office.make("Claims builder", "build", "read_content")


def test_a_right_for_one_project_is_not_enough_to_make_a_role(office: Office) -> None:
    office.give("half", "admin")
    office.give("half", "builder", "Cards")
    office.server.oidc.add("max-5", name="Max", email="max@example.com", groups=["half"])
    of_max = office.server.sign_in(office.provider, "max-5")
    refused = office.make("Builder everywhere", "build", by=of_max, status=403)
    assert "for every project" in refused["detail"]


def test_only_admins_of_the_whole_server_make_roles(office: Office) -> None:
    office.give("claims-team", "builder")
    of_ben = office.server.sign_in(office.provider, "ben-2")
    for method, path, body in (
        ("GET", "/custom-roles", None),
        ("POST", "/custom-roles", role("Mine", "build")),
        ("GET", "/people", None),
        ("GET", "/project-labels", None),
    ):
        assert office.ask(of_ben, method, path, body, 403)["code"] == "security.right_required"


# -- acceptance criterion: nobody approves their own work ------------------------------------------- #


def test_nobody_approves_their_own_work_with_a_custom_role(office: Office) -> None:
    made = office.make("Does it all", "read_content", "build", "approve")
    office.give("claims-team", made["key"])
    token = office.server.sign_in(office.provider, "ben-2")
    identity = office.server.security.identity
    ben = identity.sessions.find(token)
    with who.acting(ben):
        assert identity.can(Right.BUILD, office.projects["Cards"])
        assert identity.can(Right.APPROVE, office.projects["Cards"])
        with pytest.raises(OwnWorkError):
            identity.check_not_own_work([ben.actor.id or ""])
        identity.check_not_own_work(["somebody-else"])
        said = job_caller.read()
    # The same in a job that Ben has started.
    with job_caller.act_as(said, office.projects["Cards"]):
        assert identity.can(Right.BUILD, office.projects["Cards"])
        assert not identity.can(Right.MANAGE, office.projects["Cards"])
        with pytest.raises(OwnWorkError):
            identity.check_not_own_work([ben.actor.id or ""])


def test_a_job_keeps_the_custom_role_of_whoever_started_it() -> None:
    made = CustomRole("r1", "Reader", frozenset({Right.LOOK, Right.READ_CONTENT}))
    grants = (Grant(made, "p1"),)
    said = json.loads(json.dumps(job_caller._said(made)))
    assert Grant(job_caller._role(said), "p1") == grants[0]


# -- limits ---------------------------------------------------------------------------------------------- #


def test_a_role_with_limits_covers_the_projects_that_fit(office: Office) -> None:
    made = office.make(
        "Builder of European claims", "build",
        business_units=["claims "], data_classes=["internal", "public"], regions=["EU"],
    )  # fmt: skip
    assert made["business_units"] == ["claims"]
    office.give("claims-team", made["key"])
    office.label("Claims EU", data_class="Internal", region="eu")
    office.label("Claims US", data_class="Internal", region="us")
    office.label("Cards", data_class="Internal", region="eu")
    of_ben = office.server.sign_in(office.provider, "ben-2")
    assert office.rights_of(of_ben) == {"Claims EU": {"look", "build"}}
    # A label that changes counts from the next request on.
    office.label("Claims US", data_class="public", region="EU")
    assert set(office.rights_of(of_ben)) == {"Claims EU", "Claims US"}
    # A project whose data nobody has labelled fits no limit, so the role does not cover it.
    office.label("Claims EU", region="eu")
    assert set(office.rights_of(of_ben)) == {"Claims US"}
    labels = {it["name"]: it for it in office.ask(office.ana, "GET", "/project-labels")}
    assert labels["Claims EU"]["data_class"] is None
    assert labels["Cards"]["business_unit"] == "Payments"


def test_limits_and_a_project_in_the_rule_count_both(office: Office) -> None:
    made = office.make("Claims", "build", business_units=["Claims"])
    office.give("claims-team", made["key"], "Claims US")
    of_ben = office.server.sign_in(office.provider, "ben-2")
    assert set(office.rights_of(of_ben)) == {"Claims US"}
    place = f"/custom-roles/{made['id']}"
    changed = role("Claims", "review", business_units=["Claims"])
    office.ask(office.ana, "PUT", place, changed)
    assert office.rights_of(of_ben) == {"Claims US": {"look", "review"}}
    # Now the role covers nothing, so Ben has no role any more.
    office.ask(office.ana, "PUT", place, role("Claims", "review", business_units=["Payments"]))
    office.ask(of_ben, "GET", "/my-rights", status=401)


def test_a_role_with_limits_never_reaches_what_all_projects_share(office: Office) -> None:
    made = office.make("Manager of claims", "manage", business_units=["Claims"])
    office.give("claims-team", made["key"])
    of_ben = office.server.sign_in(office.provider, "ben-2")
    refused = office.ask(of_ben, "GET", "/identity", status=403)
    assert "All projects share this." in refused["detail"]


# -- corner case: a role is removed while people have it --------------------------------------------------- #


def test_a_role_that_somebody_has_is_not_removed(office: Office) -> None:
    made = office.make("Reviewer", "review")
    rules = [office.give(group, made["key"])["id"] for group in ("claims-team", "cards-team")]
    rules.append(office.give("claims-team", made["key"], "Cards")["id"])
    place = f"/custom-roles/{made['id']}"
    refused = office.ask(office.ana, "DELETE", place, status=409)
    assert refused["code"] == "security.custom_role_in_use"
    assert "2 groups have the role “Reviewer”: “cards-team”, “claims-team”." in refused["detail"]
    for rule in rules:
        office.ask(office.ana, "DELETE", f"/identity/role-rules/{rule}", status=204)
    office.ask(office.ana, "DELETE", place, status=204)
    assert office.ask(office.ana, "GET", "/custom-roles") == []
    office.give("claims-team", made["key"], status=404)
    office.ask(office.ana, "DELETE", place, status=404)


def test_roles_that_make_no_sense(office: Office) -> None:
    office.make("Reviewer", "review")
    assert office.make(" reviewer ", "review", status=409)["code"].endswith("already_exists")
    assert office.make("ADMIN", "review", status=409)["code"].endswith("already_exists")
    assert office.make("Nothing", status=400)["code"] == "security.custom_role_not_valid"
    office.make("Made up", "fly", status=422)
    office.give("claims-team", "owner", status=422)


def test_each_change_is_in_the_activity_log(office: Office) -> None:
    made = office.make("Reviewer", "review", regions=["EU"])
    office.ask(office.ana, "PUT", f"/custom-roles/{made['id']}", role("Labeller", "review"))
    office.give("claims-team", made["key"])
    office.label("Cards", region="EU")
    [added] = office.server.log("security.custom_role_added")
    assert added.actor.name == "Ana Diaz"
    assert (added.details["title"], added.details["regions"]) == ("Reviewer", "EU")
    assert office.server.log("security.custom_role_changed")[0].details["title"] == "Labeller"
    assert office.server.log("security.role_rule_added")[-1].details["role"] == "Labeller"
    assert office.server.log("security.project_labelled")[0].details["region"] == "EU"


# -- what may this person do, and why? ------------------------------------------------------------------------ #


def test_the_answer_names_the_groups_and_the_roles(office: Office) -> None:
    made = office.make("Claims reviewer", "review", business_units=["Claims"])
    office.give("claims-team", made["key"])
    office.give("claims-team", "builder", "Cards")
    of_ben = office.server.sign_in(office.provider, "ben-2")
    found = office.ask(office.ana, "GET", "/people?search=OSEI")
    assert [it["name"] for it in found["people"]] == ["Ben Osei"]
    ben = found["people"][0]["id"]
    access = office.ask(office.ana, "GET", f"/people/{ben}/access")
    assert (access["refusal"], access["session_count"]) == (None, 1)
    assert access["groups"] == ["claims-team"]
    assert access["groups_at"] is not None, "they are from the last sign-in"
    reasons = {it["role_title"]: it for it in access["reasons"]}
    assert reasons["Claims reviewer"]["group"] == "claims-team"
    claims = {office.projects["Claims EU"], office.projects["Claims US"]}
    assert set(reasons["Claims reviewer"]["project_ids"]) == claims
    assert reasons["Builder"]["project_ids"] == [office.projects["Cards"]]
    # The answer is the same as what the door of the server decides.
    shown: dict[str, set[str]] = {}
    names = {project_id: name for name, project_id in office.projects.items()}
    for it in access["rights"]:
        for project_id in it["project_ids"]:
            shown.setdefault(names[project_id], set()).add(it["right"])
    assert shown == office.rights_of(of_ben)
    # Sign Ben out here.
    office.ask(office.ana, "DELETE", f"/people/{ben}/sessions", status=204)
    office.ask(of_ben, "GET", "/session", status=401)


def test_somebody_who_cannot_come_in(office: Office) -> None:
    office.give("claims-team", "builder")
    office.server.sign_in(office.provider, "ben-2")
    ben = office.ask(office.ana, "GET", "/people?search=ben")["people"][0]["id"]
    rule = office.ask(office.ana, "GET", "/identity")["role_rules"]
    [of_team] = [it["id"] for it in rule if it["group"] == "claims-team"]
    office.ask(office.ana, "DELETE", f"/identity/role-rules/{of_team}", status=204)
    access = office.ask(office.ana, "GET", f"/people/{ben}/access")
    assert (access["refusal"], access["reasons"]) == ("no_role", [])
    assert access["refusal_text"] == "None of their groups has a role on this server."
    assert not any(it["everywhere"] or it["project_ids"] for it in access["rights"])
    office.ask(office.ana, "GET", "/people/00000000-0000-7000-8000-000000000000/access", status=404)


def test_people_whom_the_login_service_sent(office: Office) -> None:
    sender = Sender(office.server, office.provider, office.ana)
    owner = sender.entra_adds("ana-1")
    ben, eve = sender.entra_adds("ben-2", "Ben Osei"), sender.entra_adds("eve-3", "Eve Lund")
    sender.entra_adds_group("nx-owners", owner)
    sender.entra_adds_group("0f3c-id", eve)
    office.give("id-of-0f3c-id", "viewer")
    sender.decides()
    people = {it["name"]: it for it in office.ask(office.ana, "GET", "/people")["people"]}
    assert list(people) == ["Ana Diaz", "Lea Marin", "Ben Osei", "Eve Lund"]
    assert people["Eve Lund"]["signed_in_at"] is None
    assert people["Ana Diaz"]["listed_id"] == owner
    # Eve has never signed in, and the answer is there all the same.
    access = office.ask(office.ana, "GET", f"/people/{eve}/access")
    assert (access["refusal"], access["groups"], access["groups_at"]) == (None, ["0f3c-id"], None)
    assert access["reasons"][0]["role_title"] == "Viewer"
    # Lea is not in the list, and the list decides.
    lea = office.ask(office.ana, "GET", f"/people/{people['Lea Marin']['id']}/access")
    assert lea["refusal"] == "not_in_list"
    # Ben was away. He waits until an admin says yes.
    sender.entra_switches(ben, False)
    assert office.ask(office.ana, "GET", f"/people/{ben}/access")["refusal"] == "switched_off"
    assert office.ask(office.ana, "GET", "/people")["waiting"] == []
    sender.entra_switches(ben, True)
    [waits] = office.ask(office.ana, "GET", "/people?search=nobody")["waiting"]
    assert (waits["name"], waits["listed_id"], waits["waits"]) == ("Ben Osei", ben, True)
    assert office.ask(office.ana, "GET", f"/people/{ben}/access")["refusal"] == "was_away"


def test_a_search_with_signs_that_mean_something_in_sql(office: Office) -> None:
    for text in ("%", "_", "\\", "'"):
        found = office.server.call("GET", "/people", office.ana, params={"search": text}).json()
        assert found["people"] == []
