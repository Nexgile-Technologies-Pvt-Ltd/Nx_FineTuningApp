"""Rules for hard cases in the policy, and what the gateway gets of them."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from nx_gateway.familiar import unknown_share, words_of
from nx_gateway.settings import Check, Familiar

from nx_engine.contracts.datasets import Split
from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.router import ModelKind, RouteRequest
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.router.policy import (
    AnswerCheck,
    RoutingHardCase,
    RoutingPolicy,
)
from nx_engine.modules.router.policy_checks import FindingLevel
from nx_engine.modules.router.policy_words import ChangeOf
from nx_engine.modules.router.profiles import TRY_AGAIN_AFTER

from .support import World
from .test_policy import CLAIMS, CLAIMS_LINE, activate, findings, live_version, policy, rule, save


def hard(model: str, name: str = "Unsure", **values: Any) -> RoutingHardCase:
    signs: dict[str, Any] = (
        {} if values.keys() & {"checks", "unfamiliar"} else {"least_confidence": 0.6}
    )
    return RoutingHardCase(
        **{"id": name.lower().replace(" ", "-"), "name": name, "model": model} | signs | values
    )


@pytest.fixture
def strong(world: World) -> str:
    return world.add_model(name="Sample: Frontier", kind=ModelKind.FRONTIER)


def test_the_gateway_gets_the_rules_and_the_time_of_a_conversation(
    world: World, strong: str
) -> None:
    live_version(world)
    cases = hard(strong, tasks=(CLAIMS,), checks=(AnswerCheck.EMPTY,), least_confidence=0.7)
    activate(
        world, policy(rule("Claims", CLAIMS_LINE), hard_cases=(cases,), conversation_minutes=5)
    )
    given = world.router.snapshot().bundle.settings
    assert given.policy is not None
    (found,) = given.policy.hard_cases
    assert (found.to, found.least_confidence, found.checks) == (strong, 0.7, (Check.EMPTY,))
    assert given.policy.conversation_minutes == 5
    # The model of the rule is there, although no other rule and no agent names it.
    model = next(t for t in given.targets if t.id == strong)
    assert model.context_tokens == world.catalogue.get_model(OPEN_STUDENT_ID).context_length.value
    assert not world.router.target_use(strong).can_stop


def test_a_policy_from_before_hard_cases_still_works() -> None:
    old = RoutingPolicy.model_validate_json(json.dumps({"tasks": [{"name": CLAIMS}]}))
    assert (old.hard_cases, old.conversation_minutes) == ((), 60)


def test_problems_with_hard_cases_stop_a_draft(world: World, strong: str) -> None:
    gone = world.add_model(name="Sample: Gone")
    world.router.remove_target(gone)
    document = policy(
        hard_cases=(
            hard(strong, "No sign", least_confidence=None),
            hard(strong, "Wrong task", tasks=("Nobody knows it",)),
            hard(gone, "Gone"),
            hard(gone, "Gone").model_copy(update={"id": "another"}),
        )
    )
    problem = FindingLevel.PROBLEM
    found = {code: level for code, level in findings(world, document).items() if level is problem}
    assert found.keys() == {
        "router.policy_no_sign",
        "router.policy_unknown_value",
        "router.policy_model_removed",
        "router.policy_double",
    }


def test_a_stronger_model_without_tests_and_a_rule_too_many_are_a_warning(
    world: World, strong: str
) -> None:
    document = policy(
        hard_cases=(hard(strong, "All"), hard(strong, "Claims", tasks=(CLAIMS,))),
    )
    routing = world.router.routing
    texts = [f.text for f in routing.check(document) if f.level is FindingLevel.WARNING]
    assert any("has not passed the tests for “Claims triage”" in text for text in texts)
    assert (
        "The rule for hard cases “Claims” never decides, because “All” comes first for its tasks."
        in texts
    )
    # Two rules that share only some tasks both decide something.
    some = policy(hard_cases=(hard(strong, "Claims", tasks=(CLAIMS,)), hard(strong, "All")))
    assert "router.rule_never_decides" not in findings(world, some)


def test_the_words_say_what_happens(world: World, strong: str) -> None:
    every = hard(
        strong,
        least_confidence=0.6,
        checks=(AnswerCheck.EMPTY, AnswerCheck.NOT_JSON),
        unfamiliar=True,
    )
    one = hard(strong, "Claims", tasks=(CLAIMS,), checks=(AnswerCheck.TOOL_CALL,))
    words = world.router.routing.words(policy(hard_cases=(one, every), conversation_minutes=0))
    assert words.hard_cases["unsure"] == (
        "For every task, hard cases go to “Sample: Frontier”: an answer is not good enough when "
        "the model is less than 60% sure of it, it is empty or it is not the JSON that was asked "
        "for, and a question goes up at once when it is unlike the training data. A share above "
        "20% gives a warning."
    )
    assert words.hard_cases["claims"] == (
        "For the task “Claims triage”, hard cases go to “Sample: Frontier”: an answer is not good "
        "enough when it calls a tool in a wrong way. A share above 20% gives a warning."
    )
    assert words.conversation.startswith("Each question gets its model on its own")

    before = policy(hard_cases=(every, one))
    after = policy(
        hard_cases=(one, every.model_copy(update={"warn_above_percent": 30})),
        conversation_minutes=5,
    )
    changes = world.router.routing.compare(before, after).changes
    parts = [ChangeOf.HARD_CASE, ChangeOf.HARD_CASE, ChangeOf.CONVERSATION]
    assert [c.part for c in changes] == parts
    assert changes[1].text == "The order of the rules for hard cases is now “Claims” and “Unsure”."
    assert "until 60 minutes after" in changes[2].text or "until 1 hour after" in changes[2].text


def test_the_test_field_names_the_stronger_model(world: World, strong: str) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    agent = world.add_agent(strong)
    document = policy(rule("Claims", CLAIMS_LINE), hard_cases=(hard(strong),))
    routing = world.router.routing
    asked = RouteRequest(agent_id=agent, task=CLAIMS)
    found = routing.try_out(asked, policy=document)
    assert found.decision.target_id == LIVE_VERSION_ID
    assert found.hard_case is not None
    assert (found.hard_case.rule_name, found.hard_case.target_name) == (
        "Unsure",
        "Sample: Frontier",
    )
    assert found.hard_case.may_answer
    # For another agent, nothing has shown that this model can do the task.
    other = RouteRequest(agent_id=world.add_agent(CLAIMS_LINE), task=CLAIMS)
    refused = routing.try_out(other, policy=document).hard_case
    assert refused is not None
    assert not refused.may_answer
    assert "has not passed the tests" in refused.reason
    # The stronger model is the usual one of this request, so nothing goes up.
    assert routing.try_out(RouteRequest(agent_id=agent), policy=document).hard_case is None


# What the training data looks like


def familiar(world: World) -> Familiar | None:
    return world.router.targets.version(LIVE_VERSION_ID).target.familiar


def test_the_training_data_is_read_once_and_only_for_a_rule_that_needs_it(
    world: World, strong: str
) -> None:
    live_version(world)
    activate(world, policy(rule("Claims", CLAIMS_LINE)))
    world.router.learn_profiles()
    assert familiar(world) is None

    # A draft is enough, so that the profile is there when the rule counts.
    save(world, policy(rule("Claims", CLAIMS_LINE), hard_cases=(hard(strong, unfamiliar=True),)))
    world.router.learn_profiles()
    settings = world.router.snapshot().bundle.settings
    profile = next(t for t in settings.targets if t.id == LIVE_VERSION_ID).familiar
    assert profile is not None
    asked = world.datasets.rows[CHAT_VERSION_ID][0].messages[0].content
    assert asked is not None
    assert unknown_share(profile, words_of(asked)) == 0
    assert unknown_share(profile, words_of("Zebras juggle violet teapots underwater")) > 0.5
    state = world.router.targets.profiles.state(LIVE_VERSION_ID)
    in_training = [r for r in world.datasets.rows[CHAT_VERSION_ID] if r.split is Split.TRAIN]
    assert (state.is_ready, state.questions, state.problem) == (True, len(in_training), None)

    # It stays in the workspace, and the training data is not read again.
    world.datasets.rows[CHAT_VERSION_ID].clear()
    world.router = world.service()
    assert familiar(world) == profile
    world.router.learn_profiles()
    assert familiar(world) == profile
    made = [e for e in world.security.audit.entries if e.action == "router.profile_learned"]
    assert len(made) == 1


def test_a_version_with_little_training_data_has_no_profile(world: World, strong: str) -> None:
    live_version(world)
    del world.datasets.rows[CHAT_VERSION_ID][10:]
    save(world, policy(rule("Claims", CLAIMS_LINE), hard_cases=(hard(strong, unfamiliar=True),)))
    world.router.learn_profiles()
    state = world.router.targets.profiles.state(LIVE_VERSION_ID)
    assert not state.is_ready
    assert "are too few" in (state.problem or "")
    assert familiar(world) is None


def test_data_that_cannot_be_read_is_tried_again_later(world: World, strong: str) -> None:
    live_version(world)
    version = world.datasets.versions.pop(CHAT_VERSION_ID)
    save(world, policy(rule("Claims", CLAIMS_LINE), hard_cases=(hard(strong, unfamiliar=True),)))
    world.router.learn_profiles()
    profiles = world.router.targets.profiles
    assert "cannot be read" in (profiles.state(LIVE_VERSION_ID).problem or "")
    world.datasets.versions[CHAT_VERSION_ID] = version
    world.router.learn_profiles()
    assert not profiles.state(LIVE_VERSION_ID).is_ready
    world.now = utc_now() + TRY_AGAIN_AFTER + timedelta(minutes=1)
    world.router.learn_profiles()
    assert profiles.state(LIVE_VERSION_ID).is_ready
    assert familiar(world) is not None
