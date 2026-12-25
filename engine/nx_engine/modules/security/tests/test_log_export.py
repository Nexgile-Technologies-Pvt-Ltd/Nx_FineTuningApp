"""The activity log goes to a SIEM: #196, ADM-9. Every SIEM here runs on this computer and is made up."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    AuditCategory,
    AuditEntry,
    AuditResult,
    EgressPurpose,
)
from nx_engine.core import db
from nx_engine.modules.security.log_export import formats, service, ways
from nx_engine.modules.security.log_export.formats import cef, ocsf, short_form, syslog
from nx_engine.modules.security.log_export.service import LogExport
from nx_engine.modules.security.models import AuditRow
from nx_engine.modules.security.service import SecurityService, for_workspace
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.receivers import SyslogReceiver

API = "/api/v1/security/log-targets"
TOKEN = "made-up-token-7f3a"
ANA = Actor(kind=ActorKind.USER, name="Ana Diaz", id="person-1")


class Siem:
    """Takes events over HTTPS. `respond` can be replaced to play a break."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.events: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.fails: list[int | None] = []
        """For the next requests: an HTTP status, or None for a connection that breaks after the events
        have arrived."""
        self.is_down = False

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.is_down:
            raise ConnectionError
        status = self.fails.pop(0) if self.fails else 200
        if status in (200, None):
            text = request.content.decode()
            if self.kind == "splunk":
                self.events += [json.loads(line)["event"] for line in text.split("\n")]
            else:
                self.events += json.loads(text)
        if status is None:
            raise ConnectionError
        return httpx.Response(status, json={"text": "Success", "code": 0})


@pytest.fixture(autouse=True)
def _store_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")


@pytest.fixture(scope="module")
def _internet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    internet = Internet(tmp_path_factory.mktemp("internet"))
    yield internet
    internet.close()


