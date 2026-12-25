"""Whether a router model does better than the rules, on cases that it has not seen (RTR-15).

The exam uses the decision of the gateway itself, once with the rule alone and once with the
router model. What each model did on a case is known from its test run. So the exam knows what
each choice would have cost: the price of the answer, and the price of a wrong one. It holds no
text, and can be done again whenever a rule or a price has changed.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from statistics import NormalDist, fmean, stdev

from nx_gateway.decide import Book, Request, costs_to_choose, decide
from nx_gateway.learned import Chances
from nx_gateway.settings import BetterThanRule, Learned, Rule

from nx_engine.modules.router.policy_words import requests_for

#: With fewer other choices than this, chance alone could decide the exam (proposed).
LEAST_OTHER_CHOICES = 10
#: Two sides. So a router model that is no better passes in about 1 of 40 exams.
CERTAINTY = 0.95


class ExamResult(StrEnum):
    BETTER = "better"
    NOT_CERTAIN = "not_certain"
    """Not better than the rule, or it could be chance."""
    SAME_CHOICES = "same_choices"
    """It nearly always chooses what the rule chooses."""
    BEST_MODEL_IS_AS_GOOD = "best_model_is_as_good"
    """Better than the rule, but the best model for every question does as well."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ExamCase:
    """A case that the router model has not seen. The models are in the order of training."""

    tokens: int
    is_familiar: bool
    passed: tuple[bool, ...]
    chances: tuple[tuple[float, ...], ...]
    """For each model one chance for each vote."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Way:
    """One way to choose the models, over all cases of the exam."""

    right: float
    """The share of good answers."""
    answer_picos: float
    """What an answer costs on average."""
    with_mistakes_picos: float
    """The same with the price of the wrong answers."""
    models: Mapping[str, float]
    """The share of the cases that each model gets."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Compared:
    """One rule, for all requests that can choose from the same models."""

    rule_id: str
    target_ids: tuple[str, ...]
    """In the order in which the rule wants them."""
    data_class: str | None
    region: str | None
    user_group: str | None
    """One example of such a request."""
    cases: int
    other_choices: int
    decided: float
    """The share of the cases in which the router model was sure enough."""
    familiar: float
    """The share of the cases that are like those of the training."""
    wanted: Mapping[str, float]
    """How often it finds each model the best one, sure or not."""
    rule: Way
    best: Way
    best_target_id: str
    """The one that was the best model for everything in the cases of the training."""
    router: Way
    saves_picos: float
    """For each request, against the rule. Below zero: it costs more."""
    saves_at_least: float
    saves_at_most: float
    result: ExamResult

    @property
    def as_better(self) -> BetterThanRule:
        return BetterThanRule(rule_id=self.rule_id, target_ids=self.target_ids)


def compare(
    book: Book,
    learned: Learned,
    cases: Sequence[ExamCase],
    passed_in_training: Mapping[str, float],
    at: datetime,
) -> list[Compared]:
    """``book`` has the active policy, without router models, moves and budgets."""
    seen: set[tuple[str, frozenset[str]]] = set()
    found = []
    for request in requests_for(book, learned.task, at):
        decision = decide(book, request)
        if not decision.rule_ids:
            continue
        rule = rule_of(book, decision.rule_ids[0])
        costs = costs_to_choose(book, learned, rule, request, decision.candidates)
        kind = (decision.rule_ids[0], frozenset(costs))
        if len(costs) < 2 or kind in seen:
            continue
        seen.add(kind)
        better = BetterThanRule(
            rule_id=kind[0],
            target_ids=tuple(c.target_id for c in decision.candidates if c.target_id in costs),
        )
        found.append(_exam(book, learned, request, better, cases, passed_in_training))
    return found


