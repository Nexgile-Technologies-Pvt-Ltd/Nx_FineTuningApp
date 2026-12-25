"""Connections to model services: what may be entered, where the key goes, and the check."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest

from nx_engine.contracts.llm import EgressRefusedError, ModelNotAvailableError
from nx_engine.contracts.security import SecretNotFoundError, SecretStoreState
from nx_engine.modules.llm.connections import (
    Connection,
    ConnectionDraft,
    ConnectionNotFoundError,
    ConnectionNotValidError,
    OfferedModel,
)
from nx_engine.modules.llm.kinds import KINDS, ConnectionKind

from .stand_in import Reply, StandIn, openai_says, refuses
from .support import CLAUDE, OPEN, SMALL, World, ask
from .test_llm import JUDGE, TEACHER

DRAFT = ConnectionDraft(name="Claude", kind=ConnectionKind.ANTHROPIC, key="sample-key-0001")


@pytest.fixture
def server() -> Iterator[StandIn]:
    listed = {"data": [{"id": f"sample/{OPEN}"}, {"id": "sample/other"}]}
    with StandIn(Reply(body=listed)) as server:
        yield server


def draft_of(connection: Connection, **changes: object) -> ConnectionDraft:
    draft = ConnectionDraft(
        name=connection.name,
        kind=connection.kind,
        base_url=connection.base_url,
        path=connection.path,
        max_parallel=connection.max_parallel,
        models=connection.models,
    )
    return replace(draft, **changes)  # type: ignore[arg-type]


def test_a_known_service_needs_only_a_key(world: World) -> None:
    connection = world.connections.add(DRAFT)
    assert connection.base_url == KINDS[ConnectionKind.ANTHROPIC].base_url
    assert connection.path == "direct:anthropic"
    offered = {model.model_id: model.service_name for model in connection.models}
    assert offered[CLAUDE] == CLAUDE
    assert all(world.catalogue.get_model(m).provider == "anthropic" for m in offered)
    assert world.connections.list() == [connection] == [world.connections.get(connection.id)]
    assert world.secrets.get(connection.secret_name).reveal() == "sample-key-0001"
    assert world.audit.actions() == ["llm.connection_added"]
    assert "sample-key" not in repr(world.audit.entries) + repr(connection)


def test_every_known_service_has_models_in_the_catalogue() -> None:
    assert {kind.value for kind in KINDS} >= {"anthropic", "openai", "google", "xai"}
    assert all(info.source_url.startswith("https://") for info in KINDS.values())


def test_the_address_opens_only_when_the_user_says_so(world: World) -> None:
    closed = world.connections.add(DRAFT)
    assert world.connections.permission(closed) is None
    with pytest.raises(EgressRefusedError):
        world.llm.generate(ask(CLAUDE), JUDGE)
    opened = world.connections.change(closed.id, draft_of(closed, allow_address=True))
    (rule,) = world.egress.rules()
    assert world.connections.permission(opened) == rule
    assert (rule.host, rule.port, rule.internal) == ("api.anthropic.com", 443, False)
    world.connections.change(opened.id, draft_of(opened, name="Another name"))
    assert world.egress.rules() == [rule]
    world.connections.change(opened.id, draft_of(opened, allow_address=False))
    assert world.egress.rules() == []


def test_removing_or_moving_a_connection_closes_its_address(world: World) -> None:
    connection = world.connections.add(replace(DRAFT, allow_address=True))
    elsewhere = {"base_url": "https://other.example.com", "key": "another-key-02"}
    draft = draft_of(connection, allow_address=True, **elsewhere)
    world.connections.change(connection.id, draft)
    assert [rule.host for rule in world.egress.rules()] == ["other.example.com"]
    world.connections.remove(connection.id)
    assert world.egress.rules() == []


def test_an_address_stays_open_while_another_connection_uses_it(world: World) -> None:
    first = world.connections.add(replace(DRAFT, allow_address=True))
    second = world.connections.add(replace(DRAFT, name="Second"))
    world.connections.remove(first.id)
    assert world.connections.permission(second)


def test_removing_takes_the_key_along(world: World) -> None:
    connection = world.connections.add(DRAFT)
    world.connections.remove(connection.id)
    with pytest.raises(SecretNotFoundError):
        world.secrets.get(connection.secret_name)
    with pytest.raises(ConnectionNotFoundError):
        world.connections.get(connection.id)
    assert world.audit.actions()[-1] == "llm.connection_removed"


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "  "},
        {"name": "x" * 81},
        {"key": None},
        {"max_parallel": 0},
        {"max_parallel": 1000},
        {"models": ()},
        {"base_url": "api.anthropic.com"},
        {"base_url": "ftp://api.anthropic.com"},
        {"base_url": "https://user:pass@api.anthropic.com"},
        {"base_url": "https://api.anthropic.com/v1?key=1"},
        {"base_url": "https://api.anthropic.com:99999"},
        {"models": (OfferedModel(model_id="no-such-model", service_name="x"),)},
        {"models": (OfferedModel(model_id=CLAUDE, service_name=""),)},
        {"models": (OfferedModel(model_id=CLAUDE, service_name="../../files"),)},
        {"models": (OfferedModel(model_id=CLAUDE, service_name=CLAUDE),) * 2},
        {"models": (OfferedModel(model_id=OPEN, service_name="x"),)},
        {"kind": ConnectionKind.COMPATIBLE},
    ],
)
def test_what_cannot_be_right_is_refused(world: World, changes: dict[str, object]) -> None:
    with pytest.raises(ConnectionNotValidError) as error:
        world.connections.add(replace(DRAFT, **changes))  # type: ignore[arg-type]
    assert error.value.next_step
    assert world.connections.list() == []
    assert world.audit.entries == []


@pytest.mark.parametrize("name", [CLAUDE, CLAUDE.upper(), "claude-sonnet-5-6"])
def test_no_model_can_hide_behind_the_name_of_another(
    world: World, server: StandIn, name: str
) -> None:
    """Otherwise a locked teacher would pass the licence gate as an open model."""
    with pytest.raises(ConnectionNotValidError) as error:
        world.connect(server, models=(OfferedModel(model_id=OPEN, service_name=name),))
    assert "Claude" in error.value.detail


def test_a_model_may_have_its_own_repository_as_a_name(world: World, server: StandIn) -> None:
    repository = world.catalogue.get_model(OPEN).repository
    assert repository
    offered = OfferedModel(model_id=OPEN, service_name=repository)
    assert world.connect(server, models=(offered,)).models == (offered,)


def test_the_key_is_not_sent_to_a_new_place(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN)
    elsewhere = draft_of(connection, base_url="https://other.example.com/v1")
    with pytest.raises(ConnectionNotValidError):
        world.connections.change(connection.id, elsewhere)
    changed = world.connections.change(connection.id, replace(elsewhere, key="another-key-02"))
    assert changed.base_url == "https://other.example.com/v1"
    assert changed.created_at == connection.created_at
    assert world.secrets.get(connection.secret_name).reveal() == "another-key-02"


def test_changing_the_models_keeps_the_key(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN)
    models = (OfferedModel(model_id=SMALL, service_name="sample/small"),)
    changed = world.connections.change(connection.id, draft_of(connection, models=models))
    assert changed.models == models
    assert world.connections.get(connection.id).models == models
    assert world.connections.has_key(changed)
    with pytest.raises(ConnectionNotValidError):
        world.connections.change(connection.id, draft_of(connection, kind=ConnectionKind.OPENAI))


def test_a_server_of_the_user_may_work_without_a_key(world: World) -> None:
    with StandIn(openai_says("Hello")) as server:
        connection = world.connect(server, OPEN, key=None)
        assert not world.connections.has_key(connection)
        assert world.llm.generate(ask(), TEACHER).text == "Hello"
        assert "authorization" not in {name.lower() for name in server.requests[0].headers}


def test_a_key_that_is_gone_is_said_clearly(world: World) -> None:
    connection = world.connections.add(replace(DRAFT, allow_address=True))
    world.secrets.lose(connection.secret_name)
    assert not world.connections.has_key(connection)
    with pytest.raises(ModelNotAvailableError) as error:
        world.llm.generate(ask(CLAUDE), JUDGE)
    assert "key" in error.value.detail
    assert not world.connections.check(connection.id).works


def test_a_locked_store_keeps_nothing(world: World) -> None:
    world.secrets.state = SecretStoreState.LOCKED
    with pytest.raises(Exception, match="secret store"):
        world.connections.add(DRAFT)
    assert world.connections.list() == []


# --- the check -----------------------------------------------------------------


def test_the_check_asks_only_for_the_list(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN)
    assert world.connections.check(connection.id).works
    (request,) = server.requests
    assert (request.method, request.path, request.body) == ("GET", "/v1/models", None)


def test_the_check_names_the_models_that_are_not_there(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN, SMALL)
    found = world.connections.check(connection.id)
    assert found.works
    assert [model.model_id for model in found.missing] == [SMALL]
    assert found.next_step


def test_the_check_says_what_is_wrong(world: World) -> None:
    with StandIn(refuses(401, "invalid_api_key")) as server:
        connection = world.connect(server, OPEN)
        found = world.connections.check(connection.id)
    assert not found.works
    assert "key" in found.detail
    closed = world.connections.add(DRAFT)
    assert not world.connections.check(closed.id).works