@pytest.fixture
def security(
    client: TestClient, _internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> SecurityService:
    """Without the thread, so that each test says when the app sends."""
    security = for_workspace()
    _internet.play(monkeypatch)
    monkeypatch.setattr(security.egress, "_look_up", _internet.look_up)
    security.egress.set_certificate_file(str(_internet.certificate_file))
    security.log_export.wake = lambda: None
    return security


@pytest.fixture
def siem(_internet: Internet) -> Siem:
    siem = Siem("splunk")
    _internet.respond = siem.respond
    return siem


def add(client: TestClient, status: int = 201, **more: Any) -> Any:
    body = {
        "name": "Our SIEM", "kind": "splunk", "url": "https://splunk.example.com:8088",
        "token": TOKEN, **more,
    }  # fmt: skip
    answer = client.post(API, json=body)
    assert answer.status_code == status, answer.text
    return answer.json()


def happen(security: SecurityService, count: int, start: int = 0) -> None:
    with db.session() as session:
        for n in range(start, start + count):
            security.audit.record(
                "security.sample_changed", "sample", f"sample-{n}", {"n": n}, actor=ANA,
                session=session,
            )  # fmt: skip


def until_sent(export: LogExport, rounds: int = 40) -> None:
    """What the thread does, without its pauses."""
    for _ in range(rounds):
        export._pauses.clear()
        export.send_all()
        if all(it.failing_since is None for it in export.all()):
            return
    raise AssertionError("the entries did not arrive")


def without_repeats(numbers: Sequence[int]) -> list[int]:
    return list(dict.fromkeys(numbers))


def in_the_log(security: SecurityService, after: int = 0) -> list[int]:
    return [it.number for it in security.audit.all() if it.number > after]


# -- acceptance criterion: after a break of the connection, all events arrive, in order ---------------- #


@pytest.mark.parametrize("kind", ["splunk", "web"])
def test_after_a_break_all_events_arrive_in_order(
    client: TestClient, security: SecurityService, siem: Siem, kind: str
) -> None:
    siem.kind = kind
    add(client, kind=kind, from_start=True)
    siem.events.clear()
    happen(security, 1_300)
    # The first group is refused, the second try arrives but its answer is lost, then the SIEM restarts.
    siem.fails = [503, None, 502, 200, None, 500]
    until_sent(security.log_export)
    numbers = [it["metadata"]["sequence"] for it in siem.events]
    assert len(numbers) > len(set(numbers)), "a lost answer means that a group comes again"
    assert without_repeats(numbers) == in_the_log(security)[: len(set(numbers))]
    assert set(in_the_log(security)) - set(numbers) == set()
    # And while it is down, nothing is lost either.
    siem.is_down = True
    happen(security, 20, start=5_000)
    security.log_export.send_all()
    siem.is_down = False
    happen(security, 20, start=6_000)
    until_sent(security.log_export)
    numbers = [it["metadata"]["sequence"] for it in siem.events]
    assert without_repeats(numbers) == in_the_log(security)
    [target] = client.get(API).json()["targets"]
    assert (target["waiting_entries"], target["problem"]) == (0, None)


@pytest.mark.parametrize("scheme", ["tcp", "tls"])
def test_after_a_break_all_events_arrive_over_syslog(
    client: TestClient, security: SecurityService, _internet: Internet, scheme: str
) -> None:
    certificate = _internet.certificate_file.with_name("server.pem") if scheme == "tls" else None
    receiver = SyslogReceiver(certificate)
    _internet.names["siem.example.com"] = ["127.0.0.1"]
    url = f"{scheme}://siem.example.com:{receiver.port}"
    add(client, kind="syslog", url=url, token=None, internal=True, from_start=True)
    receiver.received.clear()
    happen(security, 1_300)
    receiver.break_after = 137  # in the middle of the first group
    security.log_export.send_all()
    [target] = client.get(API).json()["targets"]
    assert target["problem"] == "The app could not reach the SIEM."
    assert target["waiting_entries"] > 1_300, "nothing counts before the other side has closed"
    receiver.close()  # the SIEM restarts
    security.log_export._pauses.clear()
    security.log_export.send_all()
    again = SyslogReceiver(certificate, port=receiver.port)
    until_sent(security.log_export)
    numbers = [
        int(found.group(1))
        for text in receiver.received + again.received
        if (found := re.search(r" externalId=(\d+) ", text))
    ]
    assert without_repeats(numbers) == in_the_log(security)
    again.close()


def test_a_receiver_that_never_closes_has_confirmed_nothing(
    client: TestClient, security: SecurityService, monkeypatch: pytest.MonkeyPatch
) -> None:
    receiver = SyslogReceiver()
    receiver.hangs = True
    security.log_export._ways = ways.Ways(security.egress, time_limit=0.3)
    refused = add(
        client,
        502,
        kind="syslog",
        url=f"tcp://127.0.0.1:{receiver.port}",
        token=None,
        internal=True,
    )
    assert refused["detail"] == "The SIEM did not confirm the entries in time."
    assert receiver.received, "it got the entry, but the app cannot know that"
    receiver.close()


def test_the_thread_sends_by_itself(
    client: TestClient, _internet: Internet, siem: Siem, monkeypatch: pytest.MonkeyPatch
) -> None:
    security = for_workspace()
    _internet.play(monkeypatch)
    monkeypatch.setattr(security.egress, "_look_up", _internet.look_up)
    security.egress.set_certificate_file(str(_internet.certificate_file))
    add(client)
    happen(security, 3)
    security.log_export.wake()
    last = in_the_log(security)[-1]
    wait_until(lambda: any(it["metadata"]["sequence"] == last for it in siem.events))


def wait_until(done: Callable[[], bool], seconds: float = 15) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.02)


# -- corner case: the SIEM is down for days ------------------------------------------------------------- #


