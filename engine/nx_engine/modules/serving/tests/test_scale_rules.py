"""What people set for the number of servers, what the budgets allow, and who is told. The GPUs,
the prices and the budgets are made up. The servers are stand-ins in real processes."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import Gpu
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Budget,
    BudgetScope,
    GroupBy,
    LedgerEntry,
    Spending,
)
from nx_engine.contracts.pricing import GpuPrice, GpuUsage, Money, PurchasePath
from nx_engine.contracts.projects import LineArchivedError, Outcome, Stage
from nx_engine.contracts.registry import Version
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.serving import (
    SCALING_TOPIC,
    EndpointState,
    Engine,
    ModelRef,
    Purpose,
)
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.modules.serving import vllm
from nx_engine.modules.serving.copies import Blocked, BlockedBy, Change, ChangeKind
from nx_engine.modules.serving.guard.rules import (
    GuardMode,
    Guardrails,
)
from nx_engine.modules.serving.scale_rules import ScaleRules, ScalingSettings
from nx_engine.modules.serving.scaling import Wish

from .support import eventually
from .test_chats import Desk
from .test_chats import desk as desk  # A fixture.
from .test_copies import FAST
from .test_guardrails import ASKS
from .test_lines import Town

DOLLAR = 1_000_000


def price(gpu: str = "sample-gpu-24-gb", dollars: int = 4) -> GpuPrice:
    return GpuPrice(
        id="01900000-0000-7000-8000-000000000999",
        path=PurchasePath.parse(THIS_COMPUTER),
        currency="USD",
        starts_on=date(2026, 1, 1),
        read_on=date(2026, 12, 1),
        source_url="https://example.com/made-up-prices",
        source_note="Made-up sample price",
        gpu=gpu,
        hourly_micros=dollars * DOLLAR,
    )


class Priced(Town):
    """A computer with three GPUs of $4 an hour."""

    def __init__(self, database: Database, folder: Path) -> None:
        super().__init__(database, folder, compute=FakeCompute(), engine=Engine.VLLM, pace=FAST)
        self.set_gpus(3)
        self.prices._gpu_prices = (price(),)

    @property
    def gpu(self) -> Gpu:
        return self.compute.probe().machine.gpus[0]

    def budget(self, dollars: int, scope: BudgetScope = BudgetScope.LINE) -> None:
        of = LINE if scope is BudgetScope.LINE else self.projects.get_line(LINE).project_id
        self.cost.set_budget(
            Budget(
                name="Made-up budget",
                scope=scope,
                scope_id=of,
                limit=Money(dollars * DOLLAR, "USD"),
                spending=Spending.INFERENCE,
            )
        )

    def ledger(self) -> list[LedgerEntry]:
        return [
            entry
            for entry in self.cost.entries(limit=200).items
            if isinstance(entry.entry.usage, GpuUsage)
        ]


@pytest.fixture
def town(workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Priced]:
    monkeypatch.setattr(vllm, "AT_ONCE", 2)
    made = Priced(workspace, tmp_path)
    yield made
    made.serving.lines.close()
    made.serving.guardrails.close()
    made.close()


# --- the settings ---


def test_settings_stay_and_are_in_the_activity_log(town: Priced) -> None:
    rules = town.scale_rules
    assert rules.get(LINE) == ScalingSettings()
    assert rules.wish([LINE]) is None
    saved = rules.save(LINE, ScalingSettings(least=1, most=3, limit_ms=1500))
    assert saved.changed_at
    assert saved.changed_by == town.security.identity.current().name
    assert rules.wish([LINE]) == Wish(least=1, most=3, limit_seconds=1.5)
    entry = town.security.audit.entries[-1]
    assert (entry.action, entry.object_id) == ("serving.scaling_changed", LINE)
    assert entry.details["most_before"] == 1
    assert entry.details["most"] == 3

    after_a_start = ScaleRules(
        town.database.session,
        town.database.read_session,
        projects=lambda: town.projects,
        security=lambda: town.security,
        cost=lambda: town.cost,
        pricing=lambda: town.prices,
        publish=town.publish,
        clock=town.now,
    )
    after_a_start.open()
    assert after_a_start.get(LINE) == saved


def test_an_archived_line_keeps_its_settings(town: Priced) -> None:
    line = town.projects.get_line(LINE)
    town.projects.lines[LINE] = replace(line, archived_at=utc_now())
    with pytest.raises(LineArchivedError):
        town.scale_rules.save(LINE, ScalingSettings(most=2))
    assert town.scale_rules.get(LINE).most == 1


def test_a_line_that_is_deleted_leaves_no_settings(town: Priced) -> None:
    town.scale_rules.save(LINE, ScalingSettings(most=2))
    keeper = town.serving.guardrails
    keeper.save(LINE, Guardrails(mode=GuardMode.ON, rules=[ASKS]), 0)
    town.serving.lines.delete_line(LINE)
    town.scale_rules.open()
    assert town.scale_rules.get(LINE).most == 1
    assert keeper.saved.all() == {}


# --- money ---


@pytest.mark.parametrize("scope", [BudgetScope.LINE, BudgetScope.PROJECT])
def test_the_budget_has_to_pay_for_an_hour(town: Priced, scope: BudgetScope) -> None:
    assert town.scale_rules.may_spend([LINE], town.gpu) is None  # There is no budget.
    town.budget(5, scope)
    assert town.scale_rules.may_spend([LINE], town.gpu) is None
    town.prices._gpu_prices = (price(dollars=6),)
    blocked = town.scale_rules.may_spend([LINE], town.gpu)
    assert blocked
    assert blocked.by is BlockedBy.BUDGET
    assert "Made-up budget" in blocked.reason
    assert blocked.next_step


def test_a_gpu_without_a_price_and_a_ledger_that_cannot_be_read(town: Priced) -> None:
    town.prices = FakePricing(gpu_prices=())
    assert town.scale_rules.gpu_name(town.gpu) == "sample-gpu-24-gb"
    assert town.scale_rules.may_spend([LINE], town.gpu) is None
    town.budget(1)
    # In the ledger, the time of the user's own GPU then costs nothing, so no budget minds.
    assert town.scale_rules.may_spend([LINE], town.gpu) is None
    town.prices = FakePricing(gpu_prices=(price(),))
    town.cost.readable = False
    assert town.scale_rules.may_spend([LINE], town.gpu)
    town.projects.lines.clear()  # Anything else that goes wrong stops no server.
    blocked = town.scale_rules.may_spend([LINE], town.gpu)
    assert blocked
    assert "could not be checked" in blocked.reason


def test_the_price_book_may_have_the_full_name(town: Priced) -> None:
    town.prices._gpu_prices = (price(town.gpu.name),)
    assert town.scale_rules.gpu_name(town.gpu) == town.gpu.name


# --- who is told ---


def test_the_owner_is_told_why_there_is_no_further_server(town: Priced) -> None:
    town.live(town.released("I am v1"))
    town.budget(3)
    town.scale_rules.save(LINE, ScalingSettings(most=2))
    with crowd(town) as statuses:
        eventually(lambda: f"{SCALING_TOPIC} {LINE}" in town.told, 15)
        found = town.serving.copies_of(town.serving.endpoints()[0].id)
        assert found
        assert found[1].blocked
        assert found[1].blocked.by is BlockedBy.BUDGET
    assert set(statuses) == {200}
    entry = town.projects.entries[-1].event
    assert entry.stage is Stage.SERVE
    assert entry.outcome is Outcome.FAILED
    assert entry.summary == "The model needs one more server and cannot get it."
    assert "Made-up budget" in (entry.reason or "")
    noted = next(e for e in town.security.audit.entries if e.action == "serving.scaled")
    assert noted.actor == THE_APP
    assert noted.details["blocked_by"] == "budget"
    assert town.serving.endpoints()[0].servers == 1


def test_every_change_is_in_the_log_of_the_line(town: Priced) -> None:
    no_gpu = Blocked(by=BlockedBy.NO_GPU, reason="No GPU is free.", next_step="Stop a model.")
    waited = "Questions waited."
    changes = [
        Change(kind=ChangeKind.ADDED, servers=2, why=waited, gpu="Sample GPU"),
        Change(kind=ChangeKind.REMOVED, servers=1, why="It was quiet.", gpu="Sample GPU"),
        Change(kind=ChangeKind.LOST, servers=1, why="It ended.", gpu="Sample GPU"),
        Change(kind=ChangeKind.BLOCKED, servers=1, why=waited, blocked=no_gpu),
        Change(kind=ChangeKind.ENOUGH, servers=1, why="It was quiet."),
    ]
    for change in changes:
        town.scale_rules.happened([LINE], change)
    said = [entry.event.summary for entry in town.projects.entries]
    assert said == [
        "The model runs on one more GPU. 2 servers answer now.",
        "The model needs one GPU less. 1 server answers now.",
        "A server of the model stopped by itself. 1 server answers now.",
        "The model needs one more server and cannot get it.",
        "The model keeps up again. 1 server answers now.",
    ]
    assert town.projects.entries[3].event.reason == (
        "Questions waited. No GPU is free. Stop a model."
    )
    town.security.audit.available = False
    town.scale_rules.happened([LINE], changes[0])  # The model goes on.


# --- the ledger ---


def test_the_time_of_every_gpu_belongs_to_the_line(town: Priced) -> None:
    town.live(town.released("I am v1"))
    town.scale_rules.save(LINE, ScalingSettings(least=2, most=2))
    eventually(lambda: town.serving.endpoints()[0].servers == 2, 15)
    time.sleep(2.2)
    town.serving.take_down(LINE)
    eventually(lambda: not town.servers())
    eventually(lambda: len(town.ledger()) >= 2, 15)
    entries = town.ledger()
    assert {entry.entry.scope.line_id for entry in entries} == {LINE}
    assert {entry.entry.item for entry in entries} == {"sample-gpu-24-gb"}
    assert town.cost.totals(GroupBy.LINE).rows
    assert all(entry.amount for entry in entries)


def test_a_small_model_is_paid_for_by_the_lines_that_ask_it(town: Priced) -> None:
    town.live(town.released("I am v1"))
    keeper = town.serving.guardrails
    keeper.open()
    keeper.save(LINE, Guardrails(mode=GuardMode.ON, rules=[ASKS]), 0)

    def small() -> Any:
        return next(
            (it for it in town.serving.endpoints() if it.purpose is Purpose.GUARDRAIL), None
        )

    eventually(lambda: small() is not None and small().state is EndpointState.READY, 20)
    assert town.serving.lines_of(small()) == [LINE]
    assert keeper.lines_of("another") == []


def test_a_test_that_starts_again_is_noted(town: Priced) -> None:
    town.controller._idle = timedelta(seconds=0.3)
    version: Version = town.adapter("I am a test")
    ref = ModelRef.version(version.id)
    chat = town.ready(town.serving.start(ref, Purpose.TEST_CHAT))
    eventually(lambda: town.serving.get(chat.id).state is EndpointState.SLEEPING, 15)
    town.controller._idle = timedelta(minutes=30)
    assert town.serving.start(ref, Purpose.TEST_CHAT).id == chat.id
    town.ready(chat)
    noted = [e for e in town.security.audit.entries if e.object_id == chat.id]
    assert [e.action for e in noted] == [
        "serving.model_started",
        "serving.model_stopped",
        "serving.model_started",
    ]
    assert [e.actor == THE_APP for e in noted] == [False, True, False]


# --- the routes ---


def test_the_routes(desk: Desk) -> None:
    version = desk.version()
    path = f"/lines/{version.line_id}/scaling"
    found = desk.call("GET", path)
    assert found["limits"] == {"least": 1, "most": 1, "limit_ms": None}
    assert (found["is_live"], found["servers"], found["p95_ms"]) == (False, [], None)

    for wrong in (
        {"least": 0, "most": 1},  # A live model never goes to zero.
        {"least": 3, "most": 2},
        {"least": 1, "most": 17},
        {"least": 1, "most": 2, "limit_ms": 5},
    ):
        desk.call("PUT", path, 422, json=wrong)
    changed = desk.call("PUT", path, json={"least": 1, "most": 2, "limit_ms": 2000})
    assert changed["limits"] == {"least": 1, "most": 2, "limit_ms": 2000}
    assert changed["changed_by"]
    assert "serving.scaling_changed" in desk.security.audit.actions()
    desk.call("GET", "/lines/01900000-0000-7000-8000-00000000dead/scaling", 404)

    desk.versions.allow(version.id)
    asked = desk.call(
        "POST", f"/lines/{version.line_id}/switch", 202, json={"version_id": version.id}
    )
    eventually(lambda: desk.call("GET", f"/switches/{asked['id']}")["ended_at"] is not None, 30)
    live = desk.call("GET", path)
    assert live["is_live"]
    assert live["places"] > 0
    assert [(it["gpu"], it["is_ready"]) for it in live["servers"]] == [(None, True)]
    assert live["blocked"] is None


# --- helpers ---


class crowd:
    """Six callers who ask again as soon as they have an answer."""

    def __init__(self, town: Priced) -> None:
        self.town = town
        self.over = threading.Event()
        self.statuses: list[int] = []
        self.threads = [threading.Thread(target=self.ask, daemon=True) for _ in range(6)]

    def ask(self) -> None:
        route = self.town.serving.route(LINE)
        assert route
        while not self.over.is_set():
            self.statuses.append(self.town.ask(route.endpoint, "write 0 0.1").status_code)

    def __enter__(self) -> list[int]:
        for thread in self.threads:
            thread.start()
        return self.statuses

    def __exit__(self, *_: object) -> None:
        self.over.set()
        for thread in self.threads:
            thread.join(20)
