"""Agents, addresses, keys and models."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.catalogue import LicenceDecision
from nx_engine.contracts.projects import ProjectNotFoundError
from nx_engine.contracts.router import (
    ModelKind,
    RouteRequest,
    RouterNotFoundError,
    TargetInUseError,
    TargetNotAllowedError,
)
from nx_engine.contracts.security import AuditUnavailableError
from nx_engine.contracts.serving import ModelRef, Purpose
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, UNKNOWN_TERMS_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router.agents import AgentNotAllowedError, AgentValues, KeyValues
from nx_engine.modules.router.api import list_targets
from nx_engine.modules.router.keys import digest_of
from nx_engine.modules.router.models import KeyRow

from .support import World


def test_the_address_stays_with_a_new_name_and_a_new_model(world: World) -> None:
    first, second = world.add_model(), world.add_model(name="Sample: Another")
    agent_id = world.add_agent(first)
    before = world.router.get_agent(agent_id)
    assert before.address == "http://127.0.0.1:17860/agents/sample-claims-agent/v1"
    world.router.change_agent(agent_id, AgentValues(name="Ein neuer Name", model=second))
    after = world.router.get_agent(agent_id)
    assert (after.name, after.address) == ("Ein neuer Name", before.address)


def test_an_address_is_never_used_again(world: World) -> None:
    first = world.router.get_agent(world.add_agent(None))
    world.router.archive_agent(first.id)
    second = world.router.get_agent(world.add_agent(None))
    assert second.address != first.address
    assert [a.id for a in world.router.list_agents()] == [second.id]


def test_a_name_without_latin_letters_still_gives_an_address(world: World) -> None:
    agent = world.router.add_agent(CLAIMS_PROJECT_ID, AgentValues(name="理赔助手"))
    assert agent.address.endswith("/agents/agent/v1")


def test_agents_of_two_projects_never_mix(world: World) -> None:
    here = world.add_agent(None, CLAIMS_PROJECT_ID)
    there = world.add_agent(None, SERVICE_PROJECT_ID)
    assert [a.id for a in world.router.list_agents(CLAIMS_PROJECT_ID)] == [here]
    assert [a.id for a in world.router.list_agents(SERVICE_PROJECT_ID)] == [there]


def test_wrong_agents_are_refused(world: World) -> None:
    with pytest.raises(AgentNotAllowedError):
        world.router.add_agent(CLAIMS_PROJECT_ID, AgentValues(name="  "))
    with pytest.raises(ProjectNotFoundError):
        world.router.add_agent("nope", AgentValues(name="Sample"))
    with pytest.raises(RouterNotFoundError):
        world.router.add_agent(CLAIMS_PROJECT_ID, AgentValues(name="Sample", model="nope"))
    assert world.router.list_agents() == []


def test_a_key_is_shown_once_and_only_its_digest_is_kept(world: World) -> None:
    info, key = world.router.add_key(world.add_agent(None))
    assert key.startswith("nx-")
    assert key.endswith(info.ending)
    with world.database.read_session() as session:
        row = session.get_one(KeyRow, info.id)
        assert row.digest == digest_of(key)
    assert digest_of(key) in world.stored()
    assert key not in world.stored()
    assert key not in repr(world.security.audit.search())


def test_a_revoked_key_and_the_keys_of_an_archived_agent_are_not_sent(world: World) -> None:
    agent_id = world.add_agent(None)
    first, _ = world.router.add_key(agent_id)
    second, _ = world.router.add_key(agent_id)
    world.router.revoke_key(first.id)
    assert [k.id for k in world.router.snapshot().bundle.settings.keys] == [second.id]
    world.router.archive_agent(agent_id)
    assert world.router.snapshot().bundle.settings.keys == ()


def test_a_key_cannot_end_in_the_past(world: World) -> None:
    with pytest.raises(AgentNotAllowedError):
        world.router.add_key(
            world.add_agent(None), KeyValues(expires_at=utc_now() - timedelta(days=1))
        )


def test_every_change_is_recorded_and_none_happens_without_the_log(world: World) -> None:
    world.router.routing.policies.active()
    model = world.add_model()
    agent_id = world.add_agent(model)
    info, _ = world.router.add_key(agent_id)
    world.router.revoke_key(info.id)
    world.router.change_agent(agent_id, AgentValues(name="New"))
    world.router.archive_agent(agent_id)
    world.router.remove_target(model)
    world.router.change_listen(18_000, network_access=True)
    assert world.security.audit.actions() == [
        "router.policy_activated",
        "router.model_added",
        "router.agent_added",
        "router.key_issued",
        "router.key_revoked",
        "router.agent_changed",
        "router.agent_archived",
        "router.model_removed",
        "router.gateway_changed",
    ]
    world.security.audit.available = False
    with pytest.raises(AuditUnavailableError):
        world.add_agent(None)
    assert world.router.list_agents() == []


# Models


def test_a_tuned_version_follows_its_line(world: World) -> None:
    old, new = LIVE_VERSION_ID, PASSED_VERSION_ID
    agent_id = world.add_agent(f"line:{CLAIMS_LINE_ID}")
    request = RouteRequest(agent_id=agent_id)
    nothing = world.router.decide(request)
    assert nothing.target_id is None
    assert nothing.candidates[0].reason == "No version of this model line is running."
    for version in (old, new):
        world.serving.switch(CLAIMS_LINE_ID, version)
        assert world.router.decide(request).target_id == version
        assert world.router.target_use(version).gets_new_requests
    assert world.router.target_use(old).can_stop
    world.serving.rollback(CLAIMS_LINE_ID)
    assert world.router.decide(request).target_id == old


def test_a_version_that_loses_its_release_gets_no_more_requests(world: World) -> None:
    world.serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    request = RouteRequest(agent_id=world.add_agent(f"line:{CLAIMS_LINE_ID}"))
    assert world.router.decide(request).target_id == LIVE_VERSION_ID
    world.registry.disallow(LIVE_VERSION_ID, "Sample: the release has ended.")
    decision = world.router.decide(request)
    assert decision.target_id is None
    assert decision.candidates[0].reason_code == "router.not_released"
    assert "has ended" in decision.candidates[0].reason


def test_a_model_for_test_chats_is_never_a_target(world: World) -> None:
    world.serving.start(ModelRef.version(LIVE_VERSION_ID), Purpose.TEST_CHAT)
    assert world.router.list_targets() == []


@pytest.mark.parametrize(
    "values",
    [
        {"kind": ModelKind.TUNED},
        {"name": " "},
        {"base_url": "ftp://models.example"},
        {"base_url": "https://user:password@models.example/v1"},
        {"region": "local"},
        {"price_path": "a friend"},
        {"price_path": "cloud_region:sample-cloud:eu-1", "region": None},
    ],
)
def test_a_model_with_wrong_details_is_refused(world: World, values: dict[str, Any]) -> None:
    with pytest.raises(TargetNotAllowedError) as caught:
        world.add_model(**values)
    assert caught.value.next_step
    assert world.router.list_targets() == []


def test_a_model_without_a_licence_or_an_allowed_address_is_never_asked(world: World) -> None:
    unknown = world.router.get_target(world.add_model(model_id=UNKNOWN_TERMS_ID))
    assert not unknown.ready
    assert unknown.not_ready_reason
    blocked = world.add_model("https://other.example/v1")
    world.security.egress.take_back(world.security.egress.rules()[-1].id)
    world.router.targets.forget_checks()
    request = RouteRequest(agent_id=world.add_agent(blocked))
    decision = world.router.decide(request)
    assert decision.target_id is None
    assert decision.candidates[0].reason_code == "router.address_not_allowed"


def test_what_to_know_about_the_terms_stands_beside_a_model_that_may_be_used(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = world.add_model()
    assert world.router.targets.warnings(model) == ()
    ask = world.catalogue.licence_check
    changed = "Sample: the terms changed, and this was there before, so it goes on."

    def warn(*args: Any, **options: Any) -> LicenceDecision:
        assert options["route_id"] == model, "the gate knows which entry was there before"
        return replace(ask(*args, **options), warnings=(changed,))

    monkeypatch.setattr(world.catalogue, "licence_check", warn)
    world.router.targets.forget_checks()
    assert world.router.decide(RouteRequest(agent_id=world.add_agent(model))).target_id == model
    assert world.router.targets.warnings(model) == (changed,)
    assert [shown.warnings for shown in list_targets(world.router)] == [[changed]]


def test_a_check_that_cannot_run_refuses(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_options: object) -> None:
        raise RuntimeError("Sample: the check is broken.")

    model = world.add_model()
    request = RouteRequest(agent_id=world.add_agent(model))
    assert world.router.decide(request).target_id == model
    for part, method, code in (
        (world.catalogue, "licence_check", "router.licence_not_checked"),
        (world.security.egress, "check", "router.address_not_checked"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(part, method, broken)
            world.router.targets.forget_checks()
            decision = world.router.decide(request)
            assert decision.target_id is None
            assert decision.candidates[0].reason_code == code
    world.serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    monkeypatch.setattr(world.registry, "can_serve", broken)
    line = RouteRequest(agent_id=world.add_agent(f"line:{CLAIMS_LINE_ID}"))
    assert world.router.decide(line).candidates[0].reason_code == "router.release_not_known"


def test_a_model_in_use_cannot_be_removed(world: World) -> None:
    model = world.add_model()
    agent_id = world.add_agent(model)
    with pytest.raises(TargetInUseError):
        world.router.remove_target(model)
    world.router.archive_agent(agent_id)
    world.router.remove_target(model)
    assert world.router.list_targets() == []


def test_the_key_of_a_service_goes_into_the_store_and_nowhere_else(world: World) -> None:
    model = world.add_model()
    world.add_agent(model)
    world.router.set_target_key(model, "sample-service-key-marker")
    bundle = world.router.snapshot().bundle
    assert [s.get_secret_value() for s in bundle.secrets.values()] == ["sample-service-key-marker"]
    assert "sample-service-key-marker" not in bundle.settings.model_dump_json()
    assert "sample-service-key-marker" not in repr(world.security.audit.search())
    # After a move to a new computer, the person has to enter it again.
    world.security.secrets.lose(f"router/{model}/api_key")
    world.router.targets.forget_checks()
    target = world.router.get_target(model)
    assert not target.ready
    assert "Enter it again" in (target.not_ready_reason or "")


def test_only_models_that_a_request_can_reach_are_sent(world: World) -> None:
    used, unused = world.add_model(), world.add_model(name="Sample: Unused")
    world.router.set_target_key(unused, "sample-service-key-marker")
    world.add_agent(used, data_class="personal")
    bundle = world.router.snapshot().bundle
    assert [t.id for t in bundle.settings.targets] == [used]
    assert bundle.secrets == {}
    assert bundle.settings.agents[0].data_class == "personal"


def test_a_model_brings_its_price(world: World) -> None:
    model = world.add_model(price_path=SAMPLE_DIRECT, model_id="sample-large")
    world.add_agent(model)
    price = world.router.snapshot().bundle.settings.targets[0].prices[0]
    answer = world.pricing.price("sample-large", SAMPLE_DIRECT, utc_now()).require()
    assert price.id == answer.id
    assert price.rates[0].input_micros == answer.rates[0].input_micros


def test_a_hosted_model_is_no_general_open_model(world: World) -> None:
    """Else the licence gate refuses each request to it, and nobody sees that in time."""
    with pytest.raises(TargetNotAllowedError, match="runs only at its provider") as refused:
        world.add_model(model_id=LOCKED_TEACHER_ID)
    assert "Frontier" in refused.value.next_step
    model = world.add_model(model_id=LOCKED_TEACHER_ID, kind=ModelKind.FRONTIER)
    assert world.router.get_target(model).kind is ModelKind.FRONTIER