def test_days_without_the_siem(
    client: TestClient, security: SecurityService, siem: Siem, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = security.log_export
    now = datetime.now(UTC)
    monkeypatch.setattr(export, "_now", lambda: now)
    target_id = add(client)["id"]
    export.send_all()
    sent = export.get(target_id).last_number
    siem.is_down = True
    monkeypatch.setattr(service, "_BESIDE_DETAILS", 1_000_000)  # so that each entry counts as 1 MB
    export.set_limit(10)
    export.send_all()
    # The pause between two tries grows to five minutes, and the log says it once.
    pauses = []
    for _ in range(9):
        pause = export._pauses[target_id]
        pauses.append(pause.wait.total_seconds())
        tried = len(siem.requests)
        now = pause.until - timedelta(seconds=1)
        export.send_all()
        assert len(siem.requests) == tried
        now = pause.until
        export.send_all()
        assert len(siem.requests) == tried + 1
    assert pauses == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    [stopped] = entries(security, "security.log_export_stopped")
    assert stopped.details == {"reason_code": "security.log_not_sent", "last_sent_entry": sent}
    assert not entries(security, "security.log_export_limit_near")
    assert export.safe_to_remove() == sent, "the clean-up keeps back what the SIEM does not have"
    # Before the limit is reached there is an alert, once.
    happen(security, 6)
    for _ in range(2):
        export._pauses.clear()
        export.send_all()
    [near] = entries(security, "security.log_export_limit_near")
    assert near.details["limit_mb"] == 10
    [alert] = security.alerts.about(target_id)
    assert "The activity log does not reach “Our SIEM”." in alert.says
    # At the limit the clean-up does not wait any more. Everything that is still there goes out.
    happen(security, 5, start=100)
    assert export.safe_to_remove() is None
    siem.is_down = False
    siem.events.clear()
    until_sent(export)
    assert [it["metadata"]["sequence"] for it in siem.events] == in_the_log(security, after=sent)
    [back] = entries(security, "security.log_export_works_again")
    assert back.actor == THE_APP


def test_the_siem_hears_of_entries_that_the_clean_up_removed(
    client: TestClient, security: SecurityService, siem: Siem
) -> None:
    target_id = add(client)["id"]
    until_sent(security.log_export)
    sent = security.log_export.get(target_id).last_number
    happen(security, 10)
    with db.session() as session:  # what E20.13 will do in its own way
        remove_from_the_log(session, sent + 1, sent + 4)
    until_sent(security.log_export)
    until_sent(security.log_export)
    [gap] = [it for it in siem.events if it["metadata"]["event_code"] == "security.log_export_gap"]
    assert gap["unmapped"]["details"] == {"first_missing": sent + 1, "last_missing": sent + 4}


def remove_from_the_log(session: Any, first: int, last: int) -> None:
    if session.get_bind().dialect.name == "sqlite":
        names = session.scalars(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :table"),
            {"table": AuditRow.__tablename__},
        )
        for name in list(names):
            session.execute(sa.text(f'DROP TRIGGER "{name}"'))
    else:
        session.execute(sa.text(f"ALTER TABLE {AuditRow.__tablename__} DISABLE TRIGGER USER"))
    session.execute(sa.delete(AuditRow).where(AuditRow.number.between(first, last)))


def entries(security: SecurityService, action: str) -> list[AuditEntry]:
    return [it for it in security.audit.all() if it.action == action]


# -- corner case: events contain names -------------------------------------------------------------------- #


def test_short_forms_in_place_of_names(
    client: TestClient, security: SecurityService, siem: Siem, _internet: Internet
) -> None:
    add(client, short_names=True)
    security.audit.record(
        "security.role_rule_added", "role_rule", "rule-1",
        {"group": "Team of Ana Diaz", "projects": "all", "provider_id": "p-1", "count": 3},
        actor=ANA,
    )  # fmt: skip
    until_sent(security.log_export)
    event = next(
        it for it in siem.events if it["metadata"]["event_code"] == "security.role_rule_added"
    )
    assert "Ana" not in json.dumps(siem.events)
    short = event["actor"]["user"]["name"]
    assert re.fullmatch("~[0-9a-f]{12}", short)
    assert event["actor"]["user"]["uid"] == "person-1", "the ID leads an admin to the person"
    assert event["unmapped"]["details"]["provider_id"] == "p-1"
    assert event["unmapped"]["details"]["count"] == 3
    # An admin who looks for somebody in the SIEM can ask for the short form.
    asked = client.post(f"{API}/short-form", json={"name": " ana diaz"}).json()
    assert asked == {"short_form": short}
    assert short_form(b"another workspace")("Ana Diaz") != short


# -- the formats --------------------------------------------------------------------------------------------- #


def entry(**more: Any) -> AuditEntry:
    fields: dict[str, Any] = {
        "number": 7, "id": "entry-7", "at": datetime(2026, 12, 25, 9, 30, 0, 120_000, UTC),
        "actor": ANA, "action": "security.role_rule_added", "category": AuditCategory.SECURITY,
        "object_type": "role_rule", "object_id": "rule-1", "project_id": None,
        "result": AuditResult.SUCCEEDED, "details": {"group": "a=b|c\\d"},
        "previous_digest": "0" * 64, "digest": "1" * 64,
    }  # fmt: skip
    return AuditEntry(**fields | more)


def test_ocsf_has_what_the_schema_requires() -> None:
    """https://schema.ocsf.io/1.3.0/classes/entity_management: each attribute marked "required"."""
    found = ocsf(entry())
    assert (found["class_uid"], found["category_uid"], found["type_uid"]) == (3004, 3, 300401)
    assert (found["activity_id"], found["severity_id"], found["time"]) == (1, 2, 1798191000120)
    assert found["activity_name"] == "Create"
    assert found["metadata"]["event_code"] == "security.role_rule_added"
    assert found["metadata"]["version"] == "1.3.0"
    assert found["metadata"]["product"]["vendor_name"] == "Nexgile"
    assert found["entity"] == {"type": "role_rule", "uid": "rule-1"}
    refused = ocsf(entry(action="security.request_refused", result=AuditResult.REFUSED))
    assert (refused["activity_id"], refused["type_uid"]) == (99, 300499)
    assert refused["activity_name"] == "security.request_refused"
    assert (refused["status_id"], refused["severity_id"]) == (2, 3)
    marked = ocsf(entry(details={"emergency": "use-1"}))
    assert (marked["severity_id"], marked["metadata"]["correlation_uid"]) == (3, "use-1")


def test_cef_escapes_what_would_break_a_message() -> None:
    """The CEF standard: “|” and “\\” in the head, “=” and “\\” after it, and no new line."""
    text = cef(
        entry(action="security.x_added", object_id="one\ntwo|three", details={"a": "b=c\\d"})
    )
    head, fields = text.rsplit("|3|", 1)
    assert head.startswith("CEF:0|Nexgile|Nx FineTuningApp|")
    assert head.endswith("|security.x_added|security: x added")
    assert "cs2=one two|three" in fields
    assert r'cs4={"a":"b\=c\\\\d"}' in fields
    assert "projectId" not in fields, "an empty field is left out with its label"
    message = syslog(entry(), host="nx example").decode()
    assert message.startswith(
        "<133>1 2026-12-25T09:30:00.120Z nxexample NxFineTuningApp - activity - CEF:0|"
    )


def test_an_entry_with_long_details_fits_into_one_field() -> None:
    long = {f"name_{n}": "ä" * 300 for n in range(30)}
    fields = cef(entry(details=long)).partition(" cs4=")[2].partition(" cs5Label=")[0]
    assert len(fields) == formats._LONGEST_DETAILS


# -- setting it up --------------------------------------------------------------------------------------------- #


def test_the_token_goes_where_each_way_wants_it(
    client: TestClient, security: SecurityService, siem: Siem
) -> None:
    add(client)
    assert siem.requests[-1].url.path == "/services/collector/event"
    assert siem.requests[-1].headers["authorization"] == f"Splunk {TOKEN}"
    siem.kind = "web"
    add(client, kind="web", url="https://logs.example.com/v2/logs", header="X-Api-Key")
    assert siem.requests[-1].url.path == "/v2/logs"
    assert siem.requests[-1].headers["x-api-key"] == TOKEN
    assert TOKEN not in client.get(API).text
    assert TOKEN not in client.get("/api/v1/security/activity").text


def test_a_target_that_does_not_work_is_not_added(
    client: TestClient, security: SecurityService, siem: Siem
) -> None:
    before = (len(security.egress.rules()), len(security.secrets.list()))
    siem.fails = [401]
    refused = add(client, 502)
    assert refused["detail"] == "The SIEM did not accept the token (HTTP 401)."
    siem.fails = [302]
    assert "HTTP 302" in add(client, 502)["detail"], "the token does not follow to another address"
    assert client.get(API).json()["targets"] == []
    assert (len(security.egress.rules()), len(security.secrets.list())) == before
    results = [it.result for it in entries(security, "security.log_target_added")]
    assert results == [AuditResult.STARTED, AuditResult.FAILED] * 2


@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("splunk", "splunk.example.com"),
        ("splunk", "tls://splunk.example.com"),
        ("web", "https://user:secret-pw@logs.example.com/"),
        ("web", "https://logs.example.com:99999/"),
        ("syslog", "https://siem.example.com"),
        ("syslog", "tls://siem.example.com:6514/path"),
    ],
)
def test_an_address_that_cannot_be_right(client: TestClient, kind: str, url: str) -> None:
    refused = add(client, 422, kind=kind, url=url)
    assert refused["code"] == "security.log_target_not_valid"
    assert refused["next_step"]
    assert "secret-pw" not in json.dumps(refused)


