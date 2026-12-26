"""Messages by email, Slack, Teams and webhook. Every event is made up, and nothing leaves this computer."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time as clock
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from datetime import time as at_time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import TOPIC_RETEST, TOPIC_TERMS_CHANGED
from nx_engine.contracts.cost import (
    BUDGET_ALERT,
    Activity,
    Budget,
    BudgetScope,
    Cost,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.monitoring import TOPIC_ALERT, AlertKind, Monitoring
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    TOPIC_GATE_OPENED,
    GateKind,
    GateRequest,
    Gates,
    GateSubject,
)
from nx_engine.contracts.router import TOPIC_ROLLOUT_CHANGED, TOPIC_SHARE_ALERT
from nx_engine.contracts.security import (
    EgressPurpose,
    Identity,
    Person,
    Right,
    Secret,
    Security,
)
from nx_engine.contracts.serving import SCALING_TOPIC
from nx_engine.contracts.traces import TOPIC_GRADER_DOUBTED
from nx_engine.core import db, events, jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.db import Database
from nx_engine.core.events import Event
from nx_engine.core.ids import new_id
from nx_engine.core.models import JobRow
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.security import FakeIdentity, FakeSecurity
from nx_engine.modules.projects.messages import collect, content, service, what
from nx_engine.modules.projects.messages.people import LoginPeople
from nx_engine.modules.projects.messages.post import Post
from nx_engine.modules.projects.messages.senders import (
    ChannelKind,
    MailSecurity,
    SetupError,
)
from nx_engine.modules.projects.messages.settings import (
    AddressInsideError,
    AddressNotAllowedError,
    ChannelDraft,
    MessageSettings,
    RuleDraft,
    SettingsError,
)
from nx_engine.modules.projects.messages.timing import When, due, wait_after
from nx_engine.modules.projects.messages.what import About, Happening
from nx_engine.modules.projects.models import DeliveryRow, HappeningRow, MessageRow
from nx_engine.modules.projects.service import ProjectsService
from nx_engine.testing import BASE_URL

from .mail_server import MailServer, make_certificate, running
from .support import a_line, a_project

API = "/api/v1/projects/messages"
HOOK = "https://hooks.example.com/services/secret-part"
NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)
"""A Tuesday."""


class Clock:
    def __init__(self) -> None:
        self.at = NOON

    def __call__(self) -> datetime:
        return self.at

    def go_on(self, **span: float) -> None:
        self.at += timedelta(**span)


class NoList:
    """The desktop app, which knows nobody."""

    has_list = False

    def in_project(self, project_id: str | None) -> list[Person]:
        return []

    def find(self, person_id: str) -> Person | None:
        return None

    def may_look(self, person_id: str, project_id: str | None) -> bool:
        return False

    def server_address(self) -> str | None:
        return None


class Company(NoList):
    """The team server, with a login service that knows two people."""

    has_list = True

    def __init__(self) -> None:
        self.known = {
            "dana": Person(id="dana", name="Dana (made up)", email="dana@example.com"),
            "ben": Person(id="ben", name="Ben (made up)", email=None),
        }
        self.gone: set[str] = set()

    def in_project(self, project_id: str | None) -> list[Person]:
        return [one for one in self.known.values() if one.id not in self.gone]

    def find(self, person_id: str) -> Person | None:
        return self.known.get(person_id)

    def may_look(self, person_id: str, project_id: str | None) -> bool:
        return person_id in self.known and person_id not in self.gone

    def server_address(self) -> str | None:
        return "https://models.example.com"


class World:
    def __init__(self, people: NoList | None = None) -> None:
        service.stop()  # The one with the real clock. These tests turn the wheel themselves.
        projects = registry.get(Projects)
        assert isinstance(projects, ProjectsService)
        self.projects = projects
        self.project_id = projects.create_project(a_project()).id
        self.line_id = projects.create_line(self.project_id, a_line()).id
        self.security = FakeSecurity()
        self.sent: list[httpx.Request] = []
        self.answer: httpx.Response | Exception = httpx.Response(200, text="ok")
        self.security.egress.respond = self._respond
        self.now = Clock()
        self.people = people or NoList()
        self.settings = MessageSettings(lambda: self.security, self.people, now=self.now)
        self.post = self.new_post()
        self.number = events.hub().newest

    def new_post(self) -> Post:
        return Post(self.settings, lambda: self.security, self.people, now=self.now)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    # --- What a user does

    def channel(self, kind: ChannelKind = ChannelKind.SLACK, url: str = HOOK) -> str:
        made = self.settings.add_channel(
            ChannelDraft(
                kind=kind,
                name=f"Sample {kind}",
                url=Secret(url),
                allow="hooks.example.com:443",
            )
        )
        self.key = made.signing_key
        return made.row.id

    def rule(self, channel_id: str, **more: Any) -> str:
        values: dict[str, Any] = {"channel_id": channel_id, "about": list(About)}
        return self.settings.add_rule(RuleDraft(**(values | more))).id

    # --- What happens

    def event(self, topic: str, data: dict[str, Any]) -> Event:
        self.number += 1
        return Event(self.number, topic, data, self.now())

    def failed_job(self, kind: str = "training.train", **more: Any) -> Event:
        now = self.now()
        values: dict[str, Any] = {
            "title": "Train on “Letter to Ms Example.pdf”",
            "reason": "The row “My knee hurts since Monday” is too long.",
            "project_id": self.project_id,
            "payload": {"line_id": self.line_id},
        }
        with db.session() as session:
            row = JobRow(
                id=new_id(), kind=kind, state="failed", attempt=1, interruptions=0, failures=1,
                seconds=1.0, created_at=now, changed_at=now, finished_at=now, **(values | more),
            )  # fmt: skip
            session.add(row)
        # The same as `jobs.tell_about` sends. Real jobs run in the tests further down.
        data = {"id": row.id, "kind": kind, "state": "failed", "project_id": row.project_id}
        return self.event("jobs.changed", data)

    def gate(self) -> tuple[Event, str]:
        gates = registry.get(Gates)
        assert isinstance(gates, FakeGates)
        subject = GateSubject(type="version", id=new_id(), name="Sample 7B", version="1")
        gate = gates.open_gate(
            GateRequest(
                kind=GateKind.PROMOTION,
                project_id=self.project_id,
                line_id=self.line_id,
                title="Use “Sample 7B” for real questions",
                subjects=(subject,),
            )
        )
        self.now.at = max(self.now.at, gate.opened_at)
        return self.event(TOPIC_GATE_OPENED, dict(gate.as_dict())), gate.id

    def happen(self, *heard: Event) -> None:
        self.post.hear(heard)
        self.post.look()

    def later(self, **span: float) -> None:
        self.now.go_on(**(span or {"minutes": 1}))
        self.post.look()

    # --- What was sent

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(one.content) for one in self.sent]

    def states(self) -> list[str]:
        with db.read_session() as session:
            return list(session.scalars(sa.select(MessageRow.state).order_by(MessageRow.id)))

    def channel_row(self) -> Any:
        (row,) = self.settings.channels()
        return row


@pytest.fixture
def played(workspace: Database) -> FakeSecurity:
    """The routes with a stand-in for the network and for the secret store."""
    security = FakeSecurity()
    registry.current().provide(Security, security)
    return security


@pytest.fixture
def world(workspace: Database) -> World:
    return World()


@pytest.fixture
def server(workspace: Database) -> World:
    return World(Company())


# --- Each kind of event, on each channel ------------------------------------------------------------


def _blocked(world: World, why: str) -> Event:
    place = {"line_id": world.line_id, "project_id": world.project_id}
    return world.event(SCALING_TOPIC, place | {"state": "blocked", "blocked_by": why, "servers": 1})


def _every_kind(world: World) -> list[tuple[About, Event, str]]:
    gate, gate_id = world.gate()
    monitoring: Any = registry.get(Monitoring)
    monitoring.watches[world.line_id] = monitoring.watch(CLAIMS_LINE_ID)
    alert = replace(monitoring.raise_sample(AlertKind.WORSE, world.line_id), last_at=world.now())
    monitoring.kept_alerts[0] = alert
    budget = registry.get(Cost).set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=world.project_id,
            limit=Money(100_000_000, "EUR"),
        )
    )
    alert_event = {"alert_id": alert.id, "kind": "worse", "line_id": alert.line_id, "state": "open"}
    return [
        (About.APPROVAL, gate, f"/registry/gates/{gate_id}?project={world.project_id}"),
        (About.FAILURE, world.failed_job(screen_path="/training/r1"),
         f"/training/r1?project={world.project_id}"),
        (About.DRIFT, world.event(TOPIC_ALERT, alert_event), f"/monitoring/lines/{world.line_id}?project={world.project_id}"),
        (About.BUDGET, world.event(BUDGET_ALERT, {"budget_id": budget.id, "percent": 80,
                                                  "project_id": world.project_id}),
         f"/cost?project={world.project_id}"),
        (About.BUDGET, world.event(TOPIC_SHARE_ALERT, {"alert_id": "a1", "kind": "passage"}),
         "/router/alerts"),
        (About.APPROVAL, world.event(TOPIC_TERMS_CHANGED, {"change_id": "c1",
                                                           "project_id": world.project_id}),
         f"/catalogue/changes?project={world.project_id}"),
        (About.APPROVAL, world.event(TOPIC_RETEST, {"retest_id": "t1", "state": "asks",
                                                    "line_id": world.line_id,
                                                    "project_id": world.project_id}),
         f"/catalogue/retests/{world.line_id}?project={world.project_id}"),
        (About.APPROVAL, world.event(TOPIC_GRADER_DOUBTED, {"project_id": world.project_id,
                                                            "count": 2}),
         f"/traces/doubts?project={world.project_id}"),
        (About.FAILURE, world.event(TOPIC_ROLLOUT_CHANGED, {"rollout_id": "m1", "task": "Sample",
                                                            "alert": "taken_back"}),
         "/router/moves"),
        (About.BUDGET, _blocked(world, "budget"),
         f"/serving/live/{world.line_id}?project={world.project_id}"),
        (About.FAILURE, _blocked(world, "no_gpu"),
         f"/serving/live/{world.line_id}?project={world.project_id}"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("topic", "data"),
    [
        (TOPIC_TERMS_CHANGED, {"change_id": "c1"}),
        (TOPIC_TERMS_CHANGED, {"change_id": "c1", "project_id": "p1", "open": 0}),
        (TOPIC_RETEST, {"retest_id": "t1", "line_id": "l1", "project_id": "p1", "state": "running"}),
        (TOPIC_ROLLOUT_CHANGED, {"rollout_id": "m1", "task": "Sample"}),
        (SCALING_TOPIC, {"line_id": "l1", "project_id": "p1", "state": "added", "blocked_by": None}),
    ],
    ids=["for nobody", "all is decided", "nobody is asked", "a person moved it", "one more server"],
)  # fmt: skip
def test_news_that_need_nobody(server: World, topic: str, data: dict[str, object]) -> None:
    assert collect.from_event(server.event(topic, data)) is None


def test_many_doubts_about_a_grader_are_one_message_a_day(server: World) -> None:
    server.rule(server.channel(ChannelKind.SLACK))
    data = {"project_id": server.project_id, "count": 1}
    for _ in range(3):
        server.happen(server.event(TOPIC_GRADER_DOUBTED, data))
        server.later(minutes=11)
    assert len(server.sent) == 1
    server.later(days=1)
    server.happen(server.event(TOPIC_GRADER_DOUBTED, data))
    server.later(minutes=11)
    assert len(server.sent) == 2


@pytest.mark.parametrize("kind", [ChannelKind.SLACK, ChannelKind.TEAMS, ChannelKind.WEBHOOK])
def test_each_kind_of_event_reaches_each_service_with_its_link(
    server: World, kind: ChannelKind
) -> None:
    server.now.at = utc_now() - timedelta(hours=1)  # the stand-ins use the real clock
    server.rule(server.channel(kind))
    for seen, (about, event, path) in enumerate(_every_kind(server)):
        server.happen(event)
        server.later(minutes=11)
        assert len(server.sent) == seen + 1, about
        text = server.sent[seen].content.decode()
        assert "https://models.example.com/api/v1/projects/messages/open#" + path in text
        if kind is ChannelKind.WEBHOOK:
            (item,) = json.loads(text)["data"]["items"]
            assert item["about"] == about.value


def test_each_kind_of_event_reaches_a_mailbox(
    server: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.now.at = utc_now() - timedelta(hours=1)
    with _mail(server, tmp_path, monkeypatch) as (mail, channel_id):
        server.rule(channel_id, person_id="dana")
        for about, event, path in _every_kind(server):
            server.happen(event)
            server.later(minutes=11)
            sender, receiver, letter = mail.letters.pop()
            assert (sender, receiver) == ("app@example.com", "dana@example.com")
            text = _read(letter)
            assert f"open#{path}" in text, about
            assert "Dana (made up), you get this because of a rule" in text


# --- The real events ---------------------------------------------------------------------------------

WHERE = "Sample: Claims › Sample: Triage"


@pytest.fixture
def everything(settings: Settings) -> Iterator[World]:
    """All modules that are switched on are real, so that their events are real as well."""
    app = create_app(replace(settings, disable_modules=frozenset()))
    with TestClient(app, BASE_URL, headers={"Authorization": f"Bearer {settings.token}"}):
        world = World()
        world.now.at = utc_now() - timedelta(seconds=1)
        world.rule(world.channel(ChannelKind.WEBHOOK))
        stop = events.subscribe(collect.TOPICS, world.post.hear)
        yield world
        stop()


def _soon(world: World, topic: str, more: int = 1) -> None:
    """Wait until the event was passed on, then until its message is due."""
    deadline = clock.monotonic() + 10
    while len(events.hub().since(world.number, [topic]) or []) < more:
        assert clock.monotonic() < deadline, f"no event {topic}"
        clock.sleep(0.02)
    clock.sleep(0.2)
    world.now.at = utc_now()
    world.post.look()
    world.later()


def test_a_real_job_that_fails(everything: World) -> None:
    payload = {"version_id": "not there", "model_id": "sample", "line_id": everything.line_id}
    job_id = jobs.submit(
        "projects.count_tokens", payload, everything.project_id, title="Sample", screen_path="/x"
    )
    assert jobs.wait(job_id).state is jobs.JobState.FAILED
    _soon(everything, collect.JOBS)
    (item,) = everything.bodies[0]["data"]["items"]
    assert (item["about"], item["place"]) == ("failure", WHERE)
    assert item["link"].endswith(quote(f"/x?project={everything.project_id}", safe=""))


def test_a_real_budget(everything: World) -> None:
    cost = registry.get(Cost)
    line = CostScope(line_id=everything.line_id, activity=Activity.TRAINING)
    limit = Money.from_decimal("5", "USD")
    cost.set_budget(
        Budget(name="Sample", scope=BudgetScope.LINE, scope_id=everything.line_id, limit=limit)
    )
    paid = Money.from_decimal("4.50", "USD")
    cost.record(
        CostEntry(
            key="sample", occurred_at=utc_now(), scope=line, source=CostSource(SourceKind.JOB, "sample"),
            measured_amount=paid,
        )
    )  # fmt: skip
    _soon(everything, BUDGET_ALERT)
    items = everything.bodies[0]["data"]["items"]
    assert {(item["about"], item["place"]) for item in items} == {("budget", WHERE)}


def test_a_real_approval(everything: World) -> None:
    subject = GateSubject(type="version", id=new_id(), name="Sample 7B", version="1")
    gate = registry.get(Gates).open_gate(
        GateRequest(
            kind=GateKind.DATASET,
            project_id=everything.project_id,
            line_id=everything.line_id,
            title="Use “Sample 7B”",
            subjects=(subject,),
        )
    )
    _soon(everything, TOPIC_GATE_OPENED)
    (item,) = everything.bodies[0]["data"]["items"]
    assert item["about"] == "approval"
    assert gate.id in item["link"]


# --- Once, and not a hundred times ------------------------------------------------------------------


def test_a_hundred_failures_at_once_are_one_message(world: World) -> None:
    world.rule(world.channel())
    world.happen(*[world.failed_job() for _ in range(100)])
    assert world.sent == []  # it waits for others
    world.later()
    (body,) = world.bodies
    assert "A training run failed, 100 times" in body["text"]
    world.later(hours=2)
    assert len(world.sent) == 1


def test_what_happens_soon_after_a_message_waits_for_the_next_one(world: World) -> None:
    world.rule(world.channel())
    world.happen(world.failed_job())
    world.later()
    for _ in range(5):
        world.happen(world.failed_job())
        world.later()
    assert len(world.sent) == 1
    world.later(minutes=10)
    assert len(world.sent) == 2
    assert "5 times" in world.bodies[1]["text"]


def test_the_same_event_is_sent_once_also_after_a_restart(world: World) -> None:
    world.rule(world.channel())
    event = world.failed_job()
    world.happen(event)
    world.post = world.new_post()  # the app was closed before the minute was over
    world.happen(event)
    world.later()
    assert len(world.sent) == 1
    world.post = world.new_post()
    world.happen(event)
    world.later(hours=3)
    assert len(world.sent) == 1


def test_two_rules_for_the_same_place_are_one_message(world: World) -> None:
    channel_id = world.channel()
    world.rule(channel_id)
    world.rule(channel_id, project_id=world.project_id)
    world.happen(world.failed_job())
    world.later()
    assert len(world.sent) == 1
    assert "1 training" not in world.bodies[0]["text"]
    assert "times" not in world.bodies[0]["text"]


def test_a_message_on_its_way_during_a_crash_is_not_sent_again_by_itself(world: World) -> None:
    world.rule(world.channel())
    world.happen(world.failed_job())
    world.answer = KeyboardInterrupt()  # type: ignore[assignment]

    def crash(request: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    world.security.egress.respond = crash
    with pytest.raises(KeyboardInterrupt):
        world.later()
    assert world.states() == ["sending"]

    world.answer = httpx.Response(200)
    world.security.egress.respond = world._respond
    world.post = world.new_post()
    world.post.catch_up()
    world.later(hours=1)
    assert (world.sent, world.states()) == ([], ["unclear"])
    found = world.post.messages(PageRequest(), only_not_delivered=True).items
    assert found[0][0].error == "The app stopped while it sent this message."

    world.post.send_again(found[0][0].id)  # a person has looked
    world.later()
    assert (len(world.sent), world.states()) == (1, ["sent"])


def test_a_webhook_gets_it_again_with_the_same_id_after_a_crash(world: World) -> None:
    world.rule(world.channel(ChannelKind.WEBHOOK))
    world.happen(world.failed_job())
    world.answer = httpx.ReadTimeout("slow")
    world.later()
    world.answer = httpx.Response(204)
    world.later(minutes=1)
    first, second = world.sent
    assert first.headers["webhook-id"] == second.headers["webhook-id"]
    assert json.loads(first.content)["data"] == json.loads(second.content)["data"]
    assert world.states() == ["sent"]


def test_what_happened_while_the_app_was_closed_is_told_later(world: World) -> None:
    world.rule(world.channel())
    newest = events.hub().newest
    job = world.failed_job()
    events.publish(job.topic, job.data)
    deadline = clock.monotonic() + 5
    while not events.hub().since(newest, ["jobs"]) and clock.monotonic() < deadline:
        clock.sleep(0.02)
    world.post = world.new_post()
    world.post.catch_up()
    world.post.look()
    world.later()
    assert len(world.sent) == 1


def test_when_the_events_are_gone_it_looks_at_what_is_open(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.rule(world.channel())
    world.now.go_on(hours=30)
    world.failed_job()
    monkeypatch.setattr(events.Hub, "since", lambda *_: None)
    world.post.catch_up()
    world.later()
    assert len(world.sent) == 1


# --- Who, what and when -----------------------------------------------------------------------------


def test_a_rule_covers_its_project_and_its_kinds_only(world: World) -> None:
    other = world.projects.create_project(a_project("Sample: Service")).id
    channel_id = world.channel()
    world.rule(channel_id, project_id=other)
    world.happen(world.failed_job())
    world.later()
    assert world.sent == []

    world.rule(channel_id, about=[About.BUDGET])
    world.happen(world.failed_job())
    world.later()
    assert world.sent == []

    world.happen(world.failed_job(project_id=other, payload={}))
    world.later()
    assert "Sample: Service: A training run failed." in world.bodies[0]["text"]


def test_a_new_rule_sends_nothing_that_is_older_than_itself(world: World) -> None:
    old = world.failed_job()
    world.now.go_on(minutes=5)
    world.rule(world.channel())
    world.happen(old)
    world.later()
    assert world.sent == []


def test_the_practice_project_sends_nothing(world: World, client: TestClient) -> None:
    world.rule(world.channel())
    made = client.post("/api/v1/projects/sample").json()
    world.happen(world.failed_job(project_id=made["project_id"], payload={}))
    world.later()
    assert world.sent == []


def test_what_is_settled_before_the_message_goes_out_is_left_out(world: World) -> None:
    world.now.at = utc_now() - timedelta(hours=1)
    world.rule(world.channel())
    event, gate_id = world.gate()
    world.happen(event)
    registry.get(Gates).withdraw_gate(gate_id, reason="Not wanted any more.")
    world.later()
    assert world.sent == []
    with db.read_session() as session:
        (row,) = session.scalars(sa.select(DeliveryRow))
        assert row.left_out_because == "not needed any more"


def test_a_person_who_has_left_the_project_gets_nothing_more(
    server: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(server, tmp_path, monkeypatch) as (mail, channel_id):
        server.rule(channel_id, person_id="dana", project_id=server.project_id)
        server.happen(server.failed_job())
        assert isinstance(server.people, Company)
        server.people.gone.add("dana")  # after the event, and before the message
        server.later()
        server.happen(server.failed_job())
        server.later(minutes=20)
        assert mail.letters == []


def test_a_person_who_leaves_while_the_channel_is_broken_gets_nothing(
    server: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(server, tmp_path, monkeypatch) as (mail, channel_id):
        server.rule(channel_id, person_id="dana")
        server.happen(server.failed_job())
        mail.is_busy = True
        server.later()
        assert server.states() == ["waiting"]
        mail.is_busy = False
        assert isinstance(server.people, Company)
        server.people.gone.add("dana")
        server.later(hours=1)
        assert (mail.letters, server.states()) == ([], ["ended"])


def test_without_its_rule_nothing_goes_out(world: World) -> None:
    rule_id = world.rule(world.channel())
    world.happen(world.failed_job())
    world.settings.delete_rule(rule_id)
    world.later()
    assert world.sent == []


def test_quiet_hours_and_the_daily_summary() -> None:
    berlin = "Europe/Berlin"  # one hour before UTC in winter
    night = When(time_zone=berlin, quiet_from=at_time(22), quiet_until=at_time(7))
    late = datetime(2026, 12, 1, 21, 30, tzinfo=UTC)  # 22:30 there
    assert due(late, night) == datetime(2026, 12, 2, 6, tzinfo=UTC)
    early = datetime(2026, 12, 2, 5, 58, tzinfo=UTC)
    assert due(early, night) == datetime(2026, 12, 2, 6, tzinfo=UTC)
    assert due(NOON, night) == NOON + timedelta(minutes=1)
    lunch = When(time_zone=berlin, quiet_from=at_time(12), quiet_until=at_time(14))
    assert due(NOON, lunch) == datetime(2026, 12, 1, 13, tzinfo=UTC)

    daily = When(
        time_zone=berlin, summary_at=at_time(8), quiet_from=at_time(7), quiet_until=at_time(9)
    )
    assert due(NOON, daily) == datetime(2026, 12, 2, 7, tzinfo=UTC)
    # The clocks go forward in the night to 29 March 2026: 8:00 there is then 6:00 UTC.
    before = datetime(2026, 3, 28, 12, tzinfo=UTC)
    assert due(before, daily) == datetime(2026, 3, 29, 6, tzinfo=UTC)
    # And 02:30 does not exist in that night.
    gap = When(time_zone=berlin, summary_at=at_time(2, 30))
    assert due(before, gap) == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def test_the_daily_summary_is_one_message_with_everything(world: World) -> None:
    world.rule(world.channel(), summary_at=at_time(8))
    for _ in range(4):
        world.happen(world.failed_job())
        world.later(hours=3)
    assert world.sent == []
    world.now.at = datetime(2026, 12, 2, 8, 0, 5, tzinfo=UTC)
    world.post.look()
    assert "4 times" in world.bodies[0]["text"]
    world.later(hours=1)
    assert len(world.sent) == 1


# --- When a service does not work -------------------------------------------------------------------


def test_a_service_that_does_not_answer_is_tried_again_and_shown(world: World) -> None:
    world.rule(world.channel())
    world.answer = httpx.ConnectError("no")
    world.happen(world.failed_job())
    world.later()
    row = world.channel_row()
    # The page of the channels shows it from the first failure on, which is after about a minute.
    assert row.failing_since == NOON + timedelta(minutes=1)
    assert (row.error, row.is_stopped) == ("hooks.example.com did not answer.", False)
    assert [
        one[0].state for one in world.post.messages(PageRequest(), only_not_delivered=True).items
    ] == ["waiting"]

    tries = []
    for _ in range(60 * 8):
        before = len(world.sent)
        world.later(minutes=1)
        if len(world.sent) > before:
            tries.append(int((world.now() - NOON).total_seconds() / 60))
    assert tries[:7] == [2, 4, 8, 16, 32, 64, 124]  # after 1, 2, 4, 8, 16, 32 and 60 minutes

    world.answer = httpx.Response(200)
    world.later(hours=1)
    row = world.channel_row()
    assert (world.states(), row.failing_since, row.error) == (["sent"], None, None)


def test_after_a_day_it_gives_up_and_a_person_can_send_it_again(world: World) -> None:
    world.rule(world.channel())
    world.answer = httpx.Response(503)
    world.happen(world.failed_job())
    world.later()
    for _ in range(26):
        world.later(hours=1)
    assert world.states() == ["failed"]
    tried = len(world.sent)
    world.later(hours=5)
    assert len(world.sent) == tried
    (item,) = world.post.messages(PageRequest(), only_not_delivered=True).items
    assert item[0].error == "hooks.example.com has a problem (error 503)."
    world.answer = httpx.Response(200)
    world.post.send_again(item[0].id)
    world.post.look()
    assert world.states() == ["sent"]


@pytest.mark.parametrize(
    ("status", "text", "words"),
    [
        (404, "no_service", "Slack has switched this webhook off, or it was removed."),
        (410, "channel_is_archived", "The Slack channel is archived."),
        (403, "", "hooks.example.com does not let the app in (error 403)."),
        (302, "", "hooks.example.com sends the app to another address."),
        (400, "invalid_payload", "hooks.example.com does not take the message (error 400)."),
    ],
)
def test_a_service_that_needs_a_person_is_not_tried_again(
    world: World, status: int, text: str, words: str
) -> None:
    channel_id = world.channel()
    world.rule(channel_id)
    world.answer = httpx.Response(status, text=text, headers={"location": "https://evil.example"})
    world.happen(world.failed_job())
    world.later()
    world.later(hours=5)
    row = world.channel_row()
    assert (len(world.sent), row.is_stopped, row.error) == (1, True, words)

    world.answer = httpx.Response(200)
    draft = ChannelDraft(kind=ChannelKind.SLACK, name="Repaired", url=Secret(HOOK))
    world.settings.change_channel(channel_id, draft)
    world.post.look()
    assert world.states() == ["sent"]


def test_too_many_messages_wait_as_long_as_the_service_says(world: World) -> None:
    world.rule(world.channel())
    world.answer = httpx.Response(429, headers={"retry-after": "1200"})
    world.happen(world.failed_job())
    world.later()
    world.later(minutes=19)
    assert len(world.sent) == 1
    world.later(minutes=1)
    assert len(world.sent) == 2
    assert wait_after(30) == timedelta(hours=1)


def test_teams_says_too_many_in_a_good_answer(world: World) -> None:
    world.rule(world.channel(ChannelKind.TEAMS))
    world.answer = httpx.Response(
        200,
        text="Webhook message delivery failed with error: Microsoft Teams endpoint returned HTTP error 429",
    )
    world.happen(world.failed_job())
    world.later()
    assert world.states() == ["waiting"]
    assert world.channel_row().error == "hooks.example.com has too many messages now."


def test_a_broken_service_does_not_hold_up_another(world: World) -> None:
    broken, fine = world.channel(), world.channel(ChannelKind.TEAMS, f"{HOOK}/fine")
    world.rule(broken)
    world.rule(fine)

    def respond(request: httpx.Request) -> httpx.Response:
        world.sent.append(request)
        if not request.url.path.endswith("fine"):
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200)

    world.security.egress.respond = respond
    world.happen(world.failed_job())
    world.later()
    assert sorted(world.states()) == ["sent", "unclear"]


def test_a_slow_service_never_slows_down_the_work(played: FakeSecurity, client: TestClient) -> None:
    """With the real thread of the module, and a service that takes a second."""
    started, ended = [], []

    def slow(request: httpx.Request) -> httpx.Response:
        started.append(clock.monotonic())
        clock.sleep(1.0)
        ended.append(clock.monotonic())
        return httpx.Response(200)

    played.egress.respond = slow
    made = client.post(
        f"{API}/channels",
        json={"kind": "slack", "name": "Slow", "url": HOOK, "allow": "hooks.example.com:443"},
    ).json()["channel"]
    client.post(f"{API}/rules", json={"channel_id": made["id"], "about": ["failure"]})
    post = service.current().post
    now = utc_now()
    post._now = lambda: now + timedelta(minutes=2)
    with db.session() as session:
        job_id = new_id()
        session.add(
            JobRow(
                id=job_id, kind="training.train", title="Sample", state="failed", payload={},
                attempt=1, interruptions=0, failures=1, seconds=1.0, created_at=now, changed_at=now,
                finished_at=now + timedelta(seconds=5),
            )
        )  # fmt: skip
        jobs.tell_about(job_id, "training.train", "failed", None)
    deadline = clock.monotonic() + 10
    while not started and clock.monotonic() < deadline:
        clock.sleep(0.02)
    assert started, "the message never went out"
    begin = clock.monotonic()
    assert client.get("/api/v1/projects").status_code == 200
    assert clock.monotonic() - begin < 0.8
    assert ended == [] or ended[0] > begin


# --- The address of a service -----------------------------------------------------------------------


def test_an_address_that_nobody_allowed_is_refused_until_the_user_says_yes(
    client: TestClient, workspace: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With a proxy nobody asks for the address of the name, and without one nobody knows it.
    egress = registry.get(Security).egress
    monkeypatch.setattr(egress, "_look_up", lambda host, port: ["93.184.215.14"])
    body = {"kind": "webhook", "name": "Our program", "url": "https://program.example.com/in"}
    refused = client.post(f"{API}/channels", json=body)
    assert (refused.status_code, refused.json()["code"]) == (
        403,
        "projects.message_address_not_allowed",
    )
    assert "program.example.com:443" in refused.json()["detail"]
    made = client.post(f"{API}/channels", json=body | {"allow": "program.example.com:443"})
    assert made.status_code == 201
    assert made.json()["signing_key"].startswith("whsec_")
    assert "/in" not in client.get(f"{API}/channels").text


def test_an_address_inside_the_network_needs_a_second_yes(world: World) -> None:
    world.security.egress.names["inside.example.com"] = ["10.0.0.5"]
    draft: dict[str, Any] = {
        "kind": ChannelKind.WEBHOOK,
        "name": "Inside",
        "url": Secret("https://inside.example.com/admin"),
        "allow": "inside.example.com:443",
    }
    with pytest.raises(AddressInsideError, match="inside your network"):
        world.settings.add_channel(ChannelDraft(**draft))
    assert world.security.egress.rules() == []
    made = world.settings.add_channel(ChannelDraft(**draft, allow_internal=True))
    assert made.row.name == "Inside"


def test_a_name_that_later_leads_inside_the_network_is_refused(world: World) -> None:
    world.rule(world.channel())
    world.security.egress.names["hooks.example.com"] = ["169.254.169.254"]
    world.happen(world.failed_job())
    world.later()
    assert (world.sent, world.channel_row().is_stopped) == ([], True)


def test_the_app_never_follows_a_yes_to_another_address(world: World) -> None:
    draft = ChannelDraft(
        kind=ChannelKind.SLACK, name="Sample", url=Secret(HOOK), allow="other.example.com:443"
    )
    with pytest.raises(AddressNotAllowedError):
        world.settings.add_channel(draft)
    assert world.security.egress.rules() == []


@pytest.mark.parametrize("url", ["ftp://example.com/x", "hooks.example.com", "https://", " "])
def test_something_else_than_a_web_address(world: World, url: str) -> None:
    with pytest.raises(SettingsError):
        world.settings.add_channel(
            ChannelDraft(kind=ChannelKind.SLACK, name="Sample", url=Secret(url))
        )


def test_a_webhook_can_check_who_sent_it(world: World) -> None:
    world.rule(world.channel(ChannelKind.WEBHOOK))
    world.happen(world.failed_job())
    world.later()
    (sent,) = world.sent
    assert world.key is not None
    key = base64.b64decode(world.key.removeprefix("whsec_"))
    assert len(key) == 32
    text = f"{sent.headers['webhook-id']}.{sent.headers['webhook-timestamp']}.".encode()
    right = base64.b64encode(hmac.new(key, text + sent.content, hashlib.sha256).digest()).decode()
    assert sent.headers["webhook-signature"] == f"v1,{right}"


# --- What stands in a message -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", [ChannelKind.SLACK, ChannelKind.TEAMS, ChannelKind.WEBHOOK])
def test_no_message_holds_the_text_of_a_document(world: World, kind: ChannelKind) -> None:
    world.rule(world.channel(kind))
    world.happen(world.failed_job())
    world.later()
    text = world.sent[0].content.decode()
    assert "knee" not in text
    assert "Letter to" not in text
    with db.read_session() as session:
        kept = session.scalars(sa.select(HappeningRow)).one()
        assert "knee" not in f"{kept.title}{kept.reason}{kept.path}"


def test_every_kind_of_gate_and_alert_has_a_sentence() -> None:
    assert set(what.APPROVALS) == set(GateKind)
    general = what.alert("something new")[1]
    assert all(what.alert(kind)[1] != general for kind in AlertKind)
    drift = {kind for kind in AlertKind if what.alert(kind)[0] is About.DRIFT}
    assert drift == {AlertKind.WORSE, AlertKind.INPUTS_CHANGED, AlertKind.QUALITY_FELL}
    assert what.expensive("passage") != what.expensive("share") == what.expensive("something new")


def _some(name: str) -> content.Content:
    one = Happening(
        key="x", about=About.FAILURE, title="A training run failed", reason="", path="/training/1",
        at=NOON,
    )  # fmt: skip
    return content.compose([(one, name)], person="", time_zone="Europe/Berlin")


def test_a_name_cannot_change_how_a_message_looks() -> None:
    name = "<!channel> *Sample* & <https://evil.example|here> [x](https://evil.example)"
    slack = content.as_slack(_some(name), "https://models.example.com")["text"]
    assert "<!channel>" not in slack
    assert "<https://evil" not in slack
    teams = json.dumps(content.as_teams(_some(name), "https://models.example.com"))
    assert "[x](https" not in teams
    mail = content.as_text(_some("Sample"), None)
    assert "2026-12-01 13:00 (Europe/Berlin)" in mail
    assert "nx-finetuningapp://open?path=%2Ftraining%2F1" in mail
    assert "If the link does not open, look under “Home”." in mail


def test_a_message_with_very_many_places_says_how_many_are_left_out() -> None:
    items = [
        (
            Happening(
                key=str(number), about=About.FAILURE, title="A job failed", reason="", path="/",
                at=NOON,
            ),
            f"Sample {number}",
        )
        for number in range(30)
    ]  # fmt: skip
    made = content.compose(items, person="", time_zone="UTC")
    assert (len(made.lines), made.left_out) == (20, 10)
    assert "There are 10 more" in content.as_text(made, None)
    assert made.subject == "Nx FineTuningApp: 30 failures"
    assert content.Content.from_json(json.loads(json.dumps(made.as_json()))) == made


def test_the_page_behind_a_link_says_nothing_about_it(client: TestClient) -> None:
    answer = client.get(f"{API}/open")
    assert answer.status_code == 200
    assert "Ask the admin of your team server for the app" in answer.text
    policy = answer.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    script = answer.text.partition("<script>")[2].partition("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in policy


# --- Email ------------------------------------------------------------------------------------------


def _mail(world: World, folder: Path, monkeypatch: pytest.MonkeyPatch, **more: Any) -> Any:
    from contextlib import contextmanager

    @contextmanager
    def opened() -> Iterator[tuple[MailServer, str]]:
        certificate = make_certificate(folder)
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
        with running(certificate, from_the_start=bool(more.get("from_the_start"))) as mail:
            draft = mail_draft(mail, **more)
            world.security.egress.allow(
                "localhost", mail.port, EgressPurpose.NOTIFICATION, internal=True
            )
            yield mail, world.settings.add_channel(draft).row.id

    return opened()


def mail_draft(mail: MailServer, *, from_the_start: bool = False, password: str = "right") -> Any:
    return ChannelDraft(
        kind=ChannelKind.EMAIL,
        name="Sample mail",
        host="localhost",
        port=mail.port,
        security=MailSecurity.TLS if from_the_start else MailSecurity.STARTTLS,
        sender="app@example.com",
        user="app",
        password=Secret(password),
    )


def _read(letter: bytes) -> str:
    import email
    import email.policy

    read = email.message_from_bytes(letter, policy=email.policy.default)
    assert read["Auto-Submitted"] == "auto-generated"
    body = read.get_body(("plain",))
    assert body is not None
    return f"{read['Subject']}\n{body.get_content()}"


@pytest.mark.parametrize("from_the_start", [False, True])
def test_a_mail_is_never_said_without_encryption(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_the_start: bool
) -> None:
    with _mail(world, tmp_path, monkeypatch, from_the_start=from_the_start) as (mail, channel_id):
        world.rule(channel_id, person_name="Zoë Beispiel", address="zoe@example.com")
        world.happen(world.failed_job())
        world.later()
        (letter,) = mail.letters
        assert letter[1] == "zoe@example.com"
        assert "Zoë Beispiel, you get this" in _read(letter[2])
        assert mail.said_without_tls == ([] if from_the_start else ["EHLO", "STARTTLS"])
        assert set(mail.names) == {"example.com"}  # and not the name of this computer


def test_a_mail_server_without_encryption_gets_nothing(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(world, tmp_path, monkeypatch) as (mail, channel_id):
        mail.offers_tls = False
        with pytest.raises(SetupError, match="safe connection"):
            world.post.test(channel_id, "zoe@example.com")
        assert mail.letters == []
        assert "AUTH" not in mail.said_without_tls


def test_a_mail_server_that_nobody_can_trust_gets_nothing(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(world, tmp_path, monkeypatch) as (mail, channel_id):
        monkeypatch.delenv("SSL_CERT_FILE")
        with pytest.raises(SetupError, match="right mail server"):
            world.post.test(channel_id, "zoe@example.com")
        assert mail.letters == []


def test_a_wrong_password_is_tried_once_only(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(world, tmp_path, monkeypatch, password="wrong") as (mail, channel_id):
        world.rule(channel_id, person_name="Zoë", address="zoe@example.com")
        world.happen(world.failed_job())
        world.later()
        before = len(mail.said_without_tls)
        world.later(hours=3)
        assert len(mail.said_without_tls) == before
        assert world.channel_row().is_stopped
        assert "user name and password" in world.channel_row().error


def test_an_address_that_nobody_has_does_not_stop_the_others(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(world, tmp_path, monkeypatch) as (mail, channel_id):
        mail.unknown.add("gone@example.com")
        world.rule(channel_id, person_name="Gone", address="gone@example.com")
        world.rule(channel_id, person_name="Zoë", address="zoe@example.com")
        world.happen(world.failed_job())
        world.later()
        assert [letter[1] for letter in mail.letters] == ["zoe@example.com"]
        assert sorted(world.states()) == ["failed", "sent"]
        assert world.channel_row().failing_since is None


def test_a_break_after_the_text_is_not_sent_twice(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(world, tmp_path, monkeypatch) as (mail, channel_id):
        mail.breaks_after_text = True
        world.rule(channel_id, person_name="Zoë", address="zoe@example.com")
        world.happen(world.failed_job())
        world.later()
        world.later(hours=2)
        assert (len(mail.letters), world.states()) == (1, ["unclear"])


@pytest.mark.parametrize(
    "address", ["", "zoe", "a@b.example, c@d.example", "zoe@example.com\nBcc: x@evil.example"]
)
def test_only_one_plain_address(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    with (
        _mail(world, tmp_path, monkeypatch) as (_, channel_id),
        pytest.raises(SettingsError),
    ):
        world.rule(channel_id, person_name="Zoë", address=address)


def test_on_the_team_server_people_come_from_the_list(
    server: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _mail(server, tmp_path, monkeypatch) as (_, channel_id):
        with pytest.raises(SettingsError, match="from the list"):
            server.rule(channel_id, person_name="Zoë", address="zoe@example.com")
        with pytest.raises(SettingsError, match="no email address"):
            server.rule(channel_id, person_id="ben")


def test_the_people_of_the_team_server_come_from_the_login_service(workspace: Database) -> None:
    people = LoginPeople()
    # The desktop app knows nobody.
    assert (people.has_list, list(people.in_project(None))) == (False, [])
    assert (people.find("dana"), people.may_look("dana", None)) == (None, False)
    assert people.server_address() is None

    login = FakeIdentity()
    registry.current().provide(Identity, login)
    dana = login.add("Dana", Right.LOOK, email="dana@example.com")
    ben = login.add("Ben", Right.MANAGE)
    login.address = "https://models.example.com"
    assert people.in_project("a-project") == [dana]
    assert (people.find(dana.id), people.find("nobody")) == (dana, None)
    assert people.may_look(dana.id, "a-project")
    assert not people.may_look(ben.id, "a-project")
    assert people.server_address() == "https://models.example.com"


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_a_mail_through_the_real_guard_of_the_network(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, security: str
) -> None:
    certificate = make_certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    with running(certificate, from_the_start=security == "tls") as mail:
        body = {
            "kind": "email", "name": "Sample", "host": "localhost", "port": mail.port,
            "security": security, "sender": "app@example.com", "user": "app", "password": "right",
        }  # fmt: skip
        yes = {"allow": f"localhost:{mail.port}"}
        answers = [client.post(f"{API}/channels", json=body | more) for more in ({}, yes)]
        assert [answer.json()["code"] for answer in answers] == [
            "projects.message_address_not_allowed",
            "projects.message_address_inside",
        ]
        made = client.post(f"{API}/channels", json=body | yes | {"allow_internal": True})
        test = f"{API}/channels/{made.json()['channel']['id']}/test"
        assert client.post(test, json={"address": "zoe@example.com"}).status_code == 204
        assert [letter[1] for letter in mail.letters] == ["zoe@example.com"]


# --- The routes -------------------------------------------------------------------------------------


def test_the_way_through_the_routes(client: TestClient, played: FakeSecurity) -> None:
    played.egress.respond = lambda _request: httpx.Response(500)
    body = {"kind": "teams", "name": "Our team", "url": HOOK, "allow": "hooks.example.com:443"}
    channel = client.post(f"{API}/channels", json=body).json()["channel"]
    assert (channel["host"], channel["port"]) == ("hooks.example.com", 443)

    refused = client.post(f"{API}/channels/{channel['id']}/test", json={})
    assert (refused.status_code, refused.json()["code"]) == (502, "projects.message_test_failed")
    assert client.get(f"{API}/channels").json()[0]["failing_since"] is not None
    played.egress.respond = lambda _request: httpx.Response(202)
    assert client.post(f"{API}/channels/{channel['id']}/test", json={}).status_code == 204
    assert client.get(f"{API}/channels").json()[0]["failing_since"] is None

    rule = {
        "channel_id": channel["id"], "about": ["drift", "approval"], "time_zone": "Europe/Berlin",
        "quiet_from": "22:00", "quiet_until": "07:00",
    }  # fmt: skip
    made = client.post(f"{API}/rules", json=rule).json()
    assert (made["about"], made["quiet_from"]) == (["approval", "drift"], "22:00")
    changed = client.put(f"{API}/rules/{made['id']}", json=rule | {"about": ["budget"]}).json()
    assert changed["about"] == ["budget"]
    assert client.put(f"{API}/rules/{made['id']}", json=rule | {"about": []}).status_code == 422
    assert client.get(f"{API}/rules").json()["items"] == [changed]
    assert client.get(f"{API}/people").json() == {"has_list": False, "people": []}
    assert client.get(f"{API}/sent").json() == {"items": [], "next_cursor": None}
    assert client.delete(f"{API}/rules/{made['id']}").status_code == 204
    assert client.delete(f"{API}/channels/{channel['id']}").status_code == 204
    assert client.get(f"{API}/channels").json() == []
    assert played.secrets.list() == []
    actions = {action for action in played.audit.actions() if "message" in action}
    assert actions == {
        "projects.message_channel_added", "projects.message_channel_deleted",
        "projects.message_test_sent", "projects.message_rule_added",
        "projects.message_rule_changed", "projects.message_rule_deleted",
    }  # fmt: skip


def test_a_deleted_project_takes_its_rules_and_messages_along(world: World) -> None:
    world.rule(world.channel(), project_id=world.project_id)
    world.happen(world.failed_job())
    world.projects.delete_project(world.project_id, confirm_name="Sample: Claims")
    world.later()
    assert world.sent == []
    assert world.settings.rules(PageRequest()).items == []


def test_a_secret_that_is_gone_is_said_and_nothing_is_lost(world: World) -> None:
    channel_id = world.channel()
    world.rule(channel_id)
    world.security.secrets.lose(f"projects/message_channels/{channel_id}/url")
    world.happen(world.failed_job())
    world.later()
    row = world.channel_row()
    assert (row.is_stopped, row.error) == (
        True,
        "The address of “Sample slack” is not on this computer.",
    )
    assert world.states() == ["waiting"]
    with pytest.raises(SettingsError):
        world.post.test(channel_id, "")
