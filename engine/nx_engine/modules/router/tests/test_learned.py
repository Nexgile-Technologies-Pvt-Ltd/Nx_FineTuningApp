"""A router model learns from test results which model a question needs. Everything here is
made up, see ``known_routes.py``."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest
import threadpoolctl  # type: ignore[import-untyped]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nx_gateway.decide import LEARNED, Book, Decision, Request, decide
from nx_gateway.learned import chances_for
from nx_gateway.settings import Learned, Settings

from nx_engine.contracts.evaluation import CaseResult, EvaluationRun, Performance, Subject
from nx_engine.contracts.pricing import Money, TokenRates
from nx_engine.contracts.registry import GateOpenError, GateState
from nx_engine.contracts.router import (
    DecisionFilter,
    ModelKind,
    RolloutStep,
    Router,
    RouterNotFoundError,
)
from nx_engine.core import jobs, registry
from nx_engine.core.jobs import Job, JobState
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, OTHER_STUDENT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_TOKEN_PRICES
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.router import learned_api, tasks
from nx_engine.modules.router.learned import (
    JOB,
    NotBetterError,
    TrainingNotPossibleError,
    exam_model,
    is_for_the_exam,
    learn_from,
)
from nx_engine.modules.router.learned_cases import LEAST_CASES, LEAST_DIFFERENT, TrainingCases
from nx_engine.modules.router.learned_exam import Compared, ExamResult, _interval, compare
from nx_engine.modules.router.learned_math import StoppedError
from nx_engine.modules.router.learned_store import RouterModel, Trained
from nx_engine.modules.router.learned_use import LEAST_REQUESTS, ChangeOfUse
from nx_engine.modules.router.policy import RoutingLimit, RoutingMatch, RoutingPolicy, RoutingTask
from nx_engine.modules.router.service import RouterService

from .known_routes import BEST, LEGAL, MODELS, SIMPLE, SUMS, KnownCase, known_cases
from .support import World, until
from .test_confidence import InThisProcess
from .test_log import item
from .test_policy import CLAIMS, FRAUD, activate, ask, policy, rule

DOLLAR = 1_000_000
IDS = {"small": OPEN_STUDENT_ID, "calculating": OTHER_STUDENT_ID, "large": OPEN_TEACHER_ID}
#: Dollars for a million tokens in and out, in micro-units.
PRICES = {
    "small": (100_000, 400_000),
    "calculating": (500_000, 2_000_000),
    "large": (4_000_000, 20_000_000),
}


class Stage:
    """Three models that were tested with the same made-up cases."""

    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = world
        self.learned = world.router.learned
        self.submitted: list[dict[str, Any]] = []
        self.numbers = 0
        self.known: list[KnownCase] = known_cases(900)
        self.ungraded: set[tuple[str, int]] = set()
        monkeypatch.setattr(tasks, "_router", lambda: world.router)
        object.__setattr__(self.learned._parts, "submit", self._submit)
        world.pricing._token_prices = tuple(
            replace(
                SAMPLE_TOKEN_PRICES[0],
                id=f"price-{name}",
                model=IDS[name],
                rates=(TokenRates(*rates),),
            )
            for name, rates in PRICES.items()
        )
        world.evaluation.export_test_set = self._export  # type: ignore[method-assign, assignment]
        world.evaluation.case_results = self._results  # type: ignore[method-assign, assignment]
        self.models = {name: self.add(name) for name in MODELS}
        self.agent = world.add_agent(self.models["large"])
        activate(world, self.policy())

    def add(self, name: str, **values: Any) -> str:
        """A model that has passed the tests."""
        self.test(name)
        values = {"model_id": IDS[name], "price_path": SAMPLE_DIRECT} | values
        return self.world.add_model(name=f"Sample: {name.title()}", **values)

    def test(self, name: str, **performance: Any) -> EvaluationRun:
        evaluation = self.world.evaluation
        evaluation.set_result(IDS[name], passed=195)
        run = evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(IDS[name]))
        run = replace(run, performance=Performance(**performance))
        evaluation.runs[run.id] = run
        return run

    def policy(self, *names: str, choose: str = "cheapest", **values: Any) -> RoutingPolicy:
        models = [self.models[name] for name in names or MODELS]
        return policy(rule("Claims", *models, choose=choose, tasks=(CLAIMS,)), **values)

    def _export(self, *_: Any) -> Iterator[str]:
        cases = [
            {"key": f"case-{at}", "question": case.question, "reference": "Sample"}
            for at, case in enumerate(self.known)
        ]
        return iter([json.dumps(line) for line in ({"format": "nx.test_set/v1"}, *cases)])

    def _results(self, run_id: str) -> list[CaseResult]:
        model_id = self.world.evaluation.runs[run_id].subject.model_id
        name = next(name for name, one in IDS.items() if one == model_id)
        return [
            CaseResult(
                key=f"case-{at}",
                slice="Sample",
                passed=None if (name, at) in self.ungraded else case.passed.get(name),
            )
            for at, case in enumerate(self.known)
        ]

    def _submit(self, kind: str, payload: dict[str, Any], project_id: str, **values: Any) -> str:
        self.submitted.append({"kind": kind, "payload": payload, "project_id": project_id} | values)
        return f"job-{len(self.submitted)}"

    def train(self, cents: int = 5) -> RouterModel:
        """A wrong answer costs this much."""
        self.world.router.targets.forget_checks()
        started = self.learned.start(CLAIMS, Money(micros=cents * 10_000, currency="USD"))
        job = InThisProcess(str(started.job_id))
        tasks.train_router_model(cast(jobs.Running, job), self.submitted[-1]["payload"])
        return self.learned.get(started.id)

    def settings(self) -> Settings:
        """What the gateway gets now."""
        return self.world.router.snapshot().bundle.settings

    def decide(self, book: Book, question: str, **values: Any) -> Decision:
        """As the gateway does it."""
        fields: dict[str, Any] = {"named_task": CLAIMS, "input_tokens": 60} | values
        request = Request(agent_id=self.agent, at=self.world.now or datetime.now(UTC), **fields)
        return decide(book, request, chances_for=lambda one: chances_for(one, question))

    def ask(self, questions: Sequence[str]) -> None:
        """These requests came and were answered. Now they are in the log."""
        book, items = self.world.router.snapshot().book, []
        for question in questions:
            decision = self.decide(book, question)
            details: dict[str, Any] = {"task_known_by": "name", "request_tokens": 60}
            if decision.advice is not None:
                details["router_model"] = decision.advice.as_dict()
            values: dict[str, Any] = {
                "agent_id": self.agent,
                "target_id": decision.plan[0],
                "task": CLAIMS,
                "input_tokens": 60,
                "output_tokens": 100,
                "decision": decision.as_dict(book),
                "details": details,
            }
            self.numbers += 1
            at = self.world.now or datetime.now(UTC)
            items.append(item(self.numbers, at, **values))
        self.world.router.store("start-1", items)
        self.world.router.ledger.catch_up()

    def route(self, question: str, **values: Any) -> str | None:
        found = self.decide(self.world.router.snapshot().book, question, **values).plan
        names = {target_id: name for name, target_id in self.models.items()}
        return names.get(found[0]) if found else None


@pytest.fixture
def stage(world: World, monkeypatch: pytest.MonkeyPatch) -> Stage:
    return Stage(world, monkeypatch)


# The fixture with the known best routes


def test_it_finds_the_best_model_for_questions_that_nobody_has_shown_it(stage: Stage) -> None:
    trained = stage.train()
    assert (trained.state, trained.cases) == ("done", 900)
    assert 250 < trained.exam_cases < 350
    [exam] = stage.learned.compared(trained.id)
    assert exam.result is ExamResult.BETTER
    # The rule takes the cheapest one for everything. "Always the best" is the large one.
    assert exam.rule.models[stage.models["small"]] == 1
    assert exam.best_target_id == stage.models["large"]
    assert exam.router.right > 0.9 > 0.6 > exam.rule.right
    assert exam.best.right > 0.93
    whole = [way.with_mistakes_picos for way in (exam.router, exam.best, exam.rule)]
    assert whole == sorted(whole)
    assert 0 < exam.saves_at_least < exam.saves_picos < exam.saves_at_most

    stage.learned.turn_on(trained.id)
    other = known_cases(300, seed=2)
    routes = Counter((case.kind, stage.route(case.question)) for case in other)
    found = sum(count for (kind, model), count in routes.items() if model == BEST[kind])
    assert found > 0.95 * len(other), routes


def test_the_job_reads_the_test_results_and_asks_no_model(stage: Stage) -> None:
    trained = stage.train()
    [job] = stage.submitted
    assert (job["kind"], job["project_id"]) == (JOB, CLAIMS_PROJECT_ID)
    assert job["title"] == f"Train a router model for “{CLAIMS}”"
    assert not stage.world.cost.entries().items
    assert [model.name for model in trained.models] == [
        "Sample: Small",
        "Sample: Calculating",
        "Sample: Large",
    ]
    assert trained.models[2].passed_in_training > 0.9


def test_no_text_of_the_cases_is_stored_or_sent_to_the_gateway(stage: Stage) -> None:
    marker = "okapimarker"
    stage.known = [replace(c, question=f"{c.question} {marker}") for c in stage.known]
    trained = stage.train()
    stage.learned.turn_on(trained.id)
    stage.learned.try_question(trained.id, f"Where is my {marker} form for the house?")
    stored = stage.world.stored()
    assert trained.id in stored and marker not in stored
    [learned] = stage.settings().learned
    assert marker not in learned.model_dump_json()
    # A word of the questions would be there if words were kept.
    assert "negligence" not in stored and "negligence" not in learned.model_dump_json()


# Hard limits first


def test_hard_limits_count_before_the_router_model(stage: Stage) -> None:
    eu = stage.models["small"], stage.models["calculating"]
    stage.models["large"] = stage.add("large", region="us")
    limit = RoutingLimit(
        id="eu",
        name="Personal data stays in the EU",
        when=RoutingMatch(data_classes=("personal",)),
        regions=("eu",),
    )
    known = {"data_classes": ("personal", "public"), "regions": ("eu", "us")}
    activate(stage.world, stage.policy(limits=(limit,)).model_copy(update=known))
    trained = stage.train()
    stage.learned.turn_on(trained.id)
    legal = [case.question for case in known_cases(200, seed=3) if case.kind == LEGAL]
    free = Counter(stage.route(question, data_class="public") for question in legal)
    assert free["large"] > 0.9 * len(legal)
    for question in legal:
        for data_class in ("personal", None, "something else"):
            assert stage.route(question, data_class=data_class) in ("small", "calculating")
    # There was one exam for each set of models that a request can choose from.
    exams = stage.learned.compared(trained.id)
    assert {frozenset(exam.target_ids) for exam in exams} == {
        frozenset(eu),
        frozenset((*eu, stage.models["large"])),
    }


def test_a_model_that_loses_its_tests_gets_nothing(stage: Stage) -> None:
    stage.learned.turn_on(stage.train().id)
    question = next(case.question for case in known_cases(50) if case.kind == LEGAL)
    assert stage.route(question) == "large"
    stage.world.evaluation.set_result(IDS["large"], passed=20)
    stage.world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(IDS["large"]))
    stage.world.router.targets.forget_checks()
    # Nobody has compared the rule with the router model for the two models that are left.
    assert stage.route(question) in ("small", "calculating")


# Only when it beats the rules


def test_with_results_that_do_not_follow_from_the_text_it_stays_off(stage: Stage) -> None:
    models = {name: dict.fromkeys(BEST, 0.8) for name in MODELS}
    stage.known = known_cases(600, models=models)
    trained = stage.train()
    [exam] = stage.learned.compared(trained.id)
    assert exam.result in (ExamResult.SAME_CHOICES, ExamResult.NOT_CERTAIN)
    with pytest.raises(NotBetterError, match="does not beat the rules"):
        stage.learned.turn_on(trained.id)
    assert not stage.settings().learned


def test_when_one_model_does_everything_best_nobody_needs_it(stage: Stage) -> None:
    models = {
        "small": dict.fromkeys(BEST, 0.5),
        "calculating": dict.fromkeys(BEST, 0.52),
        "large": dict.fromkeys(BEST, 0.97),
    }
    stage.known = known_cases(900, models=models)
    trained = stage.train(cents=100)
    [exam] = stage.learned.compared(trained.id)
    assert exam.result is ExamResult.BEST_MODEL_IS_AS_GOOD
    with pytest.raises(NotBetterError):
        stage.learned.turn_on(trained.id)


def test_the_training_calculates_with_one_thread() -> None:
    """With more, a training took 200 times as long while the computer had other work."""

    def threads() -> set[int]:
        found = threadpoolctl.threadpool_info()
        return {one["num_threads"] for one in found if one["user_api"] == "blas"}

    before, during = threads(), set[int]()
    if not before:
        pytest.skip("This numpy has no threads that can be counted, such as on a Mac.")

    def on_step(_: float) -> bool:
        during.update(threads())
        return True

    learn_from(_training_cases(known_cases(LEAST_CASES)), on_step=on_step)
    assert during == {1}
    assert threads() == before


def test_a_router_model_that_is_no_better_seldom_passes_by_chance() -> None:
    """Here the text says nothing about the results. The exam allows chance 1 of 40 times."""
    passed = Counter(_result_by_chance(seed) for seed in range(60))
    assert passed[ExamResult.BETTER] <= 4, passed


def _result_by_chance(seed: int) -> ExamResult:
    cases = known_cases(260, seed=seed, text_says_it=False)
    trained = learn_from(_training_cases(cases))
    settings: dict[str, Any] = {
        "schema": "nx.gateway/v1",
        "targets": [
            {
                "id": name,
                "name": name,
                "kind": "open",
                "base_url": "https://models.example/v1",
                "upstream_model": name,
                "proofs": [{"task": CLAIMS, "evaluation_id": "run"}],
                "prices": [
                    {
                        "id": name,
                        "currency": "USD",
                        "starts_on": "2026-01-01",
                        "rates": [{"input_micros": low, "output_micros": high}],
                    }
                ],
            }
            for name, (low, high) in PRICES.items()
        ],
        "agents": [
            {"id": "agent", "slug": "agent", "name": "Agent", "project_id": "p", "target_id": None}
        ],
        "policy": {
            "version_id": "version",
            "number": 1,
            "tasks": [CLAIMS],
            "rules": [{"id": "rule", "name": "Rule", "candidates": list(PRICES)}],
        },
    }
    learned = exam_model(trained.weights, tuple(PRICES), trained.familiar).model_copy(
        update={"task": CLAIMS, "wrong_picos": 15 * 10**9, "currency": "USD"}
    )
    in_training = dict(zip(PRICES, trained.passed_in_training, strict=True))
    book = Book(Settings.model_validate(settings))
    [exam] = compare(book, learned, trained.exam, in_training, datetime.now(UTC))
    return exam.result


def test_a_wrong_answer_that_costs_little_changes_the_exam(stage: Stage) -> None:
    """Then the best model is seldom worth its price."""
    [dear] = stage.learned.compared(stage.train(cents=25).id)
    [cheap] = stage.learned.compared(stage.train(cents=1).id)
    large = stage.models["large"]
    assert cheap.router.models[large] < 0.1 < 0.3 < dear.router.models[large]


def test_the_exam_counts_again_when_the_rules_change(stage: Stage) -> None:
    trained = stage.train()
    stage.learned.turn_on(trained.id)
    [learned] = stage.settings().learned
    assert [one.rule_id for one in learned.better] == ["claims"]
    # A rule that does what the router model learned to do cannot be beaten by much. This one
    # wants the large model for everything, and the router model saves its price.
    activate(stage.world, stage.policy("large", "small", "calculating", choose="in_order"))
    [exam] = stage.learned.compared(trained.id)
    assert exam.rule.models[stage.models["large"]] == 1
    assert exam.result is ExamResult.BETTER and exam.saves_picos > 0
    # With only one model there is nothing to choose.
    activate(stage.world, stage.policy("small"))
    assert stage.learned.compared(trained.id) == []
    assert stage.settings().learned == ()
    assert stage.learned.get(trained.id).is_on


def test_the_exam_is_kept_until_something_changes(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage.learned.turn_on(stage.train().id)
    stage.settings()
    asked: list[int] = []

    def counted(*values: Any) -> list[Compared]:
        asked.append(1)
        return compare(*values)

    monkeypatch.setattr("nx_engine.modules.router.learned_store.compare", counted)
    for _ in range(3):
        stage.settings()
    assert not asked
    stage.world.now = datetime.now(UTC) + timedelta(days=1)
    stage.settings()
    assert len(asked) == 1


def test_a_new_router_model_replaces_the_old_one_when_it_is_turned_on(stage: Stage) -> None:
    first, second = stage.train(), stage.train(cents=6)
    stage.learned.turn_on(first.id)
    assert stage.learned.turn_on(first.id).is_on
    stage.learned.turn_on(second.id)
    assert (stage.learned.get(first.id).is_on, stage.learned.get(second.id).is_on) == (False, True)
    assert [one.id for one in stage.settings().learned] == [second.id]
    stage.learned.turn_off(second.id)
    assert stage.settings().learned == ()
    log = [entry.action for entry in stage.world.security.audit.entries]
    assert [
        action.removeprefix("router.router_model_") for action in log if "router_model" in action
    ][-4:] == ["turned_on", "turned_off", "turned_on", "turned_off"]
    # It can go on again.
    assert stage.learned.turn_on(first.id).is_on


# Too few results


def test_it_waits_for_a_decision_and_the_way_back_does_not(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It changes where requests go, as a new policy does (REG-4)."""
    trained = stage.train()
    gates = stage.world.gates
    monkeypatch.setattr(gates, "_on", True)
    with pytest.raises(GateOpenError):
        stage.learned.turn_on(trained.id)
    assert not stage.learned.get(trained.id).is_on and not stage.settings().learned
    [gate] = gates.list_gates(states=(GateState.OPEN,)).items
    assert gate.request.screen_path == "/router/router-model"
    [change], [exam] = gate.request.changes, gate.request.evidence
    assert change.before == "By the rule: 100% to “Sample: Small”"
    assert change.after is not None and "to “Sample: Large”" in change.after
    assert "good answers" in exam.value
    assert stage.world.router.approval.refresh(gate.request) == gate.request
    gates.approve_all()
    assert stage.learned.turn_on(trained.id).is_on
    assert not stage.learned.turn_off(trained.id).is_on
    assert stage.learned.turn_on(trained.id).is_on, "the same one, against the same rules"
    assert not gates.list_gates(states=(GateState.OPEN,)).items
    newer = stage.train()
    with pytest.raises(GateOpenError):
        stage.learned.turn_on(newer.id)
    assert stage.learned.get(trained.id).is_on, "the old one goes on until somebody said yes"


