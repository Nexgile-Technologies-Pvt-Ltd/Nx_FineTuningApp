"""The routing policy as one document: which model gets which request.

A policy is changed, checked and switched on only as a whole. The gateway gets it in its
own form, with the model behind each name, see ``for_gateway``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal

from nx_gateway import settings as gateway
from pydantic import ConfigDict, Field, StringConstraints

from nx_engine.contracts.router import ModelKind
from nx_engine.core.types import ContractModel

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Word = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
PartId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")]
ModelName = Annotated[str, StringConstraints(min_length=1, max_length=100)]
"""The ID of a model, or ``line:`` and the ID of a model line. A model line stands for the
version that is live, so a switch in `serving` needs no new policy."""


class _Part(ContractModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class RoutingTask(_Part):
    name: Word
    """What the agent sends as the model name or in ``x-nx-task``."""
    line_id: str | None = Field(
        default=None,
        description="The model line whose tests count for this task. Without one, no model "
        "can pass, and the task stays with the usual model of the agent.",
    )


class RoutingMatch(_Part):
    """Which requests something is for. An empty list means every value."""

    agents: tuple[str, ...] = ()
    tasks: tuple[Word, ...] = ()
    data_classes: tuple[Word, ...] = ()
    regions: tuple[Word, ...] = ()
    user_groups: tuple[Word, ...] = ()


class RoutingLimit(_Part):
    """A limit that no price and no rule can lift."""

    id: PartId
    name: Name
    when: RoutingMatch = RoutingMatch()
    regions: tuple[Word, ...] | None = Field(
        default=None, description="Where the data may be processed. None means everywhere."
    )
    kinds: tuple[ModelKind, ...] | None = Field(
        default=None, description="Which kinds of model may answer. None means every kind."
    )


class RoutingTaskRule(_Part):
    """How to recognise a task that the agent does not name."""

    id: PartId
    task: Word
    agents: tuple[str, ...] = ()
    names: tuple[Word, ...] = Field(default=(), description="What the agent sends as the model.")
    has_tools: bool | None = None


class RoutingChoice(StrEnum):
    CHEAPEST = "cheapest"
    IN_ORDER = "in_order"


class RoutingRule(_Part):
    id: PartId
    name: Name
    when: RoutingMatch = RoutingMatch()
    models: Annotated[tuple[ModelName, ...], Field(min_length=1)]
    choose: RoutingChoice = RoutingChoice.CHEAPEST
    last: ModelName | None = Field(
        default=None,
        description="One of the models that is only tried after every other one, whatever it "
        "costs. Without one, the usual model of the agent is the last.",
    )

    def is_for(self, task: str) -> bool:
        return not self.when.tasks or task in self.when.tasks


class RoutingFallback(_Part):
    """What happens when a model gives no answer. Each rule says in which order the other
    models come. All starting values are proposed."""

    repeats: Annotated[int, Field(ge=0, le=5)] = Field(
        default=1, description="How often the same model is asked again before the next one."
    )
    start_seconds: Annotated[int, Field(ge=1, le=3600)] = Field(
        default=300,
        description="After this time without a start of the answer, the next model is asked.",
    )
    total_seconds: Annotated[int, Field(ge=1, le=7200)] = Field(
        default=1800, description="For the whole request, with every model that is asked."
    )

    def timeouts(self) -> gateway.Timeouts:
        return gateway.Timeouts(
            first_byte_seconds=self.start_seconds, total_seconds=self.total_seconds
        )

    def for_gateway(self) -> gateway.Fallback:
        return gateway.Fallback(repeats=self.repeats)


class AnswerCheck(StrEnum):
    """What anybody can see in an answer without knowing the right one."""

    EMPTY = "empty"
    CUT_OFF = "cut_off"
    NOT_JSON = "not_json"
    TOOL_CALL = "tool_call"


class RoutingHardCase(_Part):
    """Signs that a request is too hard for its model, and the stronger model that gets it
    then. The hard limits, the tests and the budgets count for that model, too."""

    id: PartId
    name: Name
    tasks: tuple[Word, ...] = Field(default=(), description="An empty list means every task.")
    model: ModelName
    least_confidence: Annotated[float, Field(gt=0, lt=1)] | None = Field(
        default=None,
        description="The mean probability of the tokens of an answer. Below it, the stronger "
        "model gets the request. None: the confidence does not count.",
    )
    checks: tuple[AnswerCheck, ...] = ()
    unfamiliar: bool = Field(
        default=False, description="Also questions that are unlike the training data."
    )
    warn_above_percent: Annotated[int, Field(ge=1, le=100)] = Field(
        default=20, description="A larger share of passed up requests gives a warning (proposed)."
    )

    @property
    def has_sign(self) -> bool:
        return self.least_confidence is not None or bool(self.checks) or self.unfamiliar


class RoutingPolicy(_Part):
    schema_name: Annotated[Literal["nx.policy/v1"], Field(alias="schema")] = "nx.policy/v1"
    tasks: tuple[RoutingTask, ...] = ()
    data_classes: tuple[Word, ...] = ()
    regions: tuple[Word, ...] = ()
    user_groups: tuple[Word, ...] = ()
    """The values that a request can have. Any other value counts as missing, so a hard
    limit reads it in the strictest way."""
    limits: tuple[RoutingLimit, ...] = ()
    task_rules: tuple[RoutingTaskRule, ...] = ()
    rules: tuple[RoutingRule, ...] = ()
    """In the written order. The first one that fits decides."""
    fallback: RoutingFallback = RoutingFallback()
    conversation_minutes: Annotated[int, Field(ge=0, le=1440)] = Field(
        default=60,
        description="How long after its last request a conversation stays with its model "
        "(proposed). 0 means not at all.",
    )
    hard_cases: tuple[RoutingHardCase, ...] = ()
    """The first one for a task decides."""

    def model_names(self) -> set[str]:
        in_rules = {model for rule in self.rules for model in rule.models}
        return in_rules | {hard.model for hard in self.hard_cases}

    def hard_case_of(self, task: str | None) -> RoutingHardCase | None:
        return next((h for h in self.hard_cases if not h.tasks or task in h.tasks), None)

    def agent_ids(self) -> set[str]:
        parts: Iterable[Iterable[str]] = (
            *(rule.when.agents for rule in self.rules),
            *(limit.when.agents for limit in self.limits),
            *(rule.agents for rule in self.task_rules),
        )
        return {agent for part in parts for agent in part}

    def text(self) -> str:
        """Always the same text for the same policy."""
        values = self.model_dump(mode="json", by_alias=True)
        return json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def with_task_moved(
    policy: RoutingPolicy, task: str, old: str, new: str, agents: Collection[str]
) -> RoutingPolicy:
    """The policy after a task has moved from the model ``old`` to ``new`` for good. Each rule
    that gave the task to the old model gives it to the new one first, and the old one stays
    behind it. Everything else is as before. ``agents`` have the old model as their usual one."""
    rules: list[RoutingRule] = []
    names = {rule.name for rule in policy.rules}

    def moved(when: RoutingMatch, models: Iterable[str], last: str | None) -> RoutingRule:
        rule_id = f"moved-{hashlib.sha256(f'{task} {new} {len(rules)}'.encode()).hexdigest()[:12]}"
        name, number = f"“{task[:80]}” after its move", 1
        while name in names:
            number += 1
            name = f"“{task[:80]}” after its move ({number})"
        names.add(name)
        return RoutingRule(
            id=rule_id,
            name=name,
            when=when.model_copy(update={"tasks": (task,)}),
            models=tuple(dict.fromkeys([new, old, *models])),
            choose=RoutingChoice.IN_ORDER,
            last=last if last != new else None,
        )

    for rule in policy.rules:
        if old not in rule.models or not rule.is_for(task):
            rules.append(rule)
            continue
        rules.append(moved(rule.when, rule.models, rule.last))
        if rule.when.tasks != (task,):
            rules.append(rule)
    if agents:
        when = RoutingMatch(agents=tuple(sorted(agents)))
        rules.append(moved(when, (), None))
    return policy.model_copy(update={"rules": tuple(rules)})


def digest_of(text: str, number: int, author: str, reason: str) -> str:
    """Finds a change by hand. It covers what a person reads beside the policy too."""
    whole = json.dumps([number, author, reason, text], ensure_ascii=False)
    return hashlib.sha256(whole.encode()).hexdigest()


def for_gateway(
    policy: RoutingPolicy, version_id: str, number: int, target_ids: Mapping[str, str]
) -> gateway.Policy:
    """``target_ids`` says which model is behind each name now."""

    def match(when: RoutingMatch) -> dict[str, Any]:
        return when.model_dump()

    return gateway.Policy(
        version_id=version_id,
        number=number,
        tasks=tuple(task.name for task in policy.tasks),
        data_classes=policy.data_classes,
        regions=policy.regions,
        user_groups=policy.user_groups,
        limits=tuple(
            gateway.HardLimit(
                id=limit.id,
                name=limit.name,
                when=gateway.Match(**match(limit.when)),
                regions=limit.regions,
                kinds=None
                if limit.kinds is None
                else tuple(gateway.ModelKind(kind) for kind in limit.kinds),
            )
            for limit in policy.limits
        ),
        task_rules=tuple(gateway.TaskRule(**rule.model_dump()) for rule in policy.task_rules),
        rules=tuple(
            gateway.Rule(
                id=rule.id,
                name=rule.name,
                when=gateway.Match(**match(rule.when)),
                candidates=tuple(dict.fromkeys(target_ids[model] for model in rule.models)),
                choose=gateway.Choose(rule.choose),
                last=target_ids[rule.last] if rule.last is not None else None,
            )
            for rule in policy.rules
        ),
        conversation_minutes=policy.conversation_minutes,
        hard_cases=tuple(
            gateway.HardCase(
                id=hard.id,
                name=hard.name,
                tasks=hard.tasks,
                to=target_ids[hard.model],
                least_confidence=hard.least_confidence,
                checks=tuple(gateway.Check(check) for check in hard.checks),
                unfamiliar=hard.unfamiliar,
            )
            for hard in policy.hard_cases
        ),
    )
