"""The availability of a team server, from the requests of agents (NFR-5, E02.5)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from nx_engine import agent_requests
from nx_engine.contracts.router import Decision, DecisionEntry, Result, Router
from nx_engine.core import availability, registry, server
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.modules import enabled_modules
from nx_engine.core.settings import Settings
from nx_engine.fakes.router import FakeRouter
from nx_engine.testing import PLAYED

SINCE, UNTIL = availability.month(2026, 12)


@pytest.fixture(autouse=True)
def _source(monkeypatch: pytest.MonkeyPatch) -> None:
    """As `__main__.py` does it for a server."""
    monkeypatch.setattr(availability, "_source", agent_requests.counted)


def ended(result: Result, target: str | None = "model-1", *, at: datetime = SINCE) -> DecisionEntry:
    decision = Decision(
        policy_version_id="policy-1",
        policy_number=1,
        agent_id="agent-1",
        task=None,
        rule_ids=(),
        candidates=(),
        reason="",
        target_id=target,
    )
    return DecisionEntry(
        id=new_id(), at=at, decision=decision, result=result, project_id="project-1"
    )


@pytest.fixture
def router(fakes: registry.Registry) -> FakeRouter:
    found = fakes.get(Router)  # type: ignore[type-abstract]
    assert isinstance(found, FakeRouter)
    return found


def test_the_figure_comes_from_the_requests_of_the_month(router: FakeRouter) -> None:
    router.entries = [
        *(ended(Result.ANSWERED) for _ in range(6)),
        *(ended(Result.ANSWERED_BY_FALLBACK, "model-2") for _ in range(2)),
        ended(Result.FAILED),
        ended(Result.INTERRUPTED),
        # These two are not our failures, and those at the end belong to other months.
        ended(Result.REFUSED, None),
        ended(Result.CANCELLED),
        ended(Result.FAILED, at=SINCE - timedelta(seconds=1)),
        ended(Result.FAILED, at=UNTIL),
    ]
    found = availability.report(SINCE, UNTIL)
    assert (found.router.answered, found.router.failed, found.left_out) == (8, 2, 2)
    assert found.router.share == 0.8
    assert {it.target_id: it.share for it in found.models} == {"model-1": 0.75, "model-2": 1.0}


def test_a_month_without_requests_has_no_figure(router: FakeRouter) -> None:
    router.entries = [ended(Result.REFUSED, None)]
    found = availability.report(SINCE, UNTIL)
    assert found.router.share is None
    assert (found.models, found.left_out) == ((), 1)


def test_the_months_follow_each_other() -> None:
    assert datetime(2026, 12, 1, tzinfo=UTC) == SINCE
    assert datetime(2027, 1, 1, tzinfo=UTC) == UNTIL
    assert availability.month(2027, 1)[0] == UNTIL


def test_the_server_shows_the_figure_with_its_formula(server_settings: Settings) -> None:
    played = PLAYED | {"router"}
    server_settings = replace(server_settings, disable_modules=played)
    server.migrate(server_settings, list(enabled_modules(frozenset(), played)))
    headers = {"Authorization": f"Bearer {server_settings.token}"}
    with TestClient(
        create_app(server_settings), "http://nx.example.com", headers=headers
    ) as client:
        for _ in range(100):
            if client.get("/health/ready").is_success:
                break
            time.sleep(0.1)
        router = registry.get(Router)  # type: ignore[type-abstract]
        assert isinstance(router, FakeRouter)
        router.entries = [*(ended(Result.ANSWERED) for _ in range(999)), ended(Result.FAILED)]
        address = "/api/v1/core/server/availability"
        said = client.get(address, params={"month": "2026-12"}).json()
        assert said["formula"] == "answered / (answered + failed)"
        assert said["router"]["availability"] == 0.999
        assert said["router"]["reaches_target"] is True
        assert said["since"] == "2026-12-01T00:00:00Z"
        assert client.get(address, params={"month": "2026-13"}).status_code == 422


def test_the_desktop_app_has_no_such_figure(client: TestClient) -> None:
    assert client.get("/api/v1/core/server/availability").status_code == 409