def test_too_few_cases_say_how_many_are_missing(stage: Stage) -> None:
    stage.known = known_cases(140)
    [task, _] = stage.learned.tasks()
    assert task.material.missing == (
        f"{LEAST_CASES - 140} test cases are missing: at least {LEAST_CASES} are needed that all "
        "of these models have answered, and there are 140.",
    )
    with pytest.raises(TrainingNotPossibleError, match="60 test cases are missing"):
        stage.train()
    assert not stage.submitted


def test_cases_that_all_models_do_alike_are_no_help(stage: Stage) -> None:
    same = {name: dict.fromkeys(BEST, 1.0) for name in MODELS}
    stage.known = [*known_cases(300, models=same), *known_cases(200)[:12]]
    [task, _] = stage.learned.tasks()
    different = sum(len(set(case.passed.values())) > 1 for case in stage.known)
    [missing] = task.material.missing
    assert missing.startswith(f"{LEAST_DIFFERENT - different} cases with a difference are missing")
    assert missing.endswith(f"and there are {different}.")


def test_cases_that_nobody_could_grade_do_not_count(stage: Stage) -> None:
    stage.ungraded = {("large", at) for at in range(100)} | {("small", at) for at in range(50, 150)}
    [task, _] = stage.learned.tasks()
    assert len(task.material.keys) == 750
    assert stage.train().cases == 750


