"""The time limit of an admin and a legal hold, for the decision log. Every entry is made up."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import func, select

from nx_engine.contracts.registry import Gates
from nx_engine.contracts.router import DecisionFilter
from nx_engine.contracts.security import AuditCategory, DataKind, Security, StoredItem
from nx_engine.core import registry as modules
from nx_engine.modules.router import service as router_service
from nx_engine.modules.router.models import (
    DecisionRow,
    ExplanationRow,
    LogHourRow,
    ShadowAnswerRow,
)
from nx_engine.modules.router.shadow_store import NewShadow

from .support import World
from .test_log import NOW, decision, item, rows_of

ONE, TWO = "project-1", "project-2"
SEPTEMBER, OCTOBER = datetime(2026, 9, 3, tzinfo=UTC), datetime(2026, 10, 31, 23, 59, tzinfo=UTC)
DECEMBER = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def three_months(world: World) -> None:
    """September as sums, October as single requests, December not over yet."""
    world.router.change_listen(17860, network_access=False)
    world.now = NOW
    only_here = decision(reason="Sample: only in October.")
    old = [item(1, SEPTEMBER), item(2, SEPTEMBER, project_id=TWO)]
    new = [item(3, OCTOBER, decision=only_here), item(4, OCTOBER, project_id=TWO), item(5, NOW)]
    world.router.store("start-1", old)
    world.router.ledger.catch_up()
    assert world.router.history.summarise() == 2
    world.router.store("start-1", new)
    world.router.ledger.catch_up()


def over(world: World, moment: datetime = NOW, project_id: str | None = ONE) -> list[StoredItem]:
    keeper = world.router.log_keeper
    return list(keeper.older_than(DataKind.LOG, moment, project_id=project_id))


def projects(world: World, table: type[DecisionRow | LogHourRow]) -> list[str]:
    with world.database.read_session() as session:
        return sorted(session.scalars(select(table.project_id)))


def test_a_month_goes_when_all_of_it_is_too_old(world: World) -> None:
    found = over(world)
    assert [(i.id, i.since) for i in found] == [
        (f"2026-09/{ONE}", datetime(2026, 10, 1, tzinfo=UTC)),
        (f"2026-10/{ONE}", datetime(2026, 11, 1, tzinfo=UTC)),
    ]
    assert {(i.kind, i.project_id) for i in found} == {(DataKind.LOG, ONE)}
    # The last request of October is older than this, and the month is not over.
    assert [i.id for i in over(world, datetime(2026, 11, 1, tzinfo=UTC))] == [f"2026-09/{ONE}"]
    assert (
        over(world, project_id="a project without requests") == over(world, project_id=None) == []
    )


def test_nothing_is_left_of_a_month(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nx_engine.modules.router.log_keeper.GROUP", 1)
    keeper = world.router.log_keeper
    tokens = {"input_tokens": 10, "output_tokens": 2}
    more = [item(6, OCTOBER, **tokens), item(7, OCTOBER, **tokens)]
    world.router.store("start-1", more)
    world.router.ledger.catch_up()
    assert rows_of(world, ExplanationRow) == 2
    booked = world.cost.entries().items
    assert len(booked) == 2
    for found in over(world):
        assert keeper.left_of(found)
        keeper.delete(found)
        assert keeper.left_of(found) == []
    assert over(world) == []
    # The other project and the newest month are still there.
    assert projects(world, DecisionRow) == [ONE, TWO]
    assert projects(world, LogHourRow) == [TWO]
    assert rows_of(world, ExplanationRow) == 1
    found_all = world.router.list_decisions(DecisionFilter(project_id=ONE)).items
    assert [e.at for e in found_all] == [NOW]
    records = [e for e in world.security.audit.entries if e.action == "router.log_deleted"]
    assert [(e.project_id, dict(e.details)) for e in records] == [
        (ONE, {"entries": 0, "month": "2026-09"}),
        (ONE, {"entries": 3, "month": "2026-10"}),
    ]
    assert {e.category for e in records} == {AuditCategory.CHANGE}
    # The costs are in the ledger, and they stay there.
    assert world.cost.entries().items == booked


def test_what_the_ledger_does_not_have_yet_stays(world: World) -> None:
    world.router.store("start-1", [item(6, OCTOBER)])
    assert [i.id for i in over(world)] == [f"2026-09/{ONE}"]
    world.router.ledger.catch_up()
    assert [i.id for i in over(world)] == [f"2026-09/{ONE}", f"2026-10/{ONE}"]


def test_answers_in_shadow_go_with_their_month(world: World) -> None:
    shadow = world.router.shadow_store.add(
        NewShadow(
            id="shadow-1",
            task="claims",
            model="target-1",
            target_id="target-1",
            target_name="Sample: Small",
            percent=10,
            line_id=None,
            limit=None,
            reason="Sample: made up.",
            ends_at=NOW,
            stops_model=False,
        )
    )
    about: dict[str, Any] = {"shadow_id": shadow.id, "target_id": "target-1", "at": OCTOBER}
    about |= {"is_answered": True, "calls_tools": False, "usage_estimated": False}
    with world.database.session() as session:
        for number, project_id in enumerate((ONE, ONE, TWO)):
            session.add(
                ShadowAnswerRow(
                    id=f"answer-{number}",
                    request_id=f"request-{number}",
                    project_id=project_id,
                    is_booked=number != 1,
                    **about,
                )
            )
    october = over(world)[-1]
    world.router.log_keeper.delete(october)
    with world.database.read_session() as session:
        left = session.scalars(select(ShadowAnswerRow.id).order_by(ShadowAnswerRow.id)).all()
    # The ledger does not have the second one yet, and the third is of another project.
    assert left == ["answer-1", "answer-2"]
    assert world.router.log_keeper.left_of(october) == ["1 answers in shadow, without a text."]


def test_a_legal_hold_stops_the_sums_of_one_project_only(world: World) -> None:
    world.now = datetime(2027, 6, 1, tzinfo=UTC)
    world.security.retention.holds[ONE] = ONE
    # The database refuses to delete what is under a hold, so nobody may ask it to.
    assert world.router.history.summarise() == 1
    assert projects(world, DecisionRow) == [ONE, ONE]
    del world.security.retention.holds[ONE]
    assert world.router.history.summarise() == 2
    with world.database.read_session() as session:
        assert session.scalar(select(func.count()).select_from(DecisionRow)) == 0


def test_the_app_knows_the_keeper(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router_service, "current", lambda: world.router)
    found: dict[type, object] = {Security: world.security, Gates: world.gates}
    monkeypatch.setattr(modules, "get", lambda contract: found[contract])
    router_service.start()
    assert world.security.retention.keepers == {"router": world.router.log_keeper}
