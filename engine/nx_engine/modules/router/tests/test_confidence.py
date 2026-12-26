"""How well a confidence value shows the mistakes of a model. Every number is made up."""

from __future__ import annotations

import json
import random
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.cost import Activity, BudgetRefusedError, BudgetScope, CostFilter
from nx_engine.contracts.evaluation import Evaluation, Subject
from nx_engine.contracts.router import (
    DecisionFilter,
    ModelKind,
    Router,
    RouterError,
    RouterNotFoundError,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import jobs, registry
from nx_engine.core.jobs import JobState
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_TOKEN_PRICES
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FRAUD_LINE_ID
from nx_engine.modules.router import tasks
from nx_engine.modules.router.confidence import JOB, MOST_QUESTIONS, ConfidenceCheck
from nx_engine.modules.router.confidence_math import LEAST_OF_EACH, ConfidenceVerdict, measure
from nx_engine.modules.router.link import ModelGaveNoAnswerError, NoGatewayError
from nx_engine.modules.router.models import ConfidenceCheckRow
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.service import RouterService

from .support import World, until
from .test_budgets import budget
from .test_hard_cases import hard
from .test_policy import CLAIMS, FRAUD, activate, policy, rule

QUESTION, HISTORY, ANSWER = "marker-question-okapi", "marker-history-lynx", "marker-answer-newt"

# The numbers


def test_a_value_that_shows_mistakes_and_one_that_does_not() -> None:
    good = measure([(0.9, True)] * 50 + [(0.4, False)] * 20)
    assert (good.ranks_right, good.verdict) == (1.0, ConfidenceVerdict.USEFUL)
    by_limit = {at.limit: (at.caught, at.needless) for at in good.at_limits}
    assert by_limit[0.5] == (20, 0)
    assert by_limit[0.95] == (20, 50)

    dice = random.Random(3)
    noise = measure([(dice.random(), n % 3 > 0) for n in range(300)])
    assert noise.ranks_right == pytest.approx(0.5, abs=0.1)
    assert noise.verdict is ConfidenceVerdict.MEANS_LITTLE
    # Surer of its mistakes than of its right answers.
    assert (
        measure([(0.4, True)] * 50 + [(0.9, False)] * 20).verdict is ConfidenceVerdict.MEANS_LITTLE
    )


def test_the_same_value_for_everything_is_a_coin_toss() -> None:
    same = measure([(0.8, n % 2 == 0) for n in range(100)])
    assert (same.ranks_right, same.verdict) == (0.5, ConfidenceVerdict.MEANS_LITTLE)
    # A limit sends what is below it, not what is at it, as the gateway does.
    assert next(at for at in same.at_limits if at.limit == 0.8).caught == 0


def test_too_few_mistakes_say_nothing() -> None:
    few = measure([(0.9, True)] * 100 + [(0.4, False)] * (LEAST_OF_EACH - 1))
    assert (few.verdict, few.wrong) == (ConfidenceVerdict.TOO_FEW, LEAST_OF_EACH - 1)
    none = measure([(0.9, True)] * 100)
    assert (none.verdict, none.ranks_right) == (ConfidenceVerdict.TOO_FEW, None)


def test_the_area_is_the_share_of_pairs_and_the_range_is_that_of_hanley_and_mcneil() -> None:
    dice = random.Random(5)
    right = [round(dice.betavariate(5, 2), 2) for _ in range(40)]
    wrong = [round(dice.betavariate(3, 3), 2) for _ in range(30)]
    found = measure([(v, True) for v in right] + [(v, False) for v in wrong])
    pairs = [1.0 if w < r else 0.5 if w == r else 0.0 for r in right for w in wrong]
    area = sum(pairs) / len(pairs)
    assert found.ranks_right == pytest.approx(area)
    # The formula from the paper, written out once more.
    q1, q2 = area / (2 - area), 2 * area * area / (1 + area)
    variance = area * (1 - area) + 29 * (q1 - area * area) + 39 * (q2 - area * area)
    error = (variance / (30 * 40)) ** 0.5
    assert found.ranks_right_low == pytest.approx(area - 1.96 * error)


# The test of a model


class Told:
    """Plays the model: what the gateway says for each question."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.answer: Callable[[int], dict[str, Any]] = lambda _number: {}
        self._lock = threading.Lock()

    def __call__(self, target_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.asked.append((target_id, dict(payload)))
        number = int(re.findall(r"\d+", payload["messages"][-1]["content"])[-1])
        return {
            "text": f"right {number}",
            "refused": False,
            "finish_reason": "stop",
            "confidence": 0.9,
            "input_tokens": 100,
            "cached_input_tokens": None,
            "output_tokens": 10,
            "usage_estimated": False,
            "total_ms": 200.0,
        } | self.answer(number)


class InThisProcess:
    """A job without a process of its own."""

    stopping = False

    def __init__(self, job_id: str) -> None:
        self.id = job_id
        self.seen: list[tuple[int, int | None]] = []

    def progress(self, done: int, total: int | None = None, note: str | None = None) -> None:
        self.seen.append((done, total))

    def in_engine(self, function: Callable[..., Any], *args: Any) -> Any:
        return function(*args)


class Stage:
    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world, self.told = world, Told()
        self.checks = world.router.confidence
        self.submitted: list[dict[str, Any]] = []
        world.router.asking._ask = self.told
        monkeypatch.setattr(tasks, "_router", lambda: world.router)
        object.__setattr__(self.checks._parts, "submit", self._submit)
        # A made-up price for the made-up model, and tests that it has passed.
        world.pricing._token_prices = (replace(SAMPLE_TOKEN_PRICES[0], model=OPEN_STUDENT_ID),)
        world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(OPEN_STUDENT_ID))
        self.model = world.add_model(name="Sample: Small", price_path=SAMPLE_DIRECT)
        world.add_agent(self.model)
        self.strong = world.add_model(name="Sample: Strong", kind=ModelKind.FRONTIER)
        activate(
            world,
            policy(rule("Claims", self.model), hard_cases=(hard(self.strong, tasks=(CLAIMS,)),)),
        )

    def _submit(self, kind: str, payload: dict[str, Any], project_id: str, **values: Any) -> str:
        self.submitted.append({"kind": kind, "payload": payload, "project_id": project_id} | values)
        return f"job-{len(self.submitted)}"

    def cases(self, count: int, **head: Any) -> None:
        lines = [json.dumps({"format": "nx.test_set/v1"} | head)]
        lines += [
            json.dumps({"question": f"{QUESTION} {n}", "reference": f"right {n}"})
            for n in range(count)
        ]
        self.world.evaluation.export_test_set = lambda *_: iter(lines)  # type: ignore[method-assign, assignment]

    def run(self) -> ConfidenceCheck:
        check = self.checks.start(CLAIMS, self.model)
        job = InThisProcess(str(check.job_id))
        tasks.check_confidence(cast(jobs.Running, job), self.submitted[-1]["payload"])
        return self.checks.get(check.id)

    def shown(self, task: str = CLAIMS) -> Sequence[Any]:
        policy = self.world.router.routing.policies.active().intact()
        return self.checks.models_of(next(t for t in policy.tasks if t.name == task))


@pytest.fixture
def stage(world: World, monkeypatch: pytest.MonkeyPatch) -> Stage:
    return Stage(world, monkeypatch)


def test_the_screen_says_how_well_the_value_shows_mistakes(stage: Stage) -> None:
    stage.cases(60)
    # Every third answer is wrong, and mostly the model is less sure of it.
    stage.told.answer = lambda n: {"text": "wrong", "confidence": 0.5} if n % 3 == 0 else {}
    check = stage.run()
    assert (check.state, check.questions, check.without_answer) == ("done", 60, 0)
    assert check.measured is not None
    assert (check.measured.wrong, check.measured.right) == (20, 40)
    assert check.measured.verdict is ConfidenceVerdict.USEFUL
    (shown,) = stage.shown()
    assert shown.check.id == check.id
    # The limit of the active rule is in the table, with the usual ones.
    at = {a.limit: a.caught for a in shown.check.measured.at_limits}
    assert at[0.6] == 20
    assert at[0.5] == 0
    (job,) = stage.submitted
    assert job["title"] == "Test the confidence value of Sample: Small"
    assert job["project_id"] == CLAIMS_PROJECT_ID


def test_the_model_gets_what_it_gets_in_a_test_run(stage: Stage) -> None:
    case = {
        "question": f"{QUESTION} 1",
        "reference": "right 1",
        "history": [{"role": "user", "content": HISTORY}, {"role": "assistant", "content": "Yes"}],
    }
    without_reference = {"question": "No answer 2"}
    lines = [{"system_prompt": "Be brief."}, case, without_reference]
    stage.world.evaluation.export_test_set = lambda *_: iter(map(json.dumps, lines))  # type: ignore[method-assign, assignment]
    assert stage.run().questions == 1
    ((target_id, payload),) = stage.told.asked
    assert target_id == stage.model
    assert payload["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": HISTORY},
        {"role": "assistant", "content": "Yes"},
        {"role": "user", "content": f"{QUESTION} 1"},
    ]


def test_a_large_test_set_gives_an_even_part(stage: Stage) -> None:
    stage.cases(1_000)
    assert stage.run().questions == MOST_QUESTIONS
    asked = sorted(int(p["messages"][-1]["content"].split()[-1]) for _, p in stage.told.asked)
    assert asked == list(range(0, 1_000, 5))


def test_a_model_without_such_a_value_is_asked_once(stage: Stage) -> None:
    stage.cases(60)
    stage.told.answer = lambda n: {"confidence": None}
    check = stage.run()
    assert (check.state, check.says_confidence, check.measured) == ("done", False, None)
    assert len(stage.told.asked) == 1


def test_a_model_that_does_not_work_ends_the_test_early(stage: Stage) -> None:
    stage.cases(60)

    def fail(_: int) -> dict[str, Any]:
        raise ModelGaveNoAnswerError("model_failed", "Sample: it broke.", "Look at it.")

    stage.told.answer = fail
    with pytest.raises(RouterError, match="it broke"):
        stage.run()
    assert len(stage.told.asked) == tasks.FAILED_AT_START


def test_single_failures_are_counted(stage: Stage) -> None:
    stage.cases(60)

    def some(number: int) -> dict[str, Any]:
        if number in (0, 7, 8):
            raise ModelGaveNoAnswerError("model_failed", "Sample: it broke.", "Look at it.")
        return {"confidence": None} if number == 9 else {}

    stage.told.answer = some
    check = stage.run()
    assert (check.without_answer, check.measured and check.measured.right) == (4, 56)


def test_the_questions_are_in_the_ledger_and_not_in_the_log(stage: Stage) -> None:
    stage.cases(20)
    check = stage.run()
    evaluation = CostFilter(line_id=CLAIMS_LINE_ID, activity=Activity.EVALUATION)
    entries = stage.world.cost.entries(evaluation).items
    assert len(entries) == 20
    assert {entry.entry.scope.job_id for entry in entries} == {check.job_id}
    price = SAMPLE_TOKEN_PRICES[0].rates[0]
    assert {entry.amount and entry.amount.micros for entry in entries} == {
        (100 * price.input_micros + 10 * price.output_micros) // 1_000_000
    }
    assert not stage.world.router.list_decisions(DecisionFilter()).items


def test_a_gateway_that_goes_away_ends_the_test_and_asks_no_more(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the thread that collects the answers is slow, as on a busy computer."""
    monkeypatch.setattr(InThisProcess, "progress", lambda *_: time.sleep(0.02))
    stage.cases(200)

    def gone(number: int) -> dict[str, Any]:
        if number >= 20:
            raise NoGatewayError("The gateway does not answer.")
        return {}

    stage.told.answer = gone
    with pytest.raises(NoGatewayError):
        stage.run()
    # The 20 good ones, and at most one more in each thread.
    assert len(stage.told.asked) <= 20 + tasks.AT_ONCE


def test_a_used_up_budget_ends_the_test(stage: Stage) -> None:
    stage.cases(60)
    stage.world.cost.set_budget(budget(BudgetScope.PROJECT, CLAIMS_PROJECT_ID, 1))
    with pytest.raises(BudgetRefusedError):
        stage.run()
    assert not stage.told.asked


def test_no_text_is_stored(stage: Stage) -> None:
    stage.cases(30)
    stage.told.answer = lambda n: {"text": f"{ANSWER} {n}"}
    stage.run()
    for file in stage.world.folder.glob("workspace.db*"):
        content = file.read_bytes()
        assert not any(word.encode() in content for word in (QUESTION, ANSWER)), file.name
    assert not any(word in str(stage.world.security.audit.entries) for word in (QUESTION, ANSWER))


def test_graders_that_cannot_work_say_so(stage: Stage) -> None:
    stage.cases(20)
    stage.world.evaluation.grading_problem = "Sample: a person has to grade this."
    check = stage.run()
    assert (check.state, check.problem) == ("failed", "Sample: a person has to grade this.")
    assert check.next_step


def test_what_cannot_be_tested_says_why(stage: Stage) -> None:
    stage.cases(20)
    with pytest.raises(RouterNotFoundError):
        stage.checks.start("Nobody knows it", stage.model)
    with pytest.raises(RouterNotFoundError):
        stage.checks.start(CLAIMS, stage.strong)  # It does not get this task.
    first = stage.checks.start(CLAIMS, stage.model)
    with pytest.raises(RouterError, match="runs already"):
        stage.checks.start(CLAIMS, stage.model)
    job = cast(jobs.Job, _Ended({"check_id": first.id}, JobState.CANCELLED))
    stage.checks.job_ended(job)
    ended = stage.checks.get(first.id)
    assert (ended.state, ended.problem) == ("failed", "Somebody stopped the test.")
    assert stage.run().state == "done"

    task = RoutingTask(name="Sample: No tests", line_id=None)
    activate(stage.world, policy(rule("All", stage.model), tasks=(task,)))
    (shown,) = stage.shown("Sample: No tests")
    assert shown.problem == "This task has no tests, so nobody knows which answers are right."
    with pytest.raises(RouterError, match="has no tests"):
        stage.checks.start(task.name, stage.model)


def test_the_test_set_is_the_one_that_the_model_has_passed(stage: Stage) -> None:
    stage.cases(20)
    assert stage.run().test_set_id == CLAIMS_TEST_SET_ID


def test_a_line_without_a_test_set(stage: Stage) -> None:
    stage.world.evaluation.test_sets.clear()
    activate(
        stage.world,
        policy(rule("All", stage.model), tasks=(RoutingTask(name=FRAUD, line_id=FRAUD_LINE_ID),)),
    )
    with pytest.raises(RouterError, match="has no test set"):
        stage.checks.start(FRAUD, stage.model)


class _Ended:
    reason = next_step = None

    def __init__(self, payload: dict[str, Any], state: JobState) -> None:
        self.payload, self.state = payload, state


# In the app: a real job in a process of its own


URL = "/api/v1/router"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """The usual ones, but the real cost module needs prices that these tests do not have."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"router"}),
        disable_modules=frozenset(
            {"catalogue", "cost", "datasets", "evaluation", "pricing", "projects", "registry"}
            | {"serving"}
        ),
    )


@pytest.fixture
def told(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Told]:
    told = Told()
    service = cast(RouterService, registry.get(Router))
    monkeypatch.setattr(service.asking, "_ask", told)
    yield told


def test_a_test_from_the_screen_to_its_result(
    client: TestClient, told: Told, monkeypatch: pytest.MonkeyPatch
) -> None:
    egress = registry.get(Security).egress
    monkeypatch.setattr(egress, "_look_up", lambda host, port: ["93.184.215.14"])
    egress.allow("models.example", 443, EgressPurpose.MODEL_CALL)
    body = {"name": "Sample: Small", "kind": "open", "model_id": "sample-open-student"}
    body |= {"base_url": "https://models.example/v1", "upstream_model": "sample", "region": "eu"}
    model = client.post(f"{URL}/targets", json=body).json()["target"]["id"]
    agent = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": model}
    assert client.post(f"{URL}/agents", json=agent).status_code == 201
    evaluation = cast(FakeEvaluation, registry.get(Evaluation))
    evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(OPEN_STUDENT_ID))
    document = policy(rule("Claims", model), hard_cases=(hard(model),)).model_dump(mode="json")
    saved = client.put(f"{URL}/policy/draft", json={"policy": document, "revision": None})
    assert saved.status_code == 200, saved.text
    activated = client.post(
        f"{URL}/policy/draft/activate", json={"revision": 1, "reason": "Sample"}
    )
    assert activated.status_code < 300, activated.text

    task = client.get(f"{URL}/confidence").json()["tasks"][0]
    assert (task["task"], task["least_confidence"]) == (CLAIMS, 0.6)
    assert [m["test"] for m in task["models"]] == [None]
    started = client.post(f"{URL}/confidence/tests", json={"task": CLAIMS, "target_id": model})
    assert started.status_code == 202, started.text
    again = client.post(f"{URL}/confidence/tests", json={"task": CLAIMS, "target_id": model})
    assert again.status_code == 409

    def ended() -> dict[str, Any] | None:
        found = client.get(f"{URL}/confidence").json()["tasks"][0]["models"][0]["test"]
        return cast(dict[str, Any], found) if found["state"] != "running" else None

    found = until(ended)
    assert found is not None
    assert (found["state"], found["questions"]) == ("done", 3), found["problem"]
    # The three made-up answers of the stand-in are not the reference, so all are wrong.
    assert (found["numbers"]["wrong"], found["numbers"]["verdict"]) == (3, "too_few")
    (job,) = jobs.find(PageRequest(limit=5), kind=JOB).items
    until(lambda: jobs.get(job.id).state is JobState.SUCCEEDED)
    assert job.screen_path == "/router/hard-cases"


def test_a_cancelled_job_ends_the_test(client: TestClient, told: Told) -> None:
    del client
    service = cast(RouterService, registry.get(Router))
    go = threading.Event()

    def wait(_: int) -> dict[str, Any]:
        go.wait(20)
        return {}

    told.answer = wait
    with service._parts.session() as session:
        job_id = jobs.submit(JOB, {"check_id": "check"}, CLAIMS_PROJECT_ID)
        session.add(_row("check", job_id))
    until(lambda: jobs.get(job_id).state is JobState.RUNNING)
    time.sleep(0.2)
    jobs.cancel(job_id)
    go.set()
    until(lambda: jobs.get(job_id).state is JobState.CANCELLED)
    ended = service.confidence.get("check")
    assert (ended.state, ended.problem) == ("failed", "Somebody stopped the test.")


def _row(check_id: str, job_id: str) -> ConfidenceCheckRow:
    return ConfidenceCheckRow(
        id=check_id,
        task=CLAIMS,
        line_id=CLAIMS_LINE_ID,
        target_id="gone",
        target_name="Sample: Small",
        test_set_id=CLAIMS_TEST_SET_ID,
        test_set_version=1,
        job_id=job_id,
        state="running",
        started_at=utc_now(),
        questions=0,
        without_answer=0,
    )