def test_one_tested_model_is_not_enough(stage: Stage) -> None:
    for name in ("calculating", "large"):
        for run in list(stage.world.evaluation.runs.values()):
            if run.subject.model_id == IDS[name]:
                del stage.world.evaluation.runs[run.id]
    stage.world.router.targets.forget_checks()
    claims, fraud = stage.learned.tasks()
    assert claims.material.missing == (
        "The results of at least 2 models with the same version of a test set are needed, and "
        "there are results of 1.",
    )
    assert [model.problem is None for model in claims.material.models] == [True, False, False]
    # This task has no rule and no results at all.
    assert "No model of this task has a finished test run." in fraud.material.missing[0]


def test_a_task_without_a_model_line_has_no_tests(stage: Stage) -> None:
    named = (RoutingTask(name=CLAIMS), RoutingTask(name=FRAUD))
    activate(stage.world, stage.policy(tasks=named))
    assert "no model line" in stage.learned.tasks()[0].material.missing[0]


def test_only_results_with_the_same_version_of_a_test_set_are_compared(stage: Stage) -> None:
    newest = stage.test("small")
    stage.world.evaluation.runs[newest.id] = replace(newest, test_set_version=1)
    stage.world.router.targets.forget_checks()
    [task, _] = stage.learned.tasks()
    assert task.material.test_set_version == newest.test_set_version
    assert len(task.material.known) == 3


