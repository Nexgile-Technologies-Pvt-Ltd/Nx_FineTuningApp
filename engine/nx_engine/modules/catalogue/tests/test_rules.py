"""Rules that allow or block models (CAT-2)."""

from __future__ import annotations

import pytest

from nx_engine.contracts.catalogue import DecisionCode, Purpose
from nx_engine.contracts.security import AuditCategory
from nx_engine.modules.catalogue.records import RuleChange, RuleEffect, RuleField, Scope
from nx_engine.modules.catalogue.service import RuleError, RuleNotFoundError

from .support import MISTRAL_MEDIUM, OPEN, SAMPLE_PROJECT_ID, SMALL, World

QWEN = "qwen3.8-27b"


def add(
    world: World,
    effect: RuleEffect,
    field: RuleField,
    value: str,
    scope: Scope | None = None,
    reason: str = "A sample reason.",
) -> RuleChange:
    catalogue = world.catalogue
    return catalogue.add_rule(
        catalogue.draft_rule(effect, field, value, reason, scope or Scope.workspace())
    )


def test_mistral_medium_is_blocked_by_default_with_the_reason(world: World) -> None:
    for purpose in Purpose:
        decision = world.catalogue.licence_check(MISTRAL_MEDIUM, purpose)
        assert decision.code is DecisionCode.BLOCKED_BY_RULE
        assert "more than $20 million in monthly revenue" in decision.reason
    assert MISTRAL_MEDIUM not in {model.id for model in world.catalogue.list_models()}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (RuleField.MODEL, QWEN),
        (RuleField.LICENCE, "apache-2.0"),
        (RuleField.PUBLISHER, "alibaba cloud"),
        (RuleField.ORIGIN, "cn"),
    ],
)
def test_block_by_each_field(world: World, field: RuleField, value: str) -> None:
    publisher = world.catalogue.get_model(QWEN).publisher.value
    assert publisher
    add(world, RuleEffect.BLOCK, field, publisher if field is RuleField.PUBLISHER else value)
    for purpose in Purpose:
        decision = world.catalogue.licence_check(QWEN, purpose)
        assert decision.code is DecisionCode.BLOCKED_BY_RULE
        assert "A sample reason." in decision.reason
    assert QWEN not in {model.id for model in world.catalogue.list_models()}


def test_an_allow_rule_leaves_only_what_matches(world: World) -> None:
    add(world, RuleEffect.ALLOW, RuleField.ORIGIN, "US")
    add(world, RuleEffect.ALLOW, RuleField.ORIGIN, "FR")
    assert world.catalogue.licence_check(OPEN, Purpose.BASE).allowed
    decision = world.catalogue.licence_check(QWEN, Purpose.BASE)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE
    assert "FR, US" in decision.reason


def test_when_two_rules_disagree_the_block_wins(world: World) -> None:
    add(world, RuleEffect.ALLOW, RuleField.MODEL, OPEN)
    add(world, RuleEffect.BLOCK, RuleField.PUBLISHER, "IBM")
    decision = world.catalogue.licence_check(OPEN, Purpose.BASE)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE
    add(world, RuleEffect.ALLOW, RuleField.PUBLISHER, "IBM")
    assert not world.catalogue.licence_check(OPEN, Purpose.BASE).allowed


def test_a_rule_for_one_project_leaves_the_others_alone(world: World) -> None:
    other = next(key for key in world.projects.projects if key != SAMPLE_PROJECT_ID)
    add(world, RuleEffect.BLOCK, RuleField.MODEL, SMALL, Scope.project(SAMPLE_PROJECT_ID))
    check = world.catalogue.licence_check
    assert not check(SMALL, Purpose.BASE, project_id=SAMPLE_PROJECT_ID).allowed
    assert check(SMALL, Purpose.BASE, project_id=other).allowed
    # Nobody said which project it is for, so the stricter answer counts.
    assert not check(SMALL, Purpose.BASE).allowed
    here = {model.id for model in world.catalogue.list_models(project_id=SAMPLE_PROJECT_ID)}
    there = {model.id for model in world.catalogue.list_models(project_id=other)}
    assert SMALL not in here
    assert SMALL in there


def test_a_rule_for_a_business_unit(world: World) -> None:
    unit = world.projects.get(SAMPLE_PROJECT_ID).business_unit
    add(world, RuleEffect.BLOCK, RuleField.MODEL, SMALL, Scope.business_unit(unit.upper()))
    add(world, RuleEffect.BLOCK, RuleField.MODEL, OPEN, Scope.business_unit("Another unit"))
    check = world.catalogue.licence_check
    decision = check(SMALL, Purpose.BASE, project_id=SAMPLE_PROJECT_ID)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE
    assert "business unit" in decision.reason
    assert check(OPEN, Purpose.BASE, project_id=SAMPLE_PROJECT_ID).allowed


def test_the_line_is_enough_to_find_the_rules_of_its_project(world: World) -> None:
    line = next(x for x in world.projects.lines.values() if x.project_id == SAMPLE_PROJECT_ID)
    add(world, RuleEffect.BLOCK, RuleField.MODEL, SMALL, Scope.project(SAMPLE_PROJECT_ID))
    decision = world.catalogue.licence_check(SMALL, Purpose.BASE, line_id=line.id)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE


