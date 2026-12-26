"""The check of a draft before it becomes active.

A problem stops it. A warning is something that a person may want, but should know.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from nx_gateway.settings import LOCAL_REGION, Target

from nx_engine.modules.router.policy import RoutingMatch, RoutingPolicy, RoutingRule
from nx_engine.modules.router.policy_words import Names

MODEL_GONE = "router.policy_model_removed"
#: A model that needs some minutes to load.
STARTING = "router.starting"


class FindingLevel(StrEnum):
    PROBLEM = "problem"
    WARNING = "warning"


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyFinding:
    level: FindingLevel
    code: str
    text: str
    part_id: str | None = None
    """The rule, limit or task that it is about."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Facts:
    """What the check has to know about the rest of the app."""

    removed_models: frozenset[str]
    missing_agents: frozenset[str]
    archived_agents: frozenset[str]
    missing_lines: frozenset[str]
    names: Names


def problems(policy: RoutingPolicy, facts: Facts) -> list[PolicyFinding]:
    return [
        *_doubles(policy),
        *_unknown_values(policy),
        *_missing_things(policy, facts),
        *_wrong_fallbacks(policy, facts),
        *_wrong_hard_cases(policy, facts),
    ]


def warnings(
    policy: RoutingPolicy, facts: Facts, models: Mapping[str, Target]
) -> list[PolicyFinding]:
    """``models`` holds the model behind each name in the policy, without removed ones."""
    return [
        *_archived_agents(facts),
        *_tasks_without_tests(policy),
        *_rules_without_effect(policy, models),
        *_hard_cases_without_effect(policy, models),
        *_models_that_cannot_answer(policy, models),
    ]


def _problem(code: str, text: str, part_id: str | None = None) -> PolicyFinding:
    return PolicyFinding(level=FindingLevel.PROBLEM, code=code, text=text, part_id=part_id)


def _warning(code: str, text: str, part_id: str | None = None) -> PolicyFinding:
    return PolicyFinding(level=FindingLevel.WARNING, code=code, text=text, part_id=part_id)


def _doubles(policy: RoutingPolicy) -> Iterable[PolicyFinding]:
    lists = (
        ("task", [t.name for t in policy.tasks]),
        ("data class", policy.data_classes),
        ("region", policy.regions),
        ("user group", policy.user_groups),
        ("rule", [r.name for r in policy.rules]),
        ("hard limit", [limit.name for limit in policy.limits]),
        ("rule for hard cases", [hard.name for hard in policy.hard_cases]),
    )
    for what, values in lists:
        for value, count in Counter(values).items():
            if count > 1:
                yield _problem("router.policy_double", f"The {what} “{value}” is there twice.")
    ids = [
        *(rule.id for rule in policy.rules),
        *(limit.id for limit in policy.limits),
        *(rule.id for rule in policy.task_rules),
        *(hard.id for hard in policy.hard_cases),
    ]
    for part_id, count in Counter(ids).items():
        if count > 1:
            text = f"Two parts of the policy have the ID “{part_id}”."
            yield _problem("router.policy_double", text, part_id)


def _unknown_values(policy: RoutingPolicy) -> Iterable[PolicyFinding]:
    """A misspelt value would make a rule that never fits, and a limit that always does."""
    tasks = {task.name for task in policy.tasks}

    def unknown(where: str, part_id: str, when: RoutingMatch) -> Iterable[PolicyFinding]:
        for what, used, known in (
            ("task", when.tasks, tasks),
            ("data class", when.data_classes, policy.data_classes),
            ("region", when.regions, policy.regions),
            ("user group", when.user_groups, policy.user_groups),
        ):
            for value in used:
                if value not in known:
                    text = f"{where} asks for the {what} “{value}”, which is not in the list."
                    yield _problem("router.policy_unknown_value", text, part_id)

    for rule in policy.rules:
        yield from unknown(f"The rule “{rule.name}”", rule.id, rule.when)
    for limit in policy.limits:
        where = f"The hard limit “{limit.name}”"
        yield from unknown(where, limit.id, limit.when)
        for region in limit.regions or ():
            if region not in policy.regions and region != LOCAL_REGION:
                text = f"{where} allows the region “{region}”, which is not in the list."
                yield _problem("router.policy_unknown_value", text, limit.id)
        if limit.regions is None and limit.kinds is None:
            text = f"{where} limits nothing. Choose the regions or the kinds of model."
            yield _problem("router.policy_empty_limit", text, limit.id)
    for recognition in policy.task_rules:
        if recognition.task not in tasks:
            text = f"A sign for the task “{recognition.task}” is there, but not the task."
            yield _problem("router.policy_unknown_value", text, recognition.id)


def _missing_things(policy: RoutingPolicy, facts: Facts) -> Iterable[PolicyFinding]:
    for rule in policy.rules:
        for model in rule.models:
            if model in facts.removed_models:
                name = facts.names.model(model)
                text = f"The rule “{rule.name}” names “{name}”, which was removed."
                yield _problem(MODEL_GONE, text, rule.id)
        if len(set(rule.models)) < len(rule.models):
            text = f"The rule “{rule.name}” names one model twice."
            yield _problem("router.policy_double", text, rule.id)
    for task in policy.tasks:
        if task.line_id in facts.missing_lines:
            text = f"The model line that tests the task “{task.name}” is not there any more."
            yield _problem("router.policy_line_removed", text, task.name)
    for agent_id in sorted(facts.missing_agents):
        text = f"The policy names an agent that does not exist ({agent_id})."
        yield _problem("router.policy_agent_removed", text)