def test_short_questions_say_too_little(stage: Stage) -> None:
    stage.known = [replace(c, question=c.question.split()[0]) for c in stage.known]
    with pytest.raises(TrainingNotPossibleError, match="too short or too much alike"):
        stage.train()


def test_a_wrong_answer_needs_a_price_in_the_currency_of_the_models(stage: Stage) -> None:
    for wrong in (Money(micros=0, currency="USD"), Money(micros=10**16, currency="USD")):
        with pytest.raises(TrainingNotPossibleError, match="mistakes that cost nothing"):
            stage.learned.start(CLAIMS, wrong)
    with pytest.raises(TrainingNotPossibleError, match="prices in USD, and a wrong answer in EUR"):
        stage.learned.start(CLAIMS, Money(micros=DOLLAR, currency="EUR"))
    with pytest.raises(RouterNotFoundError):
        stage.learned.start("No such task", Money(micros=DOLLAR, currency="USD"))


# A new model


def test_a_new_model_gets_no_traffic_until_it_has_results(stage: Stage) -> None:
    """It has passed the tests and is the cheapest one, so the rule alone would take it."""
    stage.learned.turn_on(stage.train().id)
    new_id = "sample-conditional"
    IDS_WITH_NEW = IDS | {"new": new_id}
    evaluation = stage.world.evaluation
    evaluation.set_result(new_id, passed=195)
    price = replace(SAMPLE_TOKEN_PRICES[0], id="n", model=new_id, rates=(TokenRates(1, 1),))
    stage.world.pricing._token_prices += (price,)
    run = evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(IDS_WITH_NEW["new"]))
    evaluation.runs[run.id] = replace(run, test_set_version=1)
    new = stage.world.add_model(
        name="Sample: New", model_id=new_id, price_path=SAMPLE_DIRECT, kind=ModelKind.FRONTIER
    )
    stage.models["new"] = new
    activate(stage.world, stage.policy("new", "small", "calculating", "large"))
    routes = Counter(stage.route(case.question) for case in known_cases(100, seed=5))
    assert "new" not in routes and len(routes) == 3
    [task, _] = stage.learned.tasks()
    [without] = [model for model in task.material.models if model.problem]
    assert (without.name, without.problem) == (
        "Sample: New",
        "It has no finished run with this version of the test set.",
    )