def test_syslog_without_encryption_stays_inside_the_network(client: TestClient) -> None:
    refused = add(client, 403, kind="syslog", url="tcp://203.0.113.9:514", token=None)
    assert "would not be encrypted" in refused["detail"] or "inside" in refused["detail"]


def test_a_pause_loses_nothing(client: TestClient, security: SecurityService, siem: Siem) -> None:
    made = add(client)
    until_sent(security.log_export)
    same = {"name": made["name"], "url": made["url"]}
    paused = client.put(f"{API}/{made['id']}", json={**same, "is_on": False}).json()
    assert not paused["is_on"]
    sent = security.log_export.get(made["id"]).last_number
    siem.events.clear()
    happen(security, 5)
    assert not security.log_export.send_all()
    assert not siem.events
    assert security.log_export.safe_to_remove() is None, "the clean-up does not wait for a pause"
    client.put(f"{API}/{made['id']}", json={**same, "is_on": True})
    until_sent(security.log_export)
    assert [it["metadata"]["sequence"] for it in siem.events] == in_the_log(security, after=sent)


def test_removing_leaves_nothing_behind(
    client: TestClient, security: SecurityService, siem: Siem
) -> None:
    security.egress.allow("results.example.com", 443, EgressPurpose.EXPORT, note="For MLflow")
    made = add(client)
    assert client.delete(f"{API}/{made['id']}").status_code == 204
    assert [it.host for it in security.egress.rules()] == ["results.example.com"]
    assert security.secrets.list() == []
    assert client.post(f"{API}/{made['id']}/try").status_code == 404


def test_try_now_does_not_wait(client: TestClient, security: SecurityService, siem: Siem) -> None:
    made = add(client)
    siem.is_down = True
    happen(security, 1)
    security.log_export.send_all()
    siem.is_down = False
    tried = client.post(f"{API}/{made['id']}/try").json()
    assert (tried["problem"], tried["failing_since"]) == (None, None)


def test_one_siem_that_is_down_does_not_hold_up_another(
    client: TestClient, security: SecurityService, siem: Siem
) -> None:
    receiver = SyslogReceiver()
    add(client)
    add(
        client, kind="syslog", url=f"tcp://127.0.0.1:{receiver.port}", token=None, internal=True,
        name="The other one",
    )  # fmt: skip
    siem.is_down = True
    happen(security, 5)
    security.log_export.send_all()
    assert sum("sample changed" in it for it in receiver.received) == 5
    receiver.close()