def _wrong_fallbacks(policy: RoutingPolicy, facts: Facts) -> Iterable[PolicyFinding]:
    for rule in policy.rules:
        if rule.last is not None and rule.last not in rule.models:
            name = facts.names.model(rule.last)
            text = f"The rule “{rule.name}” keeps “{name}” for the end, but does not name it."
            yield _problem("router.policy_last_model", text, rule.id)
    if policy.fallback.start_seconds > policy.fallback.total_seconds:
        text = "A model has more time to start its answer than the whole request may take."
        yield _problem("router.policy_time_limits", text)


def _wrong_hard_cases(policy: RoutingPolicy, facts: Facts) -> Iterable[PolicyFinding]:
    tasks = {task.name for task in policy.tasks}
    for hard in policy.hard_cases:
        where = f"The rule for hard cases “{hard.name}”"
        if hard.model in facts.removed_models:
            text = f"{where} names “{facts.names.model(hard.model)}”, which was removed."
            yield _problem(MODEL_GONE, text, hard.id)
        if not hard.has_sign:
            text = f"{where} has no sign, so it would never do anything. Choose at least one."
            yield _problem("router.policy_no_sign", text, hard.id)
        for task in hard.tasks:
            if task not in tasks:
                text = f"{where} asks for the task “{task}”, which is not in the list."
                yield _problem("router.policy_unknown_value", text, hard.id)


def _hard_cases_without_effect(
    policy: RoutingPolicy, models: Mapping[str, Target]
) -> Iterable[PolicyFinding]:
    with_tests = [task.name for task in policy.tasks if task.line_id is not None]
    seen: dict[str, str] = {}
    for hard in policy.hard_cases:
        tasks = hard.tasks or tuple(task.name for task in policy.tasks)
        earlier = [seen[task] for task in tasks if task in seen]
        if tasks and len(earlier) == len(tasks):
            text = (
                f"The rule for hard cases “{hard.name}” never decides, because “{earlier[0]}” "
                "comes first for its tasks."
            )
            yield _warning("router.rule_never_decides", text, hard.id)
            continue
        seen |= {task: seen.get(task, hard.name) for task in tasks}
        if (target := models.get(hard.model)) is None:
            continue
        passed = {proof.task for proof in target.proofs}
        for task in tasks:
            if task in with_tests and task not in passed:
                text = (
                    f"“{target.name}” has not passed the tests for “{task}”, so it only gets "
                    "hard cases of agents that have it as their usual model."
                )
                yield _warning("router.not_passed", text, hard.id)


def _archived_agents(facts: Facts) -> Iterable[PolicyFinding]:
    for agent_id in sorted(facts.archived_agents):
        text = f"The policy names the agent “{facts.names.agent(agent_id)}”, which is archived."
        yield _warning("router.policy_agent_archived", text)


def _tasks_without_tests(policy: RoutingPolicy) -> Iterable[PolicyFinding]:
    for task in policy.tasks:
        if task.line_id is None:
            text = (
                f"The task “{task.name}” has no model line, so no model can pass its tests. "
                "It stays with the usual model of each agent."
            )
            yield _warning("router.task_without_tests", text, task.name)


def _rules_without_effect(
    policy: RoutingPolicy, models: Mapping[str, Target]
) -> Iterable[PolicyFinding]:
    with_tests = {task.name for task in policy.tasks if task.line_id is not None}
    for number, rule in enumerate(policy.rules):
        for earlier in policy.rules[:number]:
            if _covers(earlier.when, rule.when):
                text = (
                    f"The rule “{rule.name}” never decides, because “{earlier.name}” comes "
                    "first and fits each of its requests."
                )
                yield _warning("router.rule_never_decides", text, rule.id)
                break
        yield from _without_proof(rule, with_tests, models)


def _without_proof(
    rule: RoutingRule, with_tests: set[str], models: Mapping[str, Target]
) -> Iterable[PolicyFinding]:
    tasks = [task for task in rule.when.tasks or sorted(with_tests) if task in with_tests]
    for model in rule.models:
        if (target := models.get(model)) is None:
            continue
        passed = {proof.task for proof in target.proofs}
        for task in tasks:
            if task not in passed:
                text = (
                    f"“{target.name}” has not passed the tests for “{task}”, so the rule "
                    f"“{rule.name}” sends it none of these requests."
                )
                yield _warning("router.not_passed", text, rule.id)


def _models_that_cannot_answer(
    policy: RoutingPolicy, models: Mapping[str, Target]
) -> Iterable[PolicyFinding]:
    """Somebody who names a model for the end believes that there is a way out, and would only
    learn in a failure that there is none."""
    parts = [(rule.id, f"The rule “{rule.name}”", rule.models) for rule in policy.rules]
    parts += [
        (hard.id, f"The rule for hard cases “{hard.name}”", (hard.model,))
        for hard in policy.hard_cases
    ]
    for part_id, where, names in parts:
        for target in (models[name] for name in dict.fromkeys(names) if name in models):
            if target.refusal is not None and target.refusal.code != STARTING:
                text = f"{where} names “{target.name}”, which cannot answer now. "
                text += target.refusal.reason
                yield _warning("router.policy_model_cannot_answer", text, part_id)


def _covers(earlier: RoutingMatch, later: RoutingMatch) -> bool:
    """The first rule fits everything that the second one fits."""
    for name in RoutingMatch.model_fields:
        wide, narrow = set(getattr(earlier, name)), set(getattr(later, name))
        if wide and not (narrow and narrow <= wide):
            return False
    return True