# When the kinds of request change


def test_requests_like_those_of_the_exam_change_nothing(stage: Stage) -> None:
    trained = stage.learned.turn_on(stage.train().id)
    stage.ask([case.question for case in known_cases(300, seed=7)])
    use = stage.learned.use_of(trained, stage.learned.compared(trained.id))
    assert use is not None and use.changes == ()
    assert (use.requests, use.familiar > 0.95, use.decided > 0.8) == (300, True, True)


def test_other_kinds_of_requests_suggest_a_new_check(stage: Stage) -> None:
    trained = stage.learned.turn_on(stage.train().id)
    exams = stage.learned.compared(trained.id)
    only_legal = [case.question for case in known_cases(120, seed=7, kinds=(LEGAL,))]
    stage.ask(only_legal[: LEAST_REQUESTS - 1])
    use = stage.learned.use_of(trained, exams)
    # So few requests say nothing yet.
    assert use is not None and use.changes == ()
    stage.ask(only_legal)
    use = stage.learned.use_of(trained, exams)
    assert use is not None
    kinds = {(change.kind, change.target_id) for change in use.changes}
    assert (ChangeOfUse.OTHER_MODELS, stage.models["large"]) in kinds
    assert (ChangeOfUse.OTHER_MODELS, stage.models["small"]) in kinds