def test_a_running_job_finishes_and_new_use_is_blocked(world: World) -> None:
    check = world.catalogue.licence_check
    assert check(SMALL, Purpose.BASE, job_id="job-1").allowed
    add(world, RuleEffect.BLOCK, RuleField.MODEL, SMALL)
    assert check(SMALL, Purpose.BASE, job_id="job-1").allowed
    assert world.open().licence_check(SMALL, Purpose.BASE, job_id="job-1").allowed
    assert not check(SMALL, Purpose.BASE, job_id="job-2").allowed
    assert not check(SMALL, Purpose.BASE).allowed
    # The job may go on with what it started, and with nothing else.
    assert not check(SMALL, Purpose.TEACHER, job_id="job-1").allowed


def test_a_refused_job_gets_no_permit(world: World) -> None:
    change = add(world, RuleEffect.BLOCK, RuleField.MODEL, SMALL)
    assert not world.catalogue.licence_check(SMALL, Purpose.BASE, job_id="job-1").allowed
    assert not world.catalogue.licence_check(SMALL, Purpose.BASE, job_id="job-1").allowed
    world.catalogue.remove_rule(change.rule.id)
    assert world.catalogue.licence_check(SMALL, Purpose.BASE, job_id="job-1").allowed


def test_a_model_that_was_only_shown_in_a_list_is_not_in_use(world: World) -> None:
    line = world.line_ids[0]
    rule = world.catalogue.draft_rule(
        RuleEffect.BLOCK, RuleField.MODEL, SMALL, "A sample reason.", Scope.workspace()
    )
    looked = world.catalogue.licence_check(SMALL, Purpose.BASE, line_id=line, only_look=True)
    assert looked.allowed
    assert not world.catalogue.preview_rule(rule).affected
    world.catalogue.licence_check(SMALL, Purpose.BASE, line_id=line)
    assert len(world.catalogue.preview_rule(rule).affected) == 1


def test_a_changed_rule_is_logged_and_names_the_lines_it_affects(world: World) -> None:
    line = world.line_ids[0]
    world.catalogue.licence_check(SMALL, Purpose.BASE, line_id=line)
    world.catalogue.licence_check(OPEN, Purpose.TEACHER, line_id=line)
    draft = world.catalogue.draft_rule(
        RuleEffect.BLOCK, RuleField.MODEL, SMALL, "A sample reason.", Scope.workspace()
    )
    preview = world.catalogue.preview_rule(draft)
    assert [(x.line_id, x.model_id, x.after) for x in preview.affected] == [
        (line, SMALL, DecisionCode.BLOCKED_BY_RULE)
    ]
    assert preview.affected[0].line_name == world.projects.get_line(line).name
    assert world.catalogue.licence_check(SMALL, Purpose.BASE).allowed, "a preview changes nothing"

    change = world.catalogue.add_rule(draft)
    assert change.affected == preview.affected
    entry = world.security.audit.entries[-1]
    assert entry.action == "catalogue.rule_added"
    assert entry.category is AuditCategory.POLICY_CHANGE
    assert entry.details["affected_line_count"] == 1
    assert entry.details["affected_line_ids"] == line

    back = world.catalogue.remove_rule(draft.id)
    assert back.affected[0].after is DecisionCode.ALLOWED
    assert world.security.audit.entries[-1].action == "catalogue.rule_removed"
    assert world.catalogue.licence_check(SMALL, Purpose.BASE).allowed


def test_when_the_log_cannot_be_written_nothing_changes(world: World) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("The log is full.")

    draft = world.catalogue.draft_rule(
        RuleEffect.BLOCK, RuleField.MODEL, SMALL, "A sample reason.", Scope.workspace()
    )
    world.security.audit.record = broken  # type: ignore[method-assign,assignment]
    with pytest.raises(RuntimeError):
        world.catalogue.add_rule(draft)
    assert draft.id not in {rule.id for rule in world.catalogue.rules()}


def test_a_default_rule_can_be_lifted_and_restored(world: World) -> None:
    rule_id = "default-mistral-medium-3.5"
    world.catalogue.remove_rule(rule_id)
    assert [rule.id for rule in world.open().lifted_defaults()] == [rule_id]
    assert MISTRAL_MEDIUM in {model.id for model in world.catalogue.list_models()}
    world.catalogue.restore_default(rule_id)
    assert not world.catalogue.licence_check(MISTRAL_MEDIUM, Purpose.BASE).allowed
    with pytest.raises(RuleNotFoundError):
        world.catalogue.restore_default(rule_id)


def test_rules_survive_a_restart(world: World) -> None:
    change = add(world, RuleEffect.BLOCK, RuleField.ORIGIN, "CN", Scope.project(SAMPLE_PROJECT_ID))
    assert change.rule in world.open().rules()


def test_a_rule_needs_a_value_and_a_reason(world: World) -> None:
    with pytest.raises(RuleError):
        add(world, RuleEffect.BLOCK, RuleField.ORIGIN, " ")
    with pytest.raises(RuleError):
        add(world, RuleEffect.BLOCK, RuleField.ORIGIN, "CN", reason="")
    with pytest.raises(RuleNotFoundError):
        world.catalogue.remove_rule("no-such-rule")


def test_an_unknown_origin_does_not_pass_a_rule_on_origin(world: World) -> None:
    from nx_engine.contracts.catalogue import Fact
    from nx_engine.fakes.catalogue import make_model
    from nx_engine.modules.catalogue.gate import Situation, decide

    for effect in RuleEffect:
        rule = world.catalogue.draft_rule(
            effect, RuleField.ORIGIN, "US", "A sample reason.", Scope.workspace()
        )
        entry = make_model("m")
        object.__setattr__(entry, "origin_country", Fact())
        situation = Situation(now=world.now, rules=[rule])
        assert not decide([entry], Purpose.BASE, situation).allowed
