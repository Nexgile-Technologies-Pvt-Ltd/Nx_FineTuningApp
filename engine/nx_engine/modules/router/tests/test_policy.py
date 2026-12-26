"""The policy with its proofs, checks, versions and the comparison in words."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from nx_gateway.decide import Request, decide
from sqlalchemy import update

from nx_engine.contracts.evaluation import GateStatus, Subject
from nx_engine.contracts.router import (
    Decision,
    ModelKind,
    RouteRequest,
    RouterNotFoundError,
    TargetInUseError,
    Verdict,
)
from nx_engine.contracts.security import AuditUnavailableError
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router.agents import AgentValues, KeyValues
from nx_engine.modules.router.models import PolicyRow
from nx_engine.modules.router.policies import (
    PolicyChangedError,
    PolicyDamagedError,
    PolicyNotAllowedError,
    PolicyVersion,
)
from nx_engine.modules.router.policy import (
    RoutingChoice,
    RoutingFallback,
    RoutingHardCase,
    RoutingLimit,
    RoutingMatch,
    RoutingPolicy,
    RoutingRule,
    RoutingTask,
    RoutingTaskRule,
)
from nx_engine.modules.router.policy_checks import FindingLevel
from nx_engine.modules.router.policy_words import ChangeOf
from nx_engine.modules.router.routing import TaskNotForKeyError
from nx_engine.modules.router.targets import LINE

from .support import World

CLAIMS, FRAUD = "Claims triage", "Fraud check"
CLAIMS_LINE = LINE + CLAIMS_LINE_ID


def rule(name: str, *models: str, choose: str = "cheapest", **when: Any) -> RoutingRule:
    return RoutingRule(
        id=name.lower().replace(" ", "-"),
        name=name,
        when=RoutingMatch(**when),
        models=models,
        choose=RoutingChoice(choose),
    )


def policy(*rules: RoutingRule, **values: Any) -> RoutingPolicy:
    tasks = (
        RoutingTask(name=CLAIMS, line_id=CLAIMS_LINE_ID),
        RoutingTask(name=FRAUD, line_id=FRAUD_LINE_ID),
    )
    return RoutingPolicy(**({"tasks": tasks, "rules": rules} | values))


def save(world: World, document: RoutingPolicy) -> int:
    draft = world.router.routing.policies.draft()
    saved = world.router.routing.policies.save_draft(
        document, revision=draft.revision if draft else None
    )
    return saved.revision


def activate(world: World, document: RoutingPolicy, reason: str = "Sample") -> PolicyVersion:
    return world.router.activate_draft(revision=save(world, document), reason=reason)


def ask(world: World, agent_id: str, task: str | None = CLAIMS, **values: Any) -> Decision:
    return world.router.decide(RouteRequest(agent_id=agent_id, task=task, **values))


def live_version(world: World, version_id: str = LIVE_VERSION_ID) -> None:
    world.serving.switch(CLAIMS_LINE_ID, version_id, reason="Sample")


@pytest.fixture
def usual(world: World) -> str:
    return world.add_model(name="Sample: Frontier", kind=ModelKind.FRONTIER, region="us")


@pytest.fixture
def agent(world: World, usual: str) -> str:
    return world.add_agent(usual)


# Proof


def test_a_version_gets_the_task_that_it_passed_and_no_other(
    world: World, usual: str, agent: str
) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    activate(world, policy(rule("All tasks", CLAIMS_LINE)))
    claims, fraud, nothing = (ask(world, agent, task) for task in (CLAIMS, FRAUD, None))
    assert claims.target_id == LIVE_VERSION_ID
    proof = claims.candidates[0].evidence
    assert proof is not None
    assert (proof.task, proof.passed) == (CLAIMS, True)
    assert proof.evaluation_id
    assert (fraud.target_id, nothing.target_id) == (usual, usual)
    refused = next(c for c in fraud.candidates if c.target_id == LIVE_VERSION_ID)
    assert (refused.verdict, refused.reason_code) == (Verdict.REFUSED, "router.not_passed")


@pytest.mark.parametrize("status", [s for s in GateStatus if s is not GateStatus.PASSED])
def test_a_version_that_loses_its_gate_gets_no_more_traffic(
    world: World, usual: str, agent: str, status: GateStatus
) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    activate(world, policy(rule("Claims", CLAIMS_LINE)))
    assert ask(world, agent).target_id == LIVE_VERSION_ID
    world.evaluation.set_gate(LIVE_VERSION_ID, status)
    assert ask(world, agent).target_id == usual


def test_without_an_answer_about_the_tests_nothing_has_passed(
    world: World, usual: str, agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_version(world)
    model = world.add_model()
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    activate(world, policy(rule("Claims", CLAIMS_LINE, model)))

    def broken(*args: object, **options: object) -> None:
        raise RuntimeError("the tests cannot be read")

    monkeypatch.setattr(world.evaluation, "gate", broken)
    monkeypatch.setattr(world.evaluation, "list_runs", broken)
    world.router.targets.forget_checks()
    assert ask(world, agent).target_id == usual


def test_the_newest_run_of_an_open_model_decides(world: World, usual: str, agent: str) -> None:
    model = world.add_model()
    activate(world, policy(rule("Claims", model)))
    assert ask(world, agent).target_id == usual

    def run(subject: Subject, passed: int) -> None:
        world.evaluation.set_result("sample-open-student", passed=passed)
        world.evaluation.run(CLAIMS_TEST_SET_ID, subject)
        world.router.targets.forget_checks()

    # What was tested was the model together with a prompt that the agent may not send.
    run(Subject.with_prompt("sample-open-student", "Sample prompt"), 200)
    assert ask(world, agent).target_id == usual
    run(Subject.stock_model("sample-open-student"), 200)
    assert ask(world, agent).target_id == model
    assert ask(world, agent, FRAUD).target_id == usual

    # A run about general skills says nothing about this task.
    general = world.evaluation.add_general_set(CLAIMS_LINE_ID)
    world.evaluation.set_result("sample-open-student", passed=0)
    world.evaluation.run(general.id, Subject.stock_model("sample-open-student"))
    world.router.targets.forget_checks()
    assert ask(world, agent).target_id == model

    run(Subject.stock_model("sample-open-student"), 20)
    assert ask(world, agent).target_id == usual


# The decision, with the policy as a person writes it


def test_a_hard_limit_wins_over_the_price(world: World, usual: str, agent: str) -> None:
    here = world.add_model(name="Sample: In the EU", region="eu")
    cheap = world.add_model(
        name="Sample: Cheap", region="us", price_path=SAMPLE_DIRECT, model_id="sample-large"
    )
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    limit = RoutingLimit(
        id="personal",
        name="Personal data stays in the EU",
        when=RoutingMatch(data_classes=("personal",)),
        regions=("eu",),
    )
    activate(
        world,
        policy(
            rule("Claims", cheap, here),
            data_classes=("personal", "public"),
            regions=("eu", "us"),
            limits=(limit,),
        ),
    )
    for data_class in ("personal", None, "Personal"):  # Missing and misspelt are the strictest.
        decision = ask(world, agent, data_class=data_class)
        assert decision.target_id == here
        reasons = {c.target_id: c.reason_code for c in decision.candidates}
        assert reasons[cheap] == "router.region_not_allowed"
    tried = world.router.routing.try_out(RouteRequest(agent_id=agent, task=CLAIMS))
    assert tried.limit_names == ("Personal data stays in the EU",)
    refused = ask(world, agent, None, data_class="personal")
    assert refused.target_id is None
    assert "No model is allowed" in refused.reason


def test_the_same_request_and_policy_give_the_same_decision(world: World, agent: str) -> None:
    models = [world.add_model(name=f"Sample: {n}") for n in range(4)]
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    activate(world, policy(rule("Claims", *models), rule("Also claims", *models[:2])))
    first = ask(world, agent)
    assert first.rule_ids == ("claims", "also-claims")
    assert "1 more fit" in first.reason
    assert all(ask(world, agent) == first for _ in range(20))
    # A second engine, as after a restart.
    assert world.service().decide(RouteRequest(agent_id=agent, task=CLAIMS)) == first


def test_the_key_decides_and_not_the_agent(world: World, usual: str, agent: str) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    activate(world, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    only_fraud, _ = world.router.add_key(agent, KeyValues(tasks=(FRAUD,)))
    both, _ = world.router.add_key(agent, KeyValues(tasks=(FRAUD, CLAIMS)))
    routing, says_claims = world.router.routing, RouteRequest(agent_id=agent, task=CLAIMS)
    # A key for one task gives that task, whatever the agent says.
    tried = routing.try_out(says_claims, key_id=only_fraud.id)
    assert (tried.decision.task, tried.decision.target_id) == (FRAUD, usual)
    assert routing.try_out(says_claims, key_id=both.id).decision.target_id == LIVE_VERSION_ID
    with pytest.raises(TaskNotForKeyError):
        routing.try_out(RouteRequest(agent_id=agent, task="Something else"), key_id=both.id)
    with pytest.raises(PolicyNotAllowedError):
        world.router.add_key(agent, KeyValues(tasks=("Something else",)))
    with pytest.raises(PolicyNotAllowedError):
        routing.try_out(says_claims, key_id="nope")


def test_the_test_field_works_with_a_draft(world: World, usual: str, agent: str) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    sign = RoutingTaskRule(id="tools", task=CLAIMS, has_tools=True)
    draft = policy(rule("Claims", CLAIMS_LINE), task_rules=(sign,))
    routing, request = world.router.routing, RouteRequest(agent_id=agent)
    assert routing.try_out(request, has_tools=True).decision.target_id == usual
    tried = routing.try_out(request, has_tools=True, policy=draft)
    assert (tried.decision.task, tried.decision.target_id) == (CLAIMS, LIVE_VERSION_ID)
    assert tried.rule_names == ("Claims",)
    unknown = routing.try_out(RouteRequest(agent_id=agent, task="Nobody knows it"), policy=draft)
    assert unknown.unknown_task
    assert not world.router.list_decisions().items


# Versions


def test_there_is_always_a_version(world: World, usual: str, agent: str) -> None:
    decision = ask(world, agent)
    active = world.router.routing.policies.active()
    assert (decision.policy_version_id, decision.policy_number) == (active.id, 1)
    assert decision.target_id == usual


def test_a_draft_becomes_active_as_a_whole(world: World, agent: str) -> None:
    policies = world.router.routing.policies
    first = policies.active()
    document = policy(rule("Claims", world.add_model()))
    revision = save(world, document)
    assert policies.active() == first
    second = world.router.activate_draft(revision=revision, reason="  Claims go \n to our model ")
    assert (second.number, second.based_on, second.is_active) == (2, first.id, True)
    assert (second.author, second.reason) == ("Local user", "Claims go to our model")
    assert second.policy == document
    assert policies.draft() is None
    assert [v.number for v in policies.versions()] == [2, 1]
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.object_id) == ("router.policy_activated", second.id)
    assert (entry.details["number"], entry.details["number_before"]) == (2, 1)
    assert "router.policy.activated" in world.published


def test_nothing_changes_when_the_activity_log_cannot_be_written(world: World) -> None:
    revision = save(world, policy())
    world.security.audit.available = False
    with pytest.raises(AuditUnavailableError):
        world.router.activate_draft(revision=revision, reason="Sample")
    assert world.router.routing.policies.active().number == 1
    assert world.router.routing.policies.draft() is not None


@pytest.mark.parametrize("reason", ["", "  \n ", "x" * 501])
def test_a_change_needs_a_reason(world: World, reason: str) -> None:
    revision = save(world, policy())
    with pytest.raises(PolicyNotAllowedError):
        world.router.activate_draft(revision=revision, reason=reason)


def test_two_windows_never_overwrite_each_other(world: World) -> None:
    policies = world.router.routing.policies
    draft = policies.save_draft(policy(), revision=None)
    with pytest.raises(PolicyChangedError):
        policies.save_draft(policy(), revision=None)
    newer = policies.save_draft(policy(regions=("eu",)), revision=draft.revision)
    with pytest.raises(PolicyChangedError):
        policies.save_draft(policy(), revision=draft.revision)
    with pytest.raises(PolicyChangedError):
        world.router.activate_draft(revision=draft.revision, reason="Sample")
    assert policies.draft() == newer
    policies.discard_draft()
    assert policies.draft() is None


def test_the_active_policy_changes_while_somebody_edits(world: World) -> None:
    routing = world.router.routing
    second = activate(world, policy(regions=("eu",)))
    revision = save(world, policy(regions=("eu", "us")))
    first = routing.policies.versions()[-1]
    world.router.return_to(first.id, reason="Sample")
    review = routing.review()
    assert review is not None
    assert not review.can_activate
    assert review.active_changed is not None
    # Both are there: what the other one changed, and what the draft would do now.
    assert "The region “eu” is gone." in [c.text for c in review.active_changed.changes]
    assert "New region “us”." in [c.text for c in review.against_active.changes]
    with pytest.raises(PolicyChangedError):
        world.router.activate_draft(revision=revision, reason="Sample")
    # The person has seen both, and keeps the draft.
    draft = routing.policies.draft()
    assert draft is not None
    assert draft.based_on == second.id
    kept = routing.policies.save_draft(draft.policy, revision=revision, based_on=first.id)
    world.router.activate_draft(revision=kept.revision, reason="Sample")
    assert routing.policies.active().number == 3


def test_return_to_an_older_version(world: World, usual: str, agent: str) -> None:
    model = world.add_model()
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    second = activate(world, policy(rule("Claims", model)))
    activate(world, policy())
    assert ask(world, agent).target_id == usual
    back = world.router.return_to(second.id, reason="The new one sent claims elsewhere")
    assert (back.number, back.activation_reason) == (2, "The new one sent claims elsewhere")
    decision = ask(world, agent)
    assert (decision.target_id, decision.policy_number) == (model, 2)
    assert world.security.audit.actions()[-1] == "router.policy_returned"
    count = len(world.security.audit.entries)
    world.router.return_to(second.id, reason="Again")
    assert len(world.security.audit.entries) == count
    with pytest.raises(RouterNotFoundError):
        world.router.return_to("nope", reason="Sample")


def test_return_to_a_version_whose_model_was_removed(world: World) -> None:
    routing = world.router.routing
    kept, gone = world.add_model(name="Sample: Kept"), world.add_model(name="Sample: Gone")
    second = activate(world, policy(rule("Claims", kept)))
    third = activate(world, policy(rule("Claims", gone)))
    with pytest.raises(TargetInUseError):
        world.router.remove_target(gone)
    activate(world, policy())
    world.router.remove_target(gone)
    problem = routing.problem_of(third)
    assert problem == "The rule “Claims” names “Sample: Gone”, which was removed."
    assert routing.usable_before(third) == routing.policies.get(second.id)
    with pytest.raises(PolicyNotAllowedError) as caught:
        world.router.return_to(third.id, reason="Sample")
    assert "“Sample: Gone”, which was removed" in caught.value.detail
    assert "version 2" in caught.value.next_step
    assert routing.policies.active().number == 4


def test_a_change_by_hand_is_found_and_then_nothing_is_answered(world: World, agent: str) -> None:
    policies = world.router.routing.policies
    second = activate(world, policy(regions=("eu",)))
    assert ask(world, agent).target_id is not None
    with world.database.session() as session:
        document = policy(regions=("us",)).text()
        session.execute(
            update(PolicyRow).where(PolicyRow.id == second.id).values(document=document)
        )
    assert policies.active().policy is None
    settings = world.router.snapshot().bundle.settings
    refusals = [t.refusal for t in settings.targets]
    assert [r.code for r in refusals if r is not None] == ["router.policy_damaged"]
    with pytest.raises(PolicyDamagedError):
        ask(world, agent)
    with pytest.raises(PolicyNotAllowedError):
        world.router.return_to(second.id, reason="Sample")
    world.router.return_to(policies.versions()[-1].id, reason="Sample")
    assert ask(world, agent).target_id is not None


# The check


def findings(world: World, document: RoutingPolicy) -> dict[str, FindingLevel]:
    return {f.code: f.level for f in world.router.routing.check(document)}


def test_problems_stop_a_draft(world: World) -> None:
    model = world.add_model()
    problem = FindingLevel.PROBLEM
    limit = RoutingLimit(id="a", name="Limit")
    cases = {
        "router.policy_model_removed": policy(rule("A", "nope")),
        "router.policy_unknown_value": policy(rule("A", model, tasks=("Claims triagee",))),
        "router.policy_empty_limit": policy(limits=(limit,)),
        "router.policy_double": policy(rule("A", model), rule("A", model)),
        "router.policy_agent_removed": policy(rule("A", model, agents=("nope",))),
        "router.policy_line_removed": RoutingPolicy(tasks=(RoutingTask(name="A", line_id="nope"),)),
    }
    for code, document in cases.items():
        assert findings(world, document)[code] is problem, code
        revision = save(world, document)
        with pytest.raises(PolicyNotAllowedError):
            world.router.activate_draft(revision=revision, reason="Sample")
    assert world.router.routing.policies.active().number == 1


def test_a_misspelt_value_in_a_limit_is_found(world: World) -> None:
    where = RoutingMatch(data_classes=("personel",))
    for limit in (
        RoutingLimit(id="a", name="A", when=where, kinds=(ModelKind.TUNED,)),
        RoutingLimit(id="a", name="A", regions=("eu-westt",)),
    ):
        found = findings(world, policy(limits=(limit,), data_classes=("personal",)))
        assert found == {"router.policy_unknown_value": FindingLevel.PROBLEM}


def test_warnings_say_what_will_not_work(world: World, agent: str) -> None:
    model = world.add_model()
    document = policy(
        rule("Everything", model),
        rule("Only claims", model, tasks=(CLAIMS,), agents=(agent,)),
        tasks=(RoutingTask(name=CLAIMS, line_id=CLAIMS_LINE_ID), RoutingTask(name="Legal")),
    )
    world.router.archive_agent(agent)
    warning = FindingLevel.WARNING
    assert findings(world, document) == {
        "router.task_without_tests": warning,
        "router.rule_never_decides": warning,
        "router.not_passed": warning,
        "router.policy_agent_archived": warning,
    }
    assert activate(world, document).number == 2


def test_a_way_out_that_is_none_is_named_before_it_is_needed(world: World) -> None:
    good, bad = world.add_model(), world.add_model(name="Sample: No terms", model_id="nope")
    hard = RoutingHardCase(id="h", name="Hard", model=bad, least_confidence=0.5)
    document = policy(rule("All", good, bad), hard_cases=(hard,), tasks=())
    code = "router.policy_model_cannot_answer"
    found = [f for f in world.router.routing.check(document) if f.code == code]
    assert [(f.level, f.part_id) for f in found] == [
        (FindingLevel.WARNING, "all"),
        (FindingLevel.WARNING, "h"),
    ]
    assert found[0].text.startswith("The rule “All” names “Sample: No terms”, which cannot")
    # It is a warning, because a person may prepare a policy before the model is there.
    assert activate(world, document).number == 2


# In words


def test_the_comparison_says_what_moves(world: World, agent: str) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    other = world.router.add_agent(
        CLAIMS_PROJECT_ID, AgentValues(name="Sample: Second agent", model=None)
    )
    before, after = policy(), policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,)))
    line = world.projects.get_line(CLAIMS_LINE_ID).name
    version = world.router.get_target(LIVE_VERSION_ID).name
    found = world.router.routing.compare(before, after)
    assert [c.text for c in found.changes] == [
        f"New rule “Claims”. The task “{CLAIMS}” goes to “{line}”."
    ]
    assert [m.text for m in found.moves] == [
        f"“{CLAIMS}” moves from “Sample: Frontier” to “{version}” for “Sample: Claims agent”.",
        f"“{CLAIMS}” goes to “{version}” for “Sample: Second agent”. Before, it got no model.",
    ]
    world.router.archive_agent(other.id)
    back = world.router.routing.compare(after, before)
    assert [m.text for m in back.moves] == [
        f"“{CLAIMS}” moves from “{version}” to “Sample: Frontier”."
    ]
    # An empty answer is the most important move of all.
    nobody = policy(limits=(RoutingLimit(id="n", name="Nothing", kinds=()),))
    assert [m.text for m in world.router.routing.compare(before, nobody).moves] == [
        f"“{CLAIMS}” gets no model any more. It was “Sample: Frontier” before.",
        f"“{FRAUD}” gets no model any more. It was “Sample: Frontier” before.",
        "Everything without a known task gets no model any more. It was “Sample: Frontier” before.",
    ]


def test_the_comparison_names_each_changed_part(world: World, agent: str) -> None:
    first, second = world.add_model(name="Sample: A"), world.add_model(name="Sample: B")
    limit = RoutingLimit(
        id="l",
        name="Personal data",
        when=RoutingMatch(data_classes=("personal",)),
        regions=("eu",),
        kinds=(ModelKind.TUNED, ModelKind.OPEN),
    )
    before = policy(
        rule("Claims", first, tasks=(CLAIMS,)),
        rule("Rest", first),
        data_classes=("personal",),
        regions=("eu",),
        limits=(limit,),
    )
    after = policy(
        rule("Rest", first, second),
        rule("Claims", second, first, choose="in_order", tasks=(CLAIMS,)),
        tasks=(RoutingTask(name=CLAIMS), RoutingTask(name="Legal")),
        data_classes=("personal",),
        limits=(limit.model_copy(update={"regions": ()}),),
        task_rules=(RoutingTaskRule(id="t", task=CLAIMS, agents=(agent,), names=("claims",)),),
    )
    line, fraud = (world.projects.get_line(i).name for i in (CLAIMS_LINE_ID, FRAUD_LINE_ID))
    assert fraud
    found = world.router.routing.compare(before, after)
    assert [c.text for c in found.changes] == [
        f"The task “{CLAIMS}” is without tests now, and was tested by “{line}”.",
        "New task “Legal”, without tests.",
        f"The task “{FRAUD}” is gone.",
        "The region “eu” is gone.",
        "The hard limit “Personal data” changes. Before: For the data class “personal”: only in "
        "“eu” or on this computer, and only tuned and open models. Now: For the data class "
        "“personal”: only on this computer, and only tuned and open models.",
        f"New: A request without a known task counts as “{CLAIMS}” if it comes from “Sample: "
        "Claims agent” and it names the model “claims”.",
        "The rule “Rest” changes. Before: Every request goes to “Sample: A”. Now: Every request "
        "goes to the cheapest of “Sample: A” and “Sample: B”.",
        f"The rule “Claims” changes. Before: The task “{CLAIMS}” goes to “Sample: A”. Now: The "
        f"task “{CLAIMS}” goes to “Sample: B” then “Sample: A” in this order.",
        "The order of the rules is now “Rest” and “Claims”.",
    ]
    assert world.router.routing.compare(before, before).changes == ()
    assert world.router.routing.compare(before, before).moves == ()


def test_a_move_for_some_requests_only_says_which(world: World, agent: str) -> None:
    model = world.add_model()
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    after = policy(
        rule("Claims", model, tasks=(CLAIMS,), data_classes=("public",)), data_classes=("public",)
    )
    found = world.router.routing.compare(policy(), after)
    assert [m.text for m in found.moves] == [
        f"“{CLAIMS}” moves from “Sample: Frontier” to “Sample: A model” when the request has the "
        "data class “public”."
    ]


# When a model fails


def test_a_rule_can_keep_a_model_for_the_end(world: World, usual: str, agent: str) -> None:
    model = world.add_model()
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    kept = rule("Claims", model, CLAIMS_LINE).model_copy(update={"last": model})
    activate(world, policy(kept))
    snapshot = world.router.snapshot()
    decision = decide(
        snapshot.book, Request(agent_id=agent, at=datetime.now(UTC), named_task=CLAIMS)
    )
    assert decision.plan == (LIVE_VERSION_ID, usual, model)
    words = world.router.routing.words(policy(kept)).rules["claims"]
    assert words.endswith(", and to “Sample: A model” only when every other model fails.")


def test_the_gateway_gets_the_limits_of_the_policy(world: World) -> None:
    limits = RoutingFallback(repeats=2, start_seconds=45, total_seconds=600)
    activate(world, policy(fallback=limits))
    settings = world.router.snapshot().bundle.settings
    assert settings.fallback.repeats == 2
    assert settings.timeouts.first_byte_seconds == 45
    assert settings.timeouts.total_seconds == 600

    review = world.router.routing.compare(policy(), policy(fallback=limits))
    assert [change.part for change in review.changes] == [ChangeOf.FALLBACK]
    assert review.changes[0].text == (
        "What happens when a model fails changes. Before: A model that fails is asked again "
        "once. Then the next model gets the request. An answer must start within 5 minutes, "
        "and the whole request may take 30 minutes. Now: A model that fails is asked again up "
        "to 2 times. Then the next model gets the request. An answer must start within 45 "
        "seconds, and the whole request may take 10 minutes."
    )


def test_a_fallback_that_cannot_work_is_found(world: World) -> None:
    found = findings(
        world,
        policy(
            rule("Claims", CLAIMS_LINE).model_copy(update={"last": "sample-other"}),
            fallback=RoutingFallback(start_seconds=60, total_seconds=30),
        ),
    )
    assert found["router.policy_last_model"] is FindingLevel.PROBLEM
    assert found["router.policy_time_limits"] is FindingLevel.PROBLEM
