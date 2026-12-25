"""Emergency access: #196, ADM-11. The people, groups and reasons are made up."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest

from nx_engine.contracts.security import AuditResult, EgressPurpose, OwnWorkError, Right
from nx_engine.modules.security.alerts.service import TRY_FOR
from nx_engine.modules.security.identity import job_caller, who
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.login_services import OTHER_KEY, _plain, make_certificate
from nx_engine.modules.security.tests.test_custom_roles import Office, office, settings
from nx_engine.modules.security.tests.test_identity import Server, _internet, server

__all__ = ["_internet", "office", "server", "settings"]

WHY = "The login service is down and claims wait"
CHAT = "https://chat.example.com/hooks/made-up-1234"


@pytest.fixture
def chat(server: Server, _internet: Internet) -> list[str]:
    """Every alert that arrived. The login service still answers at its own address."""
    said: list[str] = []
    others = _internet.respond

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host != "chat.example.com":
            return others(request)
        said.append(json.loads(request.content)["text"])
        return httpx.Response(200, text="ok")

    _internet.respond = respond
    return said


def make_code(office: Office, place: str = "Safe in the office") -> str:
    return str(office.ask(office.ana, "POST", "/emergency/codes", {"place": place}, 201)["code"])


def start(office: Office, token: str, code: str, status: int = 201) -> Any:
    return office.ask(token, "POST", "/emergency/mine", {"code": code, "why": WHY}, status)


def without_sign_in(server: Server, code: str) -> Any:
    body = {"code": code, "name": "Kim Roth", "why": WHY, "device": "Laptop"}
    return server.call("POST", "/sign-in/emergency", json=body)


def ben_of(office: Office) -> str:
    """Ben is a Viewer of one project."""
    office.give("claims-team", "viewer", "Claims EU")
    return office.server.sign_in(office.provider, "ben-2")


def wait_until(done: Callable[[], bool], seconds: float = 15) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.02)


# -- acceptance criterion: it ends by itself, and everything done is marked ------------------------------ #


def test_emergency_access_ends_by_itself(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    assert office.rights_of(ben) == {"Claims EU": {"look", "review"}}
    office.ask(ben, "GET", "/console", status=403)
    running = start(office, ben, make_code(office))
    assert running["lasts_minutes"] == 60
    assert office.rights_of(ben) == {"every": {"look", "read_content", "review", "build", "manage"}}
    office.ask(ben, "GET", "/console")
    # At the second when it ends, without any thread or restart.
    server.late = timedelta(minutes=59, seconds=50)
    office.ask(ben, "GET", "/console")
    server.late = timedelta(minutes=60, seconds=1)
    office.ask(ben, "GET", "/console", status=403)
    assert office.rights_of(ben) == {"Claims EU": {"look", "review"}}
    assert office.ask(ben, "GET", "/emergency/mine")["use"] is None
    # The thread writes the end down, and the time in it is the right one.
    server.late = timedelta(hours=3)
    assert not server.security.identity.emergency.end_due()
    [ended] = server.log("security.emergency_ended")
    assert ended.details == {"emergency": running["use"]["id"], "because": "time"}
    [use] = office.ask(office.server.sign_in(office.provider, "ana-1"), "GET", "/emergency")["uses"]
    assert (use["ended_at"], use["ended_because"]) == (use["ends_at"], "time")


def test_everything_done_is_marked(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    office.ask(ben, "GET", "/roles")
    use_id = start(office, ben, make_code(office))["use"]["id"]
    office.ask(ben, "GET", "/people?search=Ana")
    office.ask(ben, "GET", "/people?search=Lea")
    office.ask(ben, "POST", "/custom-roles", {
        "title": "Budgets", "rights": ["manage"], "business_units": [], "data_classes": [],
        "regions": [],
    }, 201)  # fmt: skip
    office.ask(ben, "PUT", f"/project-labels/{office.projects['Cards']}", {}, 403)
    with who.acting(server.security.identity.caller_with(ben)):
        by_a_job = job_caller.read()
    office.ask(ben, "DELETE", "/emergency/mine", status=204)
    office.ask(ben, "GET", "/roles")
    with job_caller.act_as(by_a_job):  # a job that began in the emergency and goes on
        server.security.audit.record("training.finished", "run", "run-1")
    marked = [it for it in server.security.audit.all() if it.details.get("emergency") == use_id]
    assert [it.action for it in marked] == [
        "security.emergency_started",
        "security.emergency_request",  # GET /people, once
        "security.emergency_request",
        "security.custom_role_added",
        "security.emergency_request",  # the label, which was refused
        "security.emergency_request",
        "security.emergency_ended",
        "training.finished",
    ]
    assert [it.object_id for it in marked if it.object_type == "route"] == [
        "GET /api/v1/security/people",
        "POST /api/v1/security/custom-roles",
        f"PUT /api/v1/security/project-labels/{office.projects['Cards']}",
        "DELETE /api/v1/security/emergency/mine",
    ]
    assert all(it.actor.name == "Ben Osei" for it in marked)
    others = [it for it in server.security.audit.all() if it not in marked]
    assert not any("emergency" in it.details for it in others)
    # The report says the same.
    report = office.ask(office.ana, "GET", f"/emergency/uses/{use_id}")
    assert (report["use"]["why"], report["use"]["place"]) == (WHY, "Safe in the office")
    done = {it["action"]: it["count"] for it in report["done"]}
    assert (done["security.custom_role_added"], done["security.emergency_request"]) == (1, 4)
    assert [it["number"] for it in report["entries"]] == [it.number for it in reversed(marked)]
    file = server.call("GET", f"/activity/export?format=csv&text={use_id}", office.ana)
    assert file.text.count("security.emergency_request") == 4


def test_a_long_answer_ends_with_the_emergency(office: Office) -> None:
    ben = ben_of(office)
    start(office, ben, make_code(office))
    office.server.late = timedelta(minutes=30)
    assert office.server.security.identity.caller_with(ben).emergency
    office.server.late = timedelta(minutes=61)
    now = office.server.security.identity.caller_with(ben)
    assert now.emergency is None, "the gate asks this every 15 seconds and ends the answer"


# -- acceptance criterion: the approver's rule cannot be broken with it ---------------------------------- #


def test_nobody_can_approve_during_an_emergency(office: Office) -> None:
    server = office.server
    code, other = make_code(office), make_code(office)
    # Ana is an Approver. While she has emergency access she is not.
    assert "approve" in office.rights_of(office.ana)["every"]
    start(office, office.ana, code)
    assert office.rights_of(office.ana)["every"].isdisjoint(
        {"approve", "set_rules", "read_blind_test"}
    )
    with who.acting(server.security.identity.caller_with(office.ana)):
        assert not server.security.identity.can(Right.APPROVE)
        assert not server.security.identity.can(Right.APPROVE, office.projects["Cards"])
    # And without a sign-in there is less: no documents, and nothing that somebody would approve later.
    kim = without_sign_in(server, other).json()["token"]
    assert office.rights_of(kim) == {"every": {"look", "manage"}}


def test_what_somebody_builds_in_an_emergency_another_person_approves(office: Office) -> None:
    server = office.server
    start(office, office.ana, make_code(office))
    with who.acting(server.security.identity.caller_with(office.ana)):
        made_by = who.current().id
    office.ask(office.ana, "DELETE", "/emergency/mine", status=204)
    assert "approve" in office.rights_of(office.ana)["every"], "her own role is back"
    with (
        who.acting(server.security.identity.caller_with(office.ana)),
        pytest.raises(OwnWorkError),
    ):
        server.security.identity.check_not_own_work([made_by])


def test_nobody_makes_themselves_an_approver_in_an_emergency(office: Office) -> None:
    ben = ben_of(office)
    approves = office.make("Approves claims", "approve")
    body = {"name": "Sample SAML", "metadata": office.server.saml.metadata()}
    saml = office.ask(office.ana, "POST", "/identity/providers/saml", body, 201)["id"]
    owners = {"provider_id": saml, "group": "owners", "role": "approver", "project_id": None}
    of_saml = office.ask(office.ana, "POST", "/identity/role-rules", owners, 201)["id"]
    start(office, ben, make_code(office))
    rule = {"provider_id": office.provider, "group": "claims-team", "project_id": None}
    for role in ("approver", approves["key"]):
        refused = office.ask(ben, "POST", "/identity/role-rules", rule | {"role": role}, 403)
        assert refused["code"] == "security.emergency_not_allowed"
    refused = office.make("Mine", "approve", by=ben, status=403)
    assert refused["code"] == "security.right_required"
    # Nor in a roundabout way: through the list of people, or a certificate whose key they have.
    people = f"/identity/providers/{office.provider}/people-list"
    office.ask(ben, "POST", f"{people}/token", status=403)
    mine = {"certificate": _plain(make_certificate(OTHER_KEY, ends=timedelta(days=365)))}
    place = f"/identity/providers/{saml}/certificates"
    refused = office.ask(ben, "POST", place, mine, 403)
    assert refused["detail"] == "Whoever is in “owners” at this login service may approve."
    office.ask(ben, "DELETE", f"/identity/role-rules/{of_saml}", status=204)
    office.ask(ben, "POST", place, mine, 201)
    # What an emergency is for works: another group gets the role Admin.
    office.ask(ben, "POST", "/identity/role-rules", rule | {"role": "admin"}, 201)


def test_nobody_switches_off_what_watches(office: Office, chat: list[str]) -> None:
    ben = ben_of(office)
    office.ask(office.ana, "PUT", "/alerts/address", {"url": CHAT})
    code, spare = make_code(office), make_code(office, "Another safe")
    use_id = start(office, ben, code)["use"]["id"]
    egress = office.server.security.egress
    to_chat = next(it for it in egress.rules() if it.purpose is EgressPurpose.NOTIFICATION)
    spare_id = office.ask(ben, "GET", "/emergency")["codes"][1]["id"]
    target = {"name": "Mine", "kind": "web", "url": "https://logs.example.com/"}
    for method, path, body in (
        ("DELETE", "/alerts/address", None),
        ("PUT", "/alerts/address", {"url": CHAT}),
        ("POST", "/log-targets", target),
        ("PUT", "/log-targets/limit", {"limit_mb": 10}),
        ("POST", "/emergency/codes", {"place": "In my pocket"}),
        ("DELETE", f"/emergency/codes/{spare_id}", None),
        ("POST", f"/emergency/uses/{use_id}/checked", None),
        ("POST", f"/emergency/uses/{use_id}/end", None),
        ("DELETE", f"/allowed-addresses/{to_chat.id}", None),
        ("PATCH", "/network-settings", {"offline": True}),
    ):
        answer = office.server.call(method, path, ben, json=body)
        assert answer.status_code == 403, f"{method} {path}: {answer.text}"
        assert answer.json()["code"] == "security.emergency_not_allowed", f"{method} {path}"
    # And it cannot be made longer with a second code.
    assert start(office, ben, spare, 409)["code"] == "security.emergency_already_running"


# -- the alert ------------------------------------------------------------------------------------------- #


def test_an_alert_goes_out_at_the_start_and_at_the_end(office: Office, chat: list[str]) -> None:
    office.ask(office.ana, "PUT", "/alerts/address", {"url": CHAT})
    ben = ben_of(office)
    use_id = start(office, ben, make_code(office))["use"]["id"]
    wait_until(lambda: len(chat) == 2)
    assert "Emergency access began on https://nx.example.com: Ben Osei." in chat[1]
    assert f"Reason: {WHY}. The code was from “Safe in the office”." in chat[1]
    office.ask(office.ana, "POST", f"/emergency/uses/{use_id}/end", status=204)
    wait_until(lambda: len(chat) == 3)
    assert chat[2].startswith("The emergency access of Ben Osei has ended.")
    assert office.server.log("security.emergency_ended")[0].details["because"] == "admin"
    alerts = office.ask(office.ana, "GET", f"/emergency/uses/{use_id}")["alerts"]
    wait_until(lambda: len(office.server.log("security.alert_sent")) == 2)
    assert [it["about"] for it in alerts] == [
        "security.emergency_started", "security.emergency_ended",
    ]  # fmt: skip
    # The address is a secret, so it is in no answer and in no entry.
    assert office.ask(office.ana, "GET", "/alerts")["place"]["host"] == "chat.example.com"
    assert "made-up-1234" not in json.dumps(
        [dict(it.details) for it in office.server.security.audit.all()]
    )


def test_emergency_access_works_when_the_alert_cannot_be_sent(
    office: Office, chat: list[str], _internet: Internet
) -> None:
    server, ben = office.server, ben_of(office)
    office.ask(office.ana, "PUT", "/alerts/address", {"url": CHAT})
    others = _internet.respond
    down = [True]

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "chat.example.com" and down[0]:
            return httpx.Response(500)
        return others(request)

    _internet.respond = respond
    start(office, ben, make_code(office))
    office.ask(ben, "GET", "/console")
    wait_until(lambda: bool(server.log("security.alert_not_sent")))
    [entry] = server.log("security.alert_not_sent")
    assert entry.result is AuditResult.FAILED
    assert entry.details["about"] == "security.emergency_started"
    assert office.ask(office.ana, "GET", "/alerts")["not_arrived"] == 1
    # It is tried again, and the log does not say each time that it failed.
    server.late = timedelta(seconds=20)
    server.security.alerts.send_due()
    assert len(server.log("security.alert_not_sent")) == 1
    down[0] = False
    server.late = timedelta(minutes=5)
    server.security.alerts.send_due()
    assert "Emergency access began" in chat[-1]
    assert office.ask(office.ana, "GET", "/alerts")["not_arrived"] == 0


def test_an_alert_is_given_up_after_a_day(office: Office, chat: list[str]) -> None:
    server = office.server
    office.ask(office.ana, "PUT", "/alerts/address", {"url": CHAT})
    server.security.egress.set_offline(True)
    start(office, office.lea, make_code(office))
    wait_until(lambda: bool(server.log("security.alert_not_sent")))
    server.late = TRY_FOR + timedelta(minutes=1)
    server.security.identity.emergency.end_due()
    server.security.alerts.send_due()
    states = [it.state for it in server.security.alerts.about(server.log(
        "security.emergency_started")[0].object_id)]  # fmt: skip
    assert states[0] == "given_up"
    assert server.log("security.alert_not_sent")[1].details["gives_up"]


def test_without_an_address_the_log_says_so(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    start(office, ben, make_code(office))
    wait_until(lambda: bool(server.log("security.alert_not_sent")))
    assert server.log("security.alert_not_sent")[0].details["reason_code"] == "no_address"
    office.ask(ben, "GET", "/console")


# -- corner case: again and again ----------------------------------------------------------------------- #


def test_admins_see_that_it_is_used_again_and_again(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    parts = {"id": "emergency"}
    for number in range(1, 4):
        found = office.ask(office.ana, "GET", "/emergency")
        assert (found["lately"], found["is_often"]) == (number - 1, False)
        use_id = start(office, ben, make_code(office))["use"]["id"]
        office.ask(ben, "DELETE", "/emergency/mine", status=204)
        office.ask(office.lea, "POST", f"/emergency/uses/{use_id}/checked", status=204)
    found = office.ask(office.ana, "GET", "/emergency")
    assert (found["lately"], found["is_often"]) == (3, True)
    assert [it["checked_by"] for it in found["uses"]] == ["Lea Marin"] * 3
    [part] = [
        it for it in office.ask(office.ana, "POST", "/console/ask") if it["id"] == parts["id"]
    ]
    assert (part["state"], part["says"]) == ("care", "It was used 3 times in 30 days.")
    last = server.log("security.emergency_started")[-1]
    assert last.details["times_in_30_days"] == 3
    alerts = office.server.security.alerts.about(last.object_id)
    assert "This is number 3 in 30 days." in alerts[0].says


# -- without a sign-in ------------------------------------------------------------------------------------- #


def test_the_way_in_when_the_login_service_is_down(office: Office) -> None:
    server, code = office.server, make_code(office)
    answer = without_sign_in(server, f" {code.lower().replace('-', ' ')} ")
    assert answer.status_code == 200, answer.text
    kim = answer.json()
    assert kim["name"] == "Kim Roth (not signed in, emergency access)"
    office.ask(kim["token"], "GET", "/identity")
    office.ask(kim["token"], "GET", "/session")
    [begun] = server.log("security.emergency_started")
    assert not begun.details["signed_in"]
    assert begun.actor.name == "Kim Roth (not signed in, emergency access)"
    server.late = timedelta(minutes=60, seconds=1)
    assert server.call("GET", "/session", kim["token"]).status_code == 401
    server.security.identity.emergency.end_due()
    assert server.log("security.emergency_ended")[0].details["because"] == "time"
    assert server.call("GET", "/session", kim["token"]).status_code == 401


def test_a_code_works_once(office: Office) -> None:
    server, code = office.server, make_code(office)
    assert without_sign_in(server, code).status_code == 200
    for _ in range(3):
        refused = without_sign_in(server, code)
        assert refused.json()["code"] == "security.emergency_code_not_valid"
    start(office, office.lea, code, refused.status_code)
    assert len(server.log("security.emergency_code_refused")) == 1, "the log cannot be filled"
    [listed] = office.ask(office.ana, "GET", "/emergency")["codes"]
    assert listed["used_at"]
    assert code not in json.dumps(listed)


def test_a_removed_code_does_not_work(office: Office) -> None:
    code = make_code(office)
    [listed] = office.ask(office.ana, "GET", "/emergency")["codes"]
    office.ask(office.ana, "DELETE", f"/emergency/codes/{listed['id']}", status=204)
    assert not without_sign_in(office.server, code).is_success


def test_signing_out_ends_it_too(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    start(office, ben, make_code(office))
    office.ask(ben, "DELETE", "/session", status=204)
    server.security.identity.emergency.end_due()
    assert server.log("security.emergency_ended")[0].details["because"] == "signed_out"
    again = server.sign_in(office.provider, "ben-2")
    assert office.rights_of(again) == {"Claims EU": {"look", "review"}}


def test_a_person_who_is_switched_off_has_no_emergency_access(office: Office) -> None:
    server, ben = office.server, ben_of(office)
    start(office, ben, make_code(office))
    [person] = office.ask(office.ana, "GET", "/people?search=Ben")["people"]
    office.ask(office.ana, "DELETE", f"/people/{person['id']}/sessions", status=204)
    assert server.call("GET", "/session", ben).status_code == 401


# -- the report ---------------------------------------------------------------------------------------------- #


def test_another_admin_has_to_read_the_report(office: Office) -> None:
    use_id = start(office, office.lea, make_code(office))["use"]["id"]
    place = f"/emergency/uses/{use_id}/checked"
    assert office.ask(office.ana, "POST", place, status=409)["code"] == (
        "security.emergency_already_running"
    )
    office.ask(office.lea, "DELETE", "/emergency/mine", status=204)
    assert office.ask(office.lea, "POST", place, status=403)["code"] == (
        "security.own_emergency_not_allowed"
    )
    office.ask(office.ana, "POST", place, status=204)
    [use] = office.ask(office.ana, "GET", "/emergency")["uses"]
    assert use["checked_by"] == "Ana Diaz"
