"""The test results that a router model can learn from (RTR-15).

A test run says for each case whether the model gave a good answer. Runs of several models with
the same version of a test set say which questions need the better model.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from statistics import fmean

from nx_gateway.decide import BYTES_PER_TOKEN, USUAL_OUTPUT_TOKENS, Book, cost_picos
from nx_gateway.settings import Target

from nx_engine.contracts.evaluation import EvaluationRun, RunState, SubjectKind
from nx_engine.modules.router.asking import messages_of
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.proofs import RUNS_TO_SEARCH, THE_MODEL_ALONE, quality_sets
from nx_engine.modules.router.targets import Targets

log = logging.getLogger(__name__)

#: A third of the cases is kept back for the exam. With fewer cases than this, the exam could
#: hardly tell anything from chance (proposed).
LEAST_CASES = 200
#: Only cases that some models do well and others do not show which model a question needs
#: (proposed).
LEAST_DIFFERENT = 30
LEAST_MODELS = 2
#: Of a larger test set, an even part is enough (proposed). The training takes seconds then.
MOST_CASES = 5_000


@dataclass(frozen=True, slots=True, kw_only=True)
class TestedModel:
    """A model that the rules can give the task."""

    __test__ = False

    target_id: str
    name: str
    version_id: str | None
    run_id: str | None
    """Its newest run with the chosen test set."""
    problem: str | None
    """Why the router model cannot learn about it."""
    cost_factor: float = 1
    """See ``nx_gateway.settings.LearnedModel``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Material:
    """What there is to train with, in numbers."""

    models: tuple[TestedModel, ...]
    test_set_id: str | None
    test_set_version: int | None
    test_set_name: str | None
    keys: tuple[str, ...]
    """The cases that every one of these models has answered, and somebody could grade."""
    passed: Mapping[str, tuple[bool, ...]]
    """For each such case, whether each model gave a good answer."""
    missing: tuple[str, ...]
    """Why a training is not possible now, with the numbers. Empty: it is possible."""

    @property
    def known(self) -> tuple[TestedModel, ...]:
        return tuple(model for model in self.models if model.problem is None)

    @property
    def different(self) -> int:
        return sum(len(set(passed)) > 1 for passed in self.passed.values())


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingCases:
    """What the training job gets. It keeps the questions in its memory only."""

    questions: tuple[str, ...]
    passed: tuple[tuple[bool, ...], ...]
    tokens: tuple[int, ...]


class LearnedCases:
    def __init__(self, parts: Parts, targets: Targets) -> None:
        self._parts = parts
        self._targets = targets

    def material(self, task: RoutingTask, book: Book) -> Material:
        """``book`` has the active policy."""
        if task.line_id is None:
            return _nothing(
                (),
                "This task has no model line, so nobody tests it. Choose its model line in the "
                "policy first.",
            )
        line_id = task.line_id
        wanted = _models_of(book, task.name)
        names = sorted(wanted)
        runs = self._targets.ask(
            "learned runs", f"{line_id} {' '.join(names)}", lambda: self._runs(line_id, wanted)
        )
        if not runs:
            tested = tuple(_tested(target, task.name, None) for target in wanted.values())
            return _nothing(
                tested,
                f"The test results of at least {LEAST_MODELS} models are needed. No model of "
                "this task has a finished test run.",
            )
        by_set: dict[tuple[str, int], dict[str, EvaluationRun]] = {}
        for run in runs:  # The newest first.
            of_set = by_set.setdefault((run.test_set_id, run.test_set_version), {})
            for target in wanted.values():
                if _is_about(run, target):
                    of_set.setdefault(target.id, run)
        # Dicts keep their order, so between equals the newest test set is the first one.
        (set_id, version), found = max(by_set.items(), key=lambda one: len(one[1]))
        models = tuple(
            _tested(target, task.name, found.get(target.id)) for target in wanted.values()
        )
        known = [model for model in models if model.problem is None]
        keys, passed = self._passed([model.run_id or "" for model in known])
        material = Material(
            models=models,
            test_set_id=set_id,
            test_set_version=version,
            test_set_name=self._parts.evaluation.get_test_set(set_id).name,
            keys=keys,
            passed=passed,
            missing=(),
        )
        return replace(material, missing=_missing(material))

    def read(self, material: Material, book: Book) -> tuple[TrainingCases, tuple[TestedModel, ...]]:
        """The questions themselves, and the models with the factors for their costs."""
        assert material.test_set_id is not None
        lines = self._parts.evaluation.export_test_set(
            material.test_set_id, material.test_set_version
        )
        head, *cases = (json.loads(line) for line in lines)
        usable = [case for case in cases if case["key"] in material.passed]
        step = max(1.0, len(usable) / MOST_CASES)
        usable = [usable[int(n * step)] for n in range(min(len(usable), MOST_CASES))]
        prompt = head.get("system_prompt")
        tokens = [_tokens_of(messages_of(prompt, case)) for case in usable]
        read = TrainingCases(
            questions=tuple(str(case["question"]) for case in usable),
            passed=tuple(material.passed[case["key"]] for case in usable),
            tokens=tuple(tokens),
        )
        return read, tuple(
            replace(
                model, cost_factor=self._cost_factor(model, book.targets[model.target_id], tokens)
            )
            for model in material.known
        )

    def _runs(self, line_id: str, wanted: Mapping[str, Target]) -> list[EvaluationRun]:
        """Asked at most once a minute, because the screen looks here often."""
        sets = quality_sets(self._parts.evaluation, line_id)
        return [
            run
            for run in self._parts.evaluation.list_runs(line_id, limit=RUNS_TO_SEARCH)
            if run.state is RunState.SUCCEEDED
            and run.test_set_id in sets
            and any(_is_about(run, target) for target in wanted.values())
        ]

    def _passed(
        self, run_ids: Sequence[str]
    ) -> tuple[tuple[str, ...], dict[str, tuple[bool, ...]]]:
        if not run_ids:
            return (), {}
        each = [
            self._targets.ask("results", run_id, partial(self._of_run, run_id))
            for run_id in run_ids
        ]
        passed = {}
        for key in each[0]:
            answers = [results.get(key) for results in each]
            if None not in answers:
                passed[key] = tuple(bool(answer) for answer in answers)
        return tuple(passed), passed

    def _of_run(self, run_id: str) -> dict[str, bool | None]:
        return {result.key: result.passed for result in self._parts.evaluation.case_results(run_id)}

    def _cost_factor(self, model: TestedModel, target: Target, tokens: Sequence[int]) -> float:
        """Some models write much more than others. Their answers in the tests tell how much."""
        run = self._parts.evaluation.get_run(model.run_id or "")
        measured, currency = run.performance.cost_per_1000_cases_micros, run.performance.currency
        if not measured or run.finished_at is None or not tokens:
            return 1
        price = self._targets.price_then(target, run.finished_at)
        if price is None or price.currency != currency:
            return 1
        usual = fmean(cost_picos(price, count, USUAL_OUTPUT_TOKENS) for count in tokens)
        # For 1,000 cases, and in millionths: that is 1,000 times as much for one case.
        return measured * 1_000 / usual if usual > 0 else 1


