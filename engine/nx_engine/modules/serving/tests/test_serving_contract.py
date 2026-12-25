"""The contract tests. They run against the fake, and against the real module
once it is there: add it to the `make` fixture."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from nx_engine.contracts.serving import (
    EndpointNotFoundError,
    EndpointState,
    Engine,
    ModelRef,
    NoRollbackError,
    NotReleasedError,
    OutsideCopy,
    PlaceKind,
    Purpose,
    RequestOutcome,
    RequestRecord,
    Serving,
    ServingError,
    StartFailedError,
    SwitchNotFoundError,
    SwitchState,
)
from nx_engine.fakes import serving as fake

LINE = "01900000-0000-7000-8000-000000000011"
FROM = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
UNTIL = FROM + timedelta(minutes=10)


@pytest.fixture(params=[fake.FakeServing], ids=["fake"])
def make(request: pytest.FixtureRequest) -> Callable[[], Serving]:
    factory: Callable[[], Serving] = request.param
    return factory


def test_it_offers_every_call(make: Callable[[], Serving]) -> None:
    assert isinstance(make(), Serving)


def test_unknown_ids_are_errors(make: Callable[[], Serving]) -> None:
    serving = make()
    for call in (serving.get, serving.stop, serving.wait_until_ready):
        with pytest.raises(EndpointNotFoundError):
            call("no such server")
    with pytest.raises(SwitchNotFoundError):
        serving.get_switch("no such switch")


def test_a_line_that_nothing_serves_has_no_route(make: Callable[[], Serving]) -> None:
    serving = make()
    assert serving.route(LINE) is None
    assert list(serving.routes()) == []
    with pytest.raises(NoRollbackError):
        serving.rollback(LINE)


def test_no_traffic_gives_no_figures(make: Callable[[], Serving]) -> None:
    stats = make().stats("version-1", FROM, UNTIL)
    assert stats.requests == 0
    assert stats.first_token is None
    assert stats.total is None


def test_a_reference_names_one_model() -> None:
    assert ModelRef.version("v").id == "v"
    assert ModelRef.base("b").id == "b"
    with pytest.raises(ValueError, match="either"):
        ModelRef()
    with pytest.raises(ValueError, match="either"):
        ModelRef(version_id="v", base_model_id="b")


def test_nothing_is_at_another_place_at_first(make: Callable[[], Serving]) -> None:
    assert list(make().outside_copies()) == []
    assert list(make().outside_copies(line_id=LINE)) == []


# The rest is about the fake only.


def test_a_copy_at_another_place_has_an_address_of_its_own() -> None:
    serving = fake.FakeServing()
    endpoint = replace(
        serving.start(ModelRef.version("version-1"), Purpose.TEST_CHAT),
        purpose=Purpose.PRODUCTION,
        engine=Engine.OTHER,
        line_id=LINE,
    )
    serving.outside[endpoint.id] = copy = OutsideCopy(
        id=endpoint.id,
        endpoint=endpoint,
        place=PlaceKind.BEDROCK,
        place_name="Sample account",
        region="eu-central-1",
        gpu="model-unit",
        price_path="own_gpu:aws-bedrock:eu-central-1",
    )
    assert list(serving.outside_copies()) == [copy]
    assert list(serving.outside_copies(line_id=LINE)) == [copy]
    assert list(serving.outside_copies(line_id="another line")) == []
    assert serving.route(LINE) is None  # It is no part of the serving here.


def test_a_test_never_looks_like_a_release() -> None:
    serving = fake.FakeServing(released=set())
    endpoint = serving.start(ModelRef.version("version-1"), Purpose.TEST_CHAT)
    assert endpoint.is_test
    assert endpoint.base_url.startswith("http://127.0.0.1:")
    assert endpoint.api_key not in repr(endpoint)
    with pytest.raises(NotReleasedError):
        serving.start(ModelRef.version("version-1"), Purpose.PRODUCTION)
    with pytest.raises(NotReleasedError):
        serving.start(ModelRef.base("base-1"), Purpose.PRODUCTION)


def test_starting_twice_gives_the_same_server() -> None:
    serving = fake.FakeServing()
    first = serving.start(ModelRef.base("base-1"), Purpose.EVALUATION)
    assert serving.start(ModelRef.base("base-1"), Purpose.EVALUATION) == first
    assert serving.stop(first.id).state is EndpointState.STOPPED
    assert serving.start(ModelRef.base("base-1"), Purpose.EVALUATION).id != first.id


def test_switch_and_rollback() -> None:
    serving = fake.FakeServing(released={"version-1", "version-2"})
    assert serving.switch(LINE, "version-1").state is SwitchState.DONE
    assert serving.switch(LINE, "version-2").from_version_id == "version-1"
    route = serving.route(LINE)
    assert route is not None
    assert (route.version_id, route.previous_version_id, route.revision) == (
        "version-2",
        "version-1",
        2,
    )
    with pytest.raises(ServingError, match="live"):
        serving.stop(route.endpoint.id)

    assert serving.rollback(LINE).is_rollback
    route = serving.route(LINE)
    assert route is not None
    assert (route.version_id, route.revision) == ("version-1", 3)
    with pytest.raises(NotReleasedError):
        serving.switch(LINE, "version-3")


def test_a_broken_version_never_gets_traffic() -> None:
    serving = fake.FakeServing(broken={"version-2"})
    serving.switch(LINE, "version-1")
    assert serving.switch(LINE, "version-2").state is SwitchState.FAILED
    route = serving.route(LINE)
    assert route is not None
    assert route.version_id == "version-1"
    endpoint = serving.start(ModelRef.version("version-2"), Purpose.TEST_CHAT)
    with pytest.raises(StartFailedError):
        serving.wait_until_ready(endpoint.id)


def test_without_room_for_two_the_user_is_asked() -> None:
    serving = fake.FakeServing(room_for_two=False)
    serving.switch(LINE, "version-1")
    asked = serving.switch(LINE, "version-2")
    assert asked.state is SwitchState.NEEDS_CONSENT
    assert serving.get_switch(asked.id) == asked
    assert serving.switch(LINE, "version-2", allow_break=True).state is SwitchState.DONE


def test_the_figures_come_from_the_raw_values() -> None:
    serving = fake.FakeServing()
    endpoint = serving.start(ModelRef.version("version-1"), Purpose.PRODUCTION)
    for n in range(1, 101):
        serving.record_request(
            RequestRecord(
                endpoint_id=endpoint.id,
                at=FROM + timedelta(seconds=n),
                agent="Sample agent",
                first_token_ms=float(n),
                total_ms=n * 10.0,
                outcome=RequestOutcome.OK,
            )
        )
    for outcome in (RequestOutcome.ERROR, RequestOutcome.CANCELLED):
        serving.record_request(
            RequestRecord(
                endpoint_id=endpoint.id,
                at=FROM,
                agent=None,
                first_token_ms=None,
                total_ms=99_999.0,
                outcome=outcome,
            )
        )
    stats = serving.stats("version-1", FROM, UNTIL)
    assert (stats.requests, stats.errors, stats.cancelled) == (102, 1, 1)
    assert stats.first_token is not None
    assert stats.total is not None
    assert (stats.first_token.p50_ms, stats.first_token.p95_ms) == (50.0, 95.0)
    assert (stats.first_token.requests, stats.total.requests) == (100, 100)
    assert [(use.agent, use.requests, use.cancelled) for use in stats.agents] == [
        ("Sample agent", 100, 0),
        (None, 2, 1),
    ]
    assert (stats.total.p50_ms, stats.total.p95_ms) == (500.0, 950.0)
