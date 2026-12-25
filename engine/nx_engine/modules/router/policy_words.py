"""What a policy does, and what changes between two of them, in sentences.

There are two views. ``changes`` compares what is written. ``moves`` asks the real
decision for each agent and task before and after, so it also knows the tests and prices.
"""

from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from nx_gateway.decide import Book, Request, decide
from nx_gateway.settings import Match

from nx_engine.contracts.router import ModelKind
from nx_engine.modules.router.policy import (
    RoutingChoice,
    RoutingFallback,
    RoutingLimit,
    RoutingMatch,
    RoutingPolicy,
    RoutingRule,
    RoutingTaskRule,
)

#: More decisions than this are not compared for one review (proposed). Then the details
#: of a request, such as its region, are left out.
MAX_COMPARED = 4_000


class ChangeOf(StrEnum):
    TASK = "task"
    VALUE = "value"
    LIMIT = "limit"
    RECOGNITION = "recognition"
    RULE = "rule"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyChange:
    part: ChangeOf
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TrafficMove:
    """The same requests, once with each policy, by the tests and prices of today."""

    task: str | None
    """None for requests whose task nobody recognises."""
    before: str | None
    """The name of the model. None means that no model may answer."""
    after: str | None
    agent_ids: tuple[str, ...]
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Names:
    model: Callable[[str], str]
    agent: Callable[[str], str]
    line: Callable[[str], str]


# Words


def quoted(names: Iterable[str], last: str = "and") -> str:
    """“A”, “B” and “C”."""
    words = [f"“{name}”" for name in names]
    return f" {last} ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def when_words(when: RoutingMatch, names: Names) -> str:
    parts = [
        ("the task", "the tasks", when.tasks),
        ("the agent", "the agents", [names.agent(a) for a in when.agents]),
        ("the data class", "the data classes", when.data_classes),
        ("the region", "the regions", when.regions),
        ("the user group", "the user groups", when.user_groups),
    ]
    found = [
        f"{one if len(values) == 1 else many} {quoted(values, 'or')}"
        for one, many, values in parts
        if values
    ]
    return ", and ".join(found) if found else "every request"


def models_words(rule: RoutingRule, names: Names) -> str:
    models = [names.model(model) for model in rule.models if model != rule.last]
    parts = []
    if len(models) == 1:
        parts.append(quoted(models))
    elif models and rule.choose is RoutingChoice.CHEAPEST:
        parts.append(f"the cheapest of {quoted(models)}")
    elif models:
        parts.append(f"{quoted(models, 'then')} in this order")
    if rule.last is not None:
        parts.append(f"“{names.model(rule.last)}” only when every other model fails")
    return ", and to ".join(parts)


def rule_words(rule: RoutingRule, names: Names) -> str:
    return f"{_first_up(when_words(rule.when, names))} goes to {models_words(rule, names)}."


def fallback_words(fallback: RoutingFallback) -> str:
    again = "is not asked again. The next model gets the request"
    if fallback.repeats > 0:
        times = "once" if fallback.repeats == 1 else f"up to {fallback.repeats} times"
        again = f"is asked again {times}. Then the next model gets the request"
    return (
        f"A model that fails {again}. An answer must start within "
        f"{_time(fallback.start_seconds)}, and the whole request may take "
        f"{_time(fallback.total_seconds)}."
    )