def test_questions_that_it_does_not_know_suggest_a_new_check(stage: Stage) -> None:
    trained = stage.learned.turn_on(stage.train().id)
    known = [case.question for case in known_cases(150, seed=7)]
    stage.ask([*known, *(f"Translate paragraph {n} into good Japanese please" for n in range(60))])
    use = stage.learned.use_of(trained, stage.learned.compared(trained.id))
    assert use is not None
    [change] = [change for change in use.changes if change.target_id is None]
    assert change.kind is ChangeOfUse.UNKNOWN_QUESTIONS
    assert change.now == pytest.approx(60 / 210, abs=0.02)
    assert change.in_exam < 0.03


# The log and the replay


def test_the_log_says_what_the_router_model_said(stage: Stage) -> None:
    trained = stage.learned.turn_on(stage.train().id)
    legal = next(case.question for case in known_cases(50, seed=9) if case.kind == LEGAL)
    stage.ask([legal])
    [entry] = stage.world.router.list_decisions(DecisionFilter()).items
    kept = json.loads(str(entry.details["router_model"]))
    assert (kept["learned_id"], kept["decided"]) == (trained.id, True)
    assert kept["target_id"] == entry.decision.target_id == stage.models["large"]
    assert set(kept["chances"]) == set(stage.models.values())


def test_a_replay_knows_what_the_router_model_decided(stage: Stage) -> None:
    """Without that, each of its choices would look like a move by the draft."""
    stage.learned.turn_on(stage.train().id)
    questions = [case.question for case in known_cases(60, seed=11)]
    stage.ask([*questions, "Translate this whole paragraph into good Japanese please"])
    replays = stage.world.router.replays
    same = replays.replay(stage.policy(), days=1).total
    assert (same.requests, same.moved, same.refused) == (61, 0, 0)
    # Only the small one is left for all, so the others move by this draft.
    other = replays.replay(stage.policy("small"), days=1).total
    expected = sum(stage.route(question) != "small" for question in questions)
    assert 30 < other.moved == expected


# When it is not sure