def _exam(
    book: Book,
    learned: Learned,
    request: Request,
    better: BetterThanRule,
    cases: Sequence[ExamCase],
    passed_in_training: Mapping[str, float],
) -> Compared:
    learned = learned.model_copy(update={"better": (better,)})
    book = Book(book.settings.model_copy(update={"learned": (learned,)}))
    decides = rule_of(book, better.rule_id)
    places = {model.target_id: at for at, model in enumerate(learned.models)}
    each: list[tuple[ExamCase, Mapping[str, float]]] = []
    by_rule, by_router, wanted, sure = [], [], Counter[str](), 0
    for case in cases:
        asked = replace(request, input_tokens=case.tokens)
        chances = Chances(
            {name: case.chances[place] for name, place in places.items()}, case.is_familiar
        )
        rule = decide(book, asked)
        router = decide(book, asked, chances_for=lambda _, said=chances: said)  # type: ignore[misc]
        assert router.advice is not None  # The rule has at least two models to choose from.
        sure += router.advice.decided
        wanted[router.advice.target_id] += 1
        each.append((case, costs_to_choose(book, learned, decides, asked, rule.candidates)))
        by_rule.append(rule.plan[0])
        by_router.append(router.plan[0])

    wrong = learned.wrong_picos

    def way(chosen: Iterable[str]) -> tuple[Way, list[float]]:
        """Also what each case costs, with the mistakes."""
        chosen = list(chosen)
        right = [case.passed[places[name]] for (case, _), name in zip(each, chosen, strict=True)]
        answers = [costs[name] for (_, costs), name in zip(each, chosen, strict=True)]
        whole = [cost + (not good) * wrong for cost, good in zip(answers, right, strict=True)]
        shares = Counter(chosen)
        return (
            Way(
                right=fmean(right),
                answer_picos=fmean(answers),
                with_mistakes_picos=fmean(whole),
                models={name: shares[name] / len(cases) for name in better.target_ids},
            ),
            whole,
        )

    best = min(
        better.target_ids,
        key=lambda name: (
            fmean(costs[name] for _, costs in each) + (1 - passed_in_training[name]) * wrong
        ),
    )
    (rule_way, rule_costs), (router_way, router_costs) = way(by_rule), way(by_router)
    best_way, _ = way(itertools.repeat(best, len(cases)))
    saved = [old - new for old, new in zip(rule_costs, router_costs, strict=True)]
    mean, margin = _interval(saved)
    others = sum(old != new for old, new in zip(by_rule, by_router, strict=True))
    if others < LEAST_OTHER_CHOICES:
        result = ExamResult.SAME_CHOICES
    elif mean - margin <= 0:
        result = ExamResult.NOT_CERTAIN
    elif router_way.with_mistakes_picos >= best_way.with_mistakes_picos:
        result = ExamResult.BEST_MODEL_IS_AS_GOOD
    else:
        result = ExamResult.BETTER
    return Compared(
        rule_id=better.rule_id,
        target_ids=better.target_ids,
        data_class=request.data_class,
        region=request.region,
        user_group=request.user_group,
        cases=len(cases),
        other_choices=others,
        decided=sure / len(cases),
        familiar=fmean(case.is_familiar for case in cases),
        wanted={name: wanted[name] / len(cases) for name in better.target_ids},
        rule=rule_way,
        best=best_way,
        best_target_id=best,
        router=router_way,
        saves_picos=mean,
        saves_at_least=mean - margin,
        saves_at_most=mean + margin,
        result=result,
    )


def rule_of(book: Book, rule_id: str) -> Rule:
    assert book.settings.policy is not None
    return next(rule for rule in book.settings.policy.rules if rule.id == rule_id)


def _interval(values: Sequence[float]) -> tuple[float, float]:
    """The mean and its 95% margin, from the t distribution."""
    if len(values) < 2:
        return (fmean(values) if values else 0.0), math.inf
    free, z = len(values) - 1, NormalDist().inv_cdf((1 + CERTAINTY) / 2)
    # The first two terms of Cornish and Fisher. From 20 cases on, it is right to 0.002.
    t = z + (z**3 + z) / (4 * free) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * free**2)
    return fmean(values), t * stdev(values) / math.sqrt(len(values))