def _time(seconds: int) -> str:
    value, unit = (seconds, "second") if seconds % 60 else (seconds // 60, "minute")
    return f"{value} {unit}{'' if value == 1 else 's'}"


_KINDS = {ModelKind.TUNED: "tuned", ModelKind.OPEN: "open", ModelKind.FRONTIER: "frontier"}


def limit_words(limit: RoutingLimit, names: Names) -> str:
    allowed = []
    if limit.regions is not None:
        places = quoted(limit.regions, "or") + " or " if limit.regions else ""
        allowed.append(f"only {'in ' if limit.regions else ''}{places}on this computer")
    if limit.kinds is not None:
        kinds = " and ".join(_KINDS[kind] for kind in limit.kinds) or "no"
        allowed.append(f"only {kinds} models" if limit.kinds else "no model at all")
    return f"For {when_words(limit.when, names)}: {', and '.join(allowed) or 'no limit'}."


def recognition_words(rule: RoutingTaskRule, names: Names) -> str:
    signs = []
    if rule.agents:
        signs.append(f"it comes from {quoted([names.agent(a) for a in rule.agents], 'or')}")
    if rule.names:
        signs.append(f"it names the model {quoted(rule.names, 'or')}")
    if rule.has_tools is not None:
        signs.append("it offers tools" if rule.has_tools else "it offers no tools")
    condition = f" if {' and '.join(signs)}" if signs else ""
    return f"A request without a known task counts as “{rule.task}”{condition}."


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyWords:
    """Each part of a policy as a sentence, under its ID, or its name for a task."""

    tasks: Mapping[str, str]
    limits: Mapping[str, str]
    task_rules: Mapping[str, str]
    rules: Mapping[str, str]
    fallback: str


def words_of(policy: RoutingPolicy, names: Names) -> PolicyWords:
    return PolicyWords(
        tasks={task.name: task_words(task.line_id, names) for task in policy.tasks},
        limits={limit.id: limit_words(limit, names) for limit in policy.limits},
        task_rules={rule.id: recognition_words(rule, names) for rule in policy.task_rules},
        rules={rule.id: rule_words(rule, names) for rule in policy.rules},
        fallback=fallback_words(policy.fallback),
    )


def task_words(line_id: str | None, names: Names) -> str:
    return f"tested by “{names.line(line_id)}”" if line_id else "without tests"


def _first_up(text: str) -> str:
    return text[:1].upper() + text[1:]


# What is written


def changes(before: RoutingPolicy, after: RoutingPolicy, names: Names) -> list[PolicyChange]:
    return [
        *_task_changes(before, after, names),
        *_value_changes(before, after),
        *_part_changes(
            ChangeOf.LIMIT, "hard limit", before.limits, after.limits, limit_words, names
        ),
        *_recognition_changes(before, after, names),
        *_rule_changes(before, after, names),
        *_fallback_changes(before, after),
    ]


def _task_changes(
    before: RoutingPolicy, after: RoutingPolicy, names: Names
) -> Iterable[PolicyChange]:
    old, new = ({task.name: task.line_id for task in p.tasks} for p in (before, after))

    for name, line_id in new.items():
        if name not in old:
            yield _change(ChangeOf.TASK, f"New task “{name}”, {task_words(line_id, names)}.")
        elif old[name] != line_id:
            text = f"The task “{name}” is {task_words(line_id, names)} now, and was {task_words(old[name], names)}."
            yield _change(ChangeOf.TASK, text)
    for name in old:
        if name not in new:
            yield _change(ChangeOf.TASK, f"The task “{name}” is gone.")


def _value_changes(before: RoutingPolicy, after: RoutingPolicy) -> Iterable[PolicyChange]:
    for what, old, new in (
        ("data class", before.data_classes, after.data_classes),
        ("region", before.regions, after.regions),
        ("user group", before.user_groups, after.user_groups),
    ):
        for value in new:
            if value not in old:
                yield _change(ChangeOf.VALUE, f"New {what} “{value}”.")
        for value in old:
            if value not in new:
                yield _change(ChangeOf.VALUE, f"The {what} “{value}” is gone.")


def _part_changes[P: (RoutingLimit, RoutingRule)](
    part: ChangeOf,
    what: str,
    before: Sequence[P],
    after: Sequence[P],
    words: Callable[[P, Names], str],
    names: Names,
) -> Iterable[PolicyChange]:
    old = {p.id: p for p in before}
    for new in after:
        was = old.pop(new.id, None)
        if was is None:
            yield _change(part, f"New {what} “{new.name}”. {words(new, names)}")
            continue
        if was.name != new.name:
            yield _change(part, f"The {what} “{was.name}” is called “{new.name}” now.")
        if (now_words := words(new, names)) != (old_words := words(was, names)):
            text = f"The {what} “{new.name}” changes. Before: {old_words} Now: {now_words}"
            yield _change(part, text)
    for gone in old.values():
        yield _change(part, f"The {what} “{gone.name}” is gone. It said: {words(gone, names)}")


def _recognition_changes(
    before: RoutingPolicy, after: RoutingPolicy, names: Names
) -> Iterable[PolicyChange]:
    old, new = ([recognition_words(r, names) for r in p.task_rules] for p in (before, after))
    for words in new:
        if words not in old:
            yield _change(ChangeOf.RECOGNITION, f"New: {words}")
    for words in old:
        if words not in new:
            yield _change(ChangeOf.RECOGNITION, f"No longer: {words}")
    if old != new and sorted(old) == sorted(new):
        text = "The order in which tasks are recognised changes."
        yield _change(ChangeOf.RECOGNITION, text)


def _rule_changes(
    before: RoutingPolicy, after: RoutingPolicy, names: Names
) -> Iterable[PolicyChange]:
    yield from _part_changes(ChangeOf.RULE, "rule", before.rules, after.rules, rule_words, names)
    old = [r.id for r in before.rules if r.id in {n.id for n in after.rules}]
    new = [r.id for r in after.rules if r.id in set(old)]
    if old != new:
        order = quoted([r.name for r in after.rules])
        yield _change(ChangeOf.RULE, f"The order of the rules is now {order}.")


def _fallback_changes(before: RoutingPolicy, after: RoutingPolicy) -> Iterable[PolicyChange]:
    old, new = fallback_words(before.fallback), fallback_words(after.fallback)
    if old != new:
        text = f"What happens when a model fails changes. Before: {old} Now: {new}"
        yield _change(ChangeOf.FALLBACK, text)


def _change(part: ChangeOf, text: str) -> PolicyChange:
    return PolicyChange(part=part, text=text)


# What really happens

type _Details = tuple[str | None, str | None, str | None]


def moves(before: Book, after: Book, names: Names, at: datetime) -> list[TrafficMove]:
    """``before`` and ``after`` know the same agents."""
    agents = [agent.id for agent in after.settings.agents]
    tasks = _tasks(before, after)
    details = _details(before, after)
    if len(agents) * len(tasks) * len(details) > MAX_COMPARED:
        details = [(None, None, None)]

    found: dict[tuple[str | None, str | None, str | None], dict[str, list[_Details]]] = {}
    for agent_id, task, detail in itertools.product(agents, tasks, details):
        data_class, region, user_group = detail
        request = Request(
            agent_id=agent_id,
            at=at,
            named_task=task,
            data_class=data_class,
            region=region,
            user_group=user_group,
        )
        old, new = _where(before, request), _where(after, request)
        if old != new:
            found.setdefault((task, old, new), {}).setdefault(agent_id, []).append(detail)

    result = []
    for (task, old, new), by_agent in found.items():
        same: dict[tuple[_Details, ...], list[str]] = {}
        for agent_id, when in by_agent.items():
            same.setdefault(tuple(when), []).append(agent_id)
        for cases, who in same.items():
            subject = f"“{task}”" if task is not None else "Everything without a known task"
            text, before_that = f"{subject} moves from “{old}” to “{new}”", ""
            if new is None:
                text, before_that = f"{subject} gets no model any more", f" It was “{old}” before."
            elif old is None:
                text, before_that = f"{subject} goes to “{new}”", " Before, it got no model."
            if len(who) < len(agents):
                text += f" for {quoted([names.agent(a) for a in who])}"
            if len(cases) < len(details):
                text += _when_details(cases)
            result.append(
                TrafficMove(
                    task=task,
                    before=old,
                    after=new,
                    agent_ids=tuple(who),
                    text=f"{text}.{before_that}",
                )
            )
    return result


def first_models(book: Book, task: str, at: datetime) -> list[str]:
    """The models that get this task now, by ID. The most usual one comes first."""
    agents, details = [agent.id for agent in book.settings.agents], _details(book)
    if len(agents) * len(details) > MAX_COMPARED:
        details = [(None, None, None)]
    found: Counter[str] = Counter()
    for agent_id, (data_class, region, user_group) in itertools.product(agents, details):
        request = Request(
            agent_id=agent_id,
            at=at,
            named_task=task,
            data_class=data_class,
            region=region,
            user_group=user_group,
        )
        found.update(decide(book, request).plan[:1])
    return [target_id for target_id, _ in found.most_common()]


def _tasks(*books: Book) -> list[str | None]:
    names = (t for b in books if b.settings.policy for t in b.settings.policy.tasks)
    return [*dict.fromkeys(names), None]


def _details(*books: Book) -> list[_Details]:
    """Each value that a rule or a limit asks about, and "not said"."""
    parts: list[Match] = []
    for book in books:
        if (policy := book.settings.policy) is not None:
            parts += [rule.when for rule in policy.rules]
            parts += [limit.when for limit in policy.limits]

    def values(name: str) -> list[str | None]:
        return [None, *dict.fromkeys(v for when in parts for v in getattr(when, name))]

    return list(itertools.product(values("data_classes"), values("regions"), values("user_groups")))


def _where(book: Book, request: Request) -> str | None:
    plan = decide(book, request).plan
    return book.targets[plan[0]].name if plan else None


def _when_details(when: Sequence[_Details]) -> str:
    def words(detail: _Details) -> str:
        found = [
            f"{what} “{value}”"
            for what, value in zip(
                ("the data class", "the region", "the user group"), detail, strict=True
            )
            if value is not None
        ]
        return " and ".join(found) or "no details"

    shown = [words(detail) for detail in when[:3]]
    more = f", and {len(when) - 3} more cases" if len(when) > 3 else ""
    return f" when the request has {'; or '.join(shown)}{more}"