def test_a_question_that_it_does_not_know_goes_by_the_rule(stage: Stage) -> None:
    stage.learned.turn_on(stage.train().id)
    assert (
        stage.route("Bonjour, pourriez vous traduire cette lettre entière en japonais") == "small"
    )


# Steps of the job


def test_a_stopped_training_leaves_nothing_behind(stage: Stage) -> None:
    started = stage.learned.start(CLAIMS, Money(micros=DOLLAR, currency="USD"))
    job = InThisProcess("job-1")
    job.stopping = True
    tasks.train_router_model(cast(jobs.Running, job), {"learned_id": started.id})
    assert stage.learned.get(started.id).state == "running"
    with pytest.raises(TrainingNotPossibleError, match="in training already"):
        stage.learned.start(CLAIMS, Money(micros=DOLLAR, currency="USD"))
    ended = SimpleNamespace(state=JobState.CANCELLED, payload={"learned_id": started.id})
    ended.next_step = ended.reason = None
    stage.learned.job_ended(cast(Job, ended))
    found = stage.learned.get(started.id)
    assert (found.state, found.problem) == ("failed", "Somebody stopped the training.")
    with pytest.raises(NotBetterError, match="not trained to the end"):
        stage.learned.turn_on(started.id)
    with pytest.raises(TrainingNotPossibleError):
        stage.learned.try_question(started.id, "Where is my form?")


def test_the_training_can_be_stopped_in_the_middle() -> None:
    heard: list[float] = []

    def on_step(share: float) -> bool:
        heard.append(share)
        return len(heard) < 3

    with pytest.raises(StoppedError):
        learn_from(_training_cases(known_cases(300)), on_step=on_step)
    assert len(heard) == 3


def test_the_same_cases_always_give_the_same_router_model() -> None:
    cases = _training_cases(known_cases(300))
    first, second = learn_from(cases), learn_from(cases)
    assert first == second


def test_the_exam_never_shows_a_question_of_the_training() -> None:
    """Also when only a number in it is another one, or the case of the letters."""
    for case in known_cases(200):
        other = case.question.upper().replace("CONTRACT ", "CONTRACT 7")
        assert is_for_the_exam(case.question) == is_for_the_exam(other)


# What the answers cost


def test_a_model_that_writes_more_costs_more(stage: Stage) -> None:
    """The estimate is the same for all. The tests know how much each one really wrote."""
    finished = datetime.now(UTC) - timedelta(days=1)
    run = stage.test("large", cost_per_1000_cases_micros=200 * DOLLAR, currency="USD")
    stage.world.evaluation.runs[run.id] = replace(run, finished_at=finished)
    trained = stage.train()
    small, calculating, large = trained.models
    assert (small.cost_factor, calculating.cost_factor) == (1, 1)
    assert large.cost_factor > 10
    [exam] = stage.learned.compared(trained.id)
    # 200 dollars for 1,000 answers.
    assert exam.best.answer_picos == pytest.approx(0.2 * DOLLAR * 1_000_000, rel=0.05) or (
        exam.best_target_id != stage.models["large"]
    )


# Trying a question


def test_a_person_can_try_a_question(stage: Stage) -> None:
    trained = stage.train()
    legal = next(case.question for case in known_cases(50, seed=9) if case.kind == LEGAL)
    tried = stage.learned.try_question(trained.id, legal)
    assert tried.decision.advice is not None and tried.decision.advice.decided
    assert tried.decision.plan[0] == stage.models["large"]
    assert tried.decision.candidates[0].reason_code == LEARNED
    assert tried.rule_target_id == stage.models["small"]
    lowest = min(tried.with_mistakes_picos, key=lambda name: tried.with_mistakes_picos[name])
    assert lowest == stage.models["large"]


def test_the_test_field_of_the_policy_still_shows_the_rule(stage: Stage) -> None:
    stage.learned.turn_on(stage.train().id)
    assert ask(stage.world, stage.agent).target_id == stage.models["small"]


# The numbers


def test_the_interval_is_that_of_the_t_distribution() -> None:
    """2.0930 for 19 degrees of freedom, from any table."""
    values = [0.0, 1.0] * 10
    mean, margin = _interval(values)
    error = float(np.std(values, ddof=1)) / 20**0.5
    assert mean == 0.5
    assert margin / error == pytest.approx(2.0930, abs=0.002)


def test_the_gateway_reads_the_weights_as_the_training_wrote_them() -> None:
    """Both sides count the same words, so the model is right about its own cases."""
    cases = known_cases(900)
    trained = learn_from(_training_cases(cases))
    by_kind: dict[str, list[float]] = {}
    kept_back = [case for case in cases if is_for_the_exam(case.question)]
    for case, exam in zip(kept_back, trained.exam, strict=True):
        by_kind.setdefault(case.kind, []).append(float(np.mean(exam.chances[0])))
    assert np.mean(by_kind[SIMPLE]) > 0.85
    assert np.mean(by_kind[SUMS]) < 0.45 and np.mean(by_kind[LEGAL]) < 0.45