def _models_of(book: Book, task: str) -> dict[str, Target]:
    """Each model that a rule of this task names. One that only answers when all others fail
    is no choice."""
    policy = book.settings.policy
    assert policy is not None
    ids = [
        target_id
        for rule in policy.rules
        if not rule.when.tasks or task in rule.when.tasks
        for target_id in rule.candidates
        if target_id != rule.last
    ]
    return {target_id: book.targets[target_id] for target_id in dict.fromkeys(ids)}


def _is_about(run: EvaluationRun, target: Target) -> bool:
    """A run with passages or a prompt of its own says nothing about the model alone."""
    subject = run.subject
    if target.version_id is not None:
        return subject.kind is SubjectKind.VERSION and subject.version_id == target.version_id
    return (
        target.model_id is not None
        and subject.kind in THE_MODEL_ALONE
        and subject.model_id == target.model_id
    )


def _tested(target: Target, task: str, run: EvaluationRun | None) -> TestedModel:
    problem = None
    if all(proof.task != task for proof in target.proofs):
        problem = "It has not passed the tests for this task, so it gets none of its requests."
    elif run is None:
        problem = "It has no finished run with this version of the test set."
    elif not target.is_free and not target.prices:
        problem = "Nobody knows its price."
    return TestedModel(
        target_id=target.id,
        name=target.name,
        version_id=target.version_id,
        run_id=run.id if run is not None else None,
        problem=problem,
    )


def _nothing(models: tuple[TestedModel, ...], why: str) -> Material:
    return Material(
        models=models,
        test_set_id=None,
        test_set_version=None,
        test_set_name=None,
        keys=(),
        passed={},
        missing=(why,),
    )


def _missing(material: Material) -> tuple[str, ...]:
    known, cases, different = len(material.known), len(material.keys), material.different
    if known < LEAST_MODELS:
        return (
            f"The results of at least {LEAST_MODELS} models with the same version of a test set "
            f"are needed, and there are results of {known}.",
        )
    found = []
    if cases < LEAST_CASES:
        found.append(
            f"{LEAST_CASES - cases} test cases are missing: at least {LEAST_CASES} are needed "
            f"that all of these models have answered, and there are {cases}."
        )
    if different < LEAST_DIFFERENT:
        found.append(
            f"{LEAST_DIFFERENT - different} cases with a difference are missing: at least "
            f"{LEAST_DIFFERENT} are needed that some models answer well and others do not, and "
            f"there are {different}."
        )
    return tuple(found)


def _tokens_of(messages: Sequence[Mapping[str, str]]) -> int:
    """As the gateway guesses it from the size of a request."""
    return len(json.dumps({"messages": list(messages)}, ensure_ascii=False).encode()) // (
        BYTES_PER_TOKEN
    )