def _training_cases(cases: Sequence[KnownCase]) -> TrainingCases:
    return TrainingCases(
        questions=tuple(case.question for case in cases),
        passed=tuple(tuple(case.passed.values()) for case in cases),
        tokens=(60,) * len(cases),
    )


def test_the_settings_of_the_gateway_take_a_trained_router_model(stage: Stage) -> None:
    """The gateway reads JSON, and checks each part of it."""
    stage.learned.turn_on(stage.train().id)
    sent = json.loads(stage.settings().model_dump_json(by_alias=True))
    [learned] = Settings.model_validate(sent).learned
    assert isinstance(learned, Learned) and learned.task == CLAIMS
    assert stage.learned.get(learned.id).line_id == CLAIMS_LINE_ID


# From the screen


def test_the_screen_shows_it_from_the_test_results_to_the_switch(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It rests while the task moves in steps, and the screen says so."""
    monkeypatch.setattr("nx_engine.modules.router.web.current", lambda: stage.world.router)
    monkeypatch.setattr(stage.world.router, "start_if_used", lambda: None)
    app = FastAPI()
    app.include_router(learned_api.router)
    client = TestClient(app)
    before = client.get("/router-models").json()
    claims, _ = before["tasks"]
    assert (before["least_cases"], claims["cases"], claims["missing"]) == (LEAST_CASES, 900, [])
    assert (claims["currency"], claims["newest"], claims["active"]) == ("USD", None, None)

    trained = stage.train()
    found = client.get("/router-models").json()["tasks"][0]["newest"]
    assert (found["id"], found["state"], found["is_on"]) == (trained.id, "done", False)
    [exam] = found["exams"]
    assert (exam["result"], exam["best_name"]) == ("better", "Sample: Large")
    assert exam["rule"]["models"][0] == {
        "target_id": stage.models["small"],
        "name": "Sample: Small",
        "percent": 100.0,
    }
    # 500 tokens for an answer, and 0.40 dollars for a million of them.
    cost = int(exam["rule"]["answers_cost"]["amount_micros"])
    assert cost == pytest.approx(203_000, rel=0.02)
    assert int(exam["saves_at_least"]["amount_micros"]) > 0

    on = client.post(f"/router-models/{trained.id}/on").json()
    assert (on["is_on"], on["works_with"], on["use"]["requests"]) == (True, ["Claims"], 0)
    legal = next(case.question for case in known_cases(50, seed=9) if case.kind == LEGAL)
    tried = client.post(f"/router-models/{trained.id}/questions", json={"question": legal}).json()
    assert (tried["target_name"], tried["rule_target_name"]) == ("Sample: Large", "Sample: Small")
    assert tried["decided"]
    assert [guess["good_percent"] > 80 for guess in tried["guesses"]] == [False, False, True]

    assert not on["moves_in_steps"]
    steps = [RolloutStep(percent=10), RolloutStep(percent=100)]
    move = stage.world.router.rollouts.start(
        CLAIMS, stage.models["calculating"], reason="Sample", steps=steps
    )
    question = stage.decide(stage.world.router.snapshot().book, legal)
    assert question.advice is None
    assert client.get("/router-models").json()["tasks"][0]["active"]["moves_in_steps"]
    stage.world.router.rollouts.take_back(move.id, reason="Sample")
    question = stage.decide(stage.world.router.snapshot().book, legal)
    assert question.advice is not None and question.advice.decided
    assert not client.get("/router-models").json()["tasks"][0]["active"]["moves_in_steps"]
    assert not client.post(f"/router-models/{trained.id}/off").json()["is_on"]


def test_a_real_job_trains_a_router_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a process of its own, as in the app."""
    del client
    service = cast(RouterService, registry.get(Router))
    cases = _training_cases(known_cases(300))
    stored: list[Trained] = []
    monkeypatch.setattr(service.learned, "cases", lambda _: cases)
    monkeypatch.setattr(service.learned, "finish", lambda _, trained: stored.append(trained))
    job_id = jobs.submit(JOB, {"learned_id": "learned"}, CLAIMS_PROJECT_ID)
    over = (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)
    until(lambda: jobs.get(job_id).state in over, 60)
    assert jobs.get(job_id).state is JobState.SUCCEEDED, jobs.get(job_id).reason
    assert stored == [learn_from(cases)]
