"""A model in shadow: what a person decides, what it costs, and when it ends. Every request,
price and score is made up."""

from __future__ import annotations

import random
import threading
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.cost import THIS_COMPUTER, Activity, BudgetScope, CostFilter, GroupBy
from nx_engine.contracts.evaluation import EvaluationError, GateStatus, LiveScore
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import RouterNotFoundError, TargetInUseError, TargetNotAllowedError
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.serving import ModelRef, Purpose
from nx_engine.core.ids import new_id
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.pricing import SAMPLE_EURO, SAMPLE_UNPRICED
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import FAILED_GATE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router import shadows as shadows_module
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.models import ShadowAnswerRow
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.rollout_watch import RolloutWatch
from nx_engine.modules.router.scoring import Scoring
from nx_engine.modules.router.shadow_math import PairedScores, ShadowVerdict
from nx_engine.modules.router.shadow_store import SCORED_WITHIN, Shadow, job_of
from nx_engine.modules.router.shadows import ShadowNotPossibleError

from .support import World
from .test_ledger import dollars
from .test_log import NOW
from .test_policy import CLAIMS, FRAUD, activate, policy, rule
from .test_replay import DAY, Past

LIMIT = dollars("5")


class Trial(Past):
    """All claims go to the strong model, and the small one passed the tests, too."""

    def __init__(self, world: World) -> None:
        super().__init__(world)
        self.kept: list[dict[str, Any]] = []

    def start(self, target_id: str = "", **values: Any) -> Shadow:
        fields: dict[str, Any] = {
            "percent": 20,
            "days": 7,
            "limit": LIMIT,
            "is_scored": False,
            "reason": "Is the small one good enough?",
        }
        return self.world.router.shadows.start(
            values.pop("task", CLAIMS), target_id or self.small, **(fields | values)
        )

    def answered(self, shadow: Shadow, count: int = 1, **values: Any) -> list[str]:
        """The gateway reports real requests, and right after each one its shadow."""
        found = []
        for _ in range(count):
            real = self.one(self.strong)
            found.append(new_id())
            answer = {
                "shadow_id": shadow.id,
                "request_id": real["id"],
                "task": CLAIMS,
                "project_id": real["project_id"],
                "agent_id": self.agent,
                "target_id": shadow.target_id,
                "line_id": None,
                "version_id": None,
                "endpoint_id": None,
                "kind": "open",
                "input_tokens": 1_000,
                "cached_input_tokens": None,
                "output_tokens": 200,
                "total_ms": 300.0,
                "usage_estimated": False,
                "result": "answered",
                "error_code": None,
                "calls_tools": False,
                "waits_for_score": shadow.is_scored,
                "real": {"target_id": self.strong, "version_id": None, "kind": "frontier"}
                | {"input_tokens": 1_000, "cached_input_tokens": None}
                | {"output_tokens": 100, "total_ms": 900.0},
            }
            at = self.world.router.now().isoformat()
            entry = {"number": next(self._numbers), "id": found[-1], "at": at}
            self.kept += [real, entry | {"shadow": answer | values}]
            self.keep(*self.kept[-2:])
        return found

    def skipped(self, shadow: Shadow, code: str, count: int = 1) -> None:
        self.answered(shadow, count, result="skipped", error_code=code, input_tokens=None)

    def results(self, shadow: Shadow) -> Any:
        return self.world.router.shadow_store.results(shadow.id)

    def now(self, shadow: Shadow) -> Shadow:
        return self.world.router.shadow_store.get(shadow.id)

    def end_reason(self, shadow: Shadow) -> str | None:
        """After the app has looked at it."""
        self.world.router.shadows.look_after()
        return self.now(shadow).end_reason

    def settings(self) -> Any:
        return self.world.router.snapshot().bundle.settings


@pytest.fixture
def trial(world: World) -> Trial:
    return Trial(world)


# The start


def test_a_shadow_starts_with_its_share_and_a_budget_of_its_own(trial: Trial) -> None:
    shadow = trial.start()
    settings = trial.settings()
    (sent,) = settings.shadows
    assert (sent.id, sent.task, sent.target_id) == (shadow.id, CLAIMS, trial.small)
    assert (sent.percent, sent.keeps_texts) == (20, False)
    (budget,) = settings.budgets.each
    assert (budget.shadow_id, budget.limit_picos, budget.used_picos) == (
        shadow.id,
        LIMIT.total_picos,
        0,
    )
    # The policy itself does not change, and the model is there for the shadow only.
    assert settings.moves == ()
    assert trial.small not in trial.world.router.routing.without_moves().book.targets
    assert shadow.ends_at - shadow.started_at == timedelta(days=7)
    entry = trial.world.security.audit.entries[-1]
    assert (entry.action, entry.details["limit"]) == ("router.shadow_started", "5.00 USD")
    assert (entry.details["task"], entry.details["percent"]) == (CLAIMS, 20)


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({"task": "unknown"}, "has no task"),
        ({"percent": 0}, "1% to 100%"),
        ({"days": 31}, "1 to 30 days"),
        ({"limit": None}, "needs a limit"),
        ({"limit": Money.zero("USD")}, "above zero"),
        ({"limit": Money(1_000_000, "EUR")}, "costs USD"),
    ],
)
def test_what_a_shadow_needs(trial: Trial, values: dict[str, Any], words: str) -> None:
    with pytest.raises(ShadowNotPossibleError, match=words):
        trial.start(**values)
    assert trial.settings().shadows == () and trial.world.router.shadow_store.every() == []


def test_which_models_can_work_in_shadow(trial: Trial) -> None:
    world = trial.world
    with pytest.raises(ShadowNotPossibleError, match="already gets the task"):
        trial.start(trial.strong)
    with pytest.raises(RouterNotFoundError):
        trial.start("nobody")
    untested = trial.add_small(name="Sample: Untested", model_id="sample-small")
    with pytest.raises(TargetNotAllowedError, match="has not passed the tests"):
        trial.start(untested)
    with pytest.raises(TargetNotAllowedError):
        trial.start(FAILED_GATE_VERSION_ID)
    trial.passes(SAMPLE_UNPRICED, 190)
    unpriced = trial.add_small(name="Sample: Unpriced", model_id=SAMPLE_UNPRICED)
    with pytest.raises(ShadowNotPossibleError, match="Nobody knows what"):
        trial.start(unpriced)
    trial.start()
    with pytest.raises(ShadowNotPossibleError, match="already has a shadow"):
        trial.start()
    (claims, fraud) = world.router.shadows.choices()
    assert (claims.task, claims.has_shadow, fraud.has_shadow) == (CLAIMS, True, False)
    assert [model.target_id for model in claims.now] == [trial.strong]


# What it adds to the costs, before the start


def test_the_cost_is_shown_before_the_start(trial: Trial) -> None:
    for day in range(7):
        trial.had(trial.strong, 10, at=NOW - day * DAY)
    trial.had(trial.strong, 5, at=NOW - 8 * DAY)
    trial.had(trial.strong, 5, task=FRAUD)
    found = trial.world.router.shadows.estimate(CLAIMS, trial.small, 50)
    assert found.requests == 70 and found.days == pytest.approx(6, abs=0.01)
    assert found.shadows_per_day == pytest.approx(70 / found.days / 2)
    # 1,000 × 4 + 100 × 20, and 1,000 × 0.15 + 100 × 0.60 dollars for 1M.
    (now,) = found.cost_now_per_day
    assert now.total_picos == pytest.approx(70 / found.days * 0.006 * 10**12)
    assert found.cost_per_day is not None
    assert found.cost_per_day.total_picos == pytest.approx(35 / found.days * 0.00021 * 10**12)
    assert found.adds_percent == pytest.approx(100 * 0.00021 / 0.006 / 2)
    assert (found.is_free, found.currency, found.without_cost) == (False, "USD", 0)


def test_a_shadow_of_all_requests_with_the_same_price_doubles_the_cost(trial: Trial) -> None:
    trial.had(trial.strong, 40)
    twin = trial.add_small(name="Sample: Twin", model_id="sample-large")
    assert trial.world.router.shadows.estimate(CLAIMS, twin, 100).adds_percent == pytest.approx(100)


def test_requests_without_a_known_cost_are_no_reason_to_look_cheap_or_expensive(
    trial: Trial,
) -> None:
    trial.had(trial.strong, 2)
    unpriced = trial.add_small(name="Sample: Unpriced", model_id=SAMPLE_UNPRICED)
    trial.had(unpriced, 38)
    twin = trial.add_small(name="Sample: Twin", model_id="sample-large")
    found = trial.world.router.shadows.estimate(CLAIMS, twin, 100)
    assert (found.requests, found.without_cost) == (40, 38)
    # Compared with the two known costs alone, 40 requests would look like twenty times as much.
    assert found.adds_percent == pytest.approx(100)


def test_when_nobody_can_say_what_it_costs(trial: Trial) -> None:
    estimate = trial.world.router.shadows.estimate
    before = estimate(CLAIMS, trial.small, 100)
    assert (before.requests, before.cost_per_day, before.adds_percent) == (0, None, None)
    trial.had(trial.strong, 3)
    unpriced = trial.add_small(name="Sample: Unpriced", model_id=SAMPLE_UNPRICED)
    assert estimate(CLAIMS, unpriced, 100).cost_per_day is None
    # What another currency costs is no share of the dollars.
    trial.world.catalogue.models[SAMPLE_EURO] = make_model(SAMPLE_EURO, context_length=400_000)
    euro = trial.add_small(name="Sample: Euro", model_id=SAMPLE_EURO)
    found = estimate(CLAIMS, euro, 100)
    assert found.currency == "EUR" and found.cost_per_day is not None
    assert found.adds_percent is None


def test_a_model_that_costs_nothing_needs_no_limit(trial: Trial) -> None:
    free = trial.add_small(
        name="Sample: Here", base_url="http://127.0.0.1:9/v1", price_path=THIS_COMPUTER
    )
    trial.had(trial.strong, 3)
    found = trial.world.router.shadows.estimate(CLAIMS, free, 100)
    assert (found.is_free, found.cost_per_day, found.adds_percent) == (True, dollars("0"), 0)
    shadow = trial.start(free)
    assert shadow.limit is None and trial.settings().budgets.each == ()
    trial.answered(shadow)
    (costs,) = trial.results(shadow).costs
    assert (costs.real, costs.shadow) == (dollars("0.006"), dollars("0"))


# The answers


def test_answers_in_shadow_are_no_requests_and_no_cost_of_the_agent(trial: Trial) -> None:
    shadow = trial.start()
    trial.answered(shadow, 3)
    router, cost = trial.world.router, trial.world.cost
    (usage,) = router.usage()
    assert usage.requests == 3 and usage.cost == dollars("0.018")
    assert len(router.list_decisions().items) == 3

    serving = cost.totals(GroupBy.AGENT, CostFilter(activity=Activity.SERVING)).total
    assert serving.amounts == (dollars("0.018"),)
    # 1,000 × 0.15 + 200 × 0.60 dollars for 1M, three times.
    its = cost.totals(GroupBy.JOB, CostFilter(job_id=job_of(shadow.id))).total
    assert (its.entries, its.amounts) == (3, (dollars("0.00081"),))
    state = router.shadows.spent(shadow)
    assert state is not None and state.spent == dollars("0.00081")

    results = trial.results(shadow)
    assert (results.answers, results.failed, results.without_cost) == (3, {}, 0)
    (costs,) = results.costs
    assert (costs.requests, costs.real, costs.shadow) == (
        3,
        dollars("0.018"),
        dollars("0.00081"),
    )
    times = results.times
    assert (times.real_p50_ms, times.p50_ms, times.p95_ms) == (900.0, 300.0, 300.0)


def test_failed_and_skipped_answers_are_counted_with_their_reason(trial: Trial) -> None:
    shadow = trial.start()
    trial.answered(shadow, 2)
    nothing = {"input_tokens": None, "output_tokens": None}
    trial.answered(shadow, 2, result="failed", error_code="router.model_error", **nothing)
    trial.skipped(shadow, "router.shadow_runs_a_tool", 3)
    results = trial.results(shadow)
    assert (results.answers, results.failed) == (2, {"router.model_error": 2})
    assert trial.now(shadow).skipped == {"router.shadow_runs_a_tool": 3}
    assert trial.world.router.usage()[0].requests == 7


def test_an_answer_that_comes_twice_counts_once(trial: Trial) -> None:
    shadow = trial.start()
    trial.answered(shadow)
    trial.skipped(shadow, "router.shadow_too_busy")
    trial.keep(*trial.kept)
    assert trial.results(shadow).answers == 1
    assert trial.now(shadow).skipped == {"router.shadow_too_busy": 1}


def test_the_gateway_learns_what_the_ledger_knows(trial: Trial) -> None:
    """Otherwise it would count an answer twice, or never."""
    router = trial.world.router
    shadow = trial.start()
    trial.answered(shadow)
    assert router.ledger.counted() == router.position()
    (budget,) = trial.settings().budgets.each
    assert budget.used_picos == dollars("0.00027").total_picos
    with trial.world.database.session() as session:
        for row in session.query(ShadowAnswerRow):
            row.is_booked = False
    after_a_restart = trial.world.service()
    assert after_a_restart.ledger.counted() == (None, 0)
    after_a_restart.ledger.catch_up()
    assert after_a_restart.ledger.counted() == router.position()
    # The ledger counts the same answer once.
    assert trial.world.cost.budgets(BudgetScope.JOB, job_of(shadow.id))[0][1].spent == dollars(
        "0.00027"
    )


# The end


def test_a_person_ends_it(trial: Trial) -> None:
    shadow = trial.start()
    ended = trial.world.router.shadows.stop(shadow.id, reason="I have seen enough.")
    assert (ended.is_active, ended.end_reason) == (False, "I have seen enough.")
    assert trial.settings().shadows == () and trial.settings().budgets.each == ()
    assert trial.world.security.audit.entries[-1].action == "router.shadow_ended"
    with pytest.raises(ShadowNotPossibleError, match="already ended"):
        trial.world.router.shadows.stop(shadow.id, reason="Again.")
    # What was on its way still counts, because it was paid.
    trial.answered(shadow)
    assert trial.results(shadow).answers == 1
    assert trial.start().is_active


def test_it_ends_when_its_time_is_over(trial: Trial) -> None:
    shadow = trial.start(days=1)
    assert trial.end_reason(shadow) is None
    assert trial.world.now is not None
    trial.world.now += DAY
    assert trial.end_reason(shadow) == "The planned time is over."
    entry = trial.world.security.audit.entries[-1]
    assert (entry.action, entry.actor) == ("router.shadow_ended", THE_APP)


def test_it_ends_when_its_money_is_used_up(trial: Trial) -> None:
    shadow = trial.start(limit=dollars("0.00027"))
    trial.answered(shadow)
    assert trial.end_reason(shadow) == "It has used up its limit of 0.000270 USD."
    another = trial.start()
    trial.skipped(another, "router.budget_reached")
    assert trial.end_reason(another) == "A budget does not allow another answer."


def test_it_ends_when_it_has_enough_answers(trial: Trial, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shadows_module, "MOST_ANSWERS", 3)
    shadow = trial.start()
    trial.answered(shadow, 2)
    assert trial.end_reason(shadow) is None
    trial.answered(shadow)
    assert "3 answers" in str(trial.end_reason(shadow))


def test_it_ends_with_its_task_and_with_its_model(trial: Trial) -> None:
    world = trial.world
    shadow = trial.start()
    activate(world, policy(tasks=(RoutingTask(name=FRAUD),)))
    assert "does not know the task" in str(trial.end_reason(shadow))
    activate(world, policy())
    shadow = trial.start()
    with pytest.raises(TargetInUseError):
        world.router.remove_target(trial.small)
    world.router.targets.remove(trial.small)
    assert trial.end_reason(shadow) == "“Sample: Small” was removed."


def test_it_ends_when_its_model_gives_the_real_answers(trial: Trial) -> None:
    shadow = trial.start()
    activate(trial.world, policy(rule("Claims", trial.small, tasks=(CLAIMS,))))
    now = AgentValues(name="Sample: Claims agent", model=trial.small)
    trial.world.router.change_agent(trial.agent, now)
    assert "gives the real answers now" in str(trial.end_reason(shadow))


def test_a_model_that_cannot_answer_now_does_not_end_it(trial: Trial) -> None:
    shadow = trial.start()
    assert trial.world.router.shadows.problem_of(shadow) is None
    trial.world.catalogue.models["sample-open"] = make_model(
        "sample-open", context_length=400_000, known_terms=False
    )
    trial.world.router.targets.forget_checks()
    problem = trial.world.router.shadows.problem_of(shadow)
    assert problem is not None and trial.end_reason(shadow) is None


# A version of a model line


def test_a_version_gets_a_model_server_only_for_the_time_of_the_shadow(trial: Trial) -> None:
    world = trial.world
    world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    shadow = trial.start(PASSED_VERSION_ID, limit=None)
    assert shadow.limit is None  # This computer costs nothing for each request.
    assert world.registry.get(PASSED_VERSION_ID).status is VersionStatus.SHADOW
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is not None
    world.router.shadows.stop(shadow.id, reason="Enough.")
    assert world.registry.get(PASSED_VERSION_ID).status is VersionStatus.CANDIDATE
    world.router.shadows.look_after()
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is None


def test_a_server_that_a_move_needs_goes_on(trial: Trial) -> None:
    world = trial.world
    world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    shadow = trial.start(PASSED_VERSION_ID, limit=None)
    world.router.start_rollout(CLAIMS, PASSED_VERSION_ID, reason="It is good.")
    world.router.shadows.stop(shadow.id, reason="Enough.")
    assert world.registry.get(PASSED_VERSION_ID).status is VersionStatus.CANARY
    world.router.shadows.look_after()
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is not None


def test_a_server_that_was_there_before_stays(trial: Trial) -> None:
    world = trial.world
    world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    world.serving.start(ModelRef.version(PASSED_VERSION_ID), Purpose.PRODUCTION)
    shadow = trial.start(PASSED_VERSION_ID, limit=None)
    world.router.shadows.stop(shadow.id, reason="Enough.")
    world.router.shadows.look_after()
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is not None


# Scores


class Scorer:
    """Plays the texts at the gateway, and a judge."""

    def __init__(self, trial: Trial, monkeypatch: pytest.MonkeyPatch) -> None:
        self.trial, self.waiting = trial, list[dict[str, Any]]()
        self.asked: list[dict[str, Any]] = []
        self.good: tuple[bool | None, ...] = (True, False)
        self.error: Exception | None = None
        monkeypatch.setattr(trial.world.evaluation, "score_live_answers", self._judge)
        monkeypatch.setattr("nx_engine.modules.router.scoring._WAIT_FOR_THE_LOG", 0.0)

    def _judge(
        self, line_id: str, messages: Sequence[Any], answers: Sequence[str], **values: Any
    ) -> tuple[LiveScore, ...]:
        self.asked.append({"line_id": line_id, "answers": answers} | values)
        if self.error is not None:
            raise self.error
        return tuple(LiveScore(is_good=good, reason="MARKER9J") for good in self.good)

    def texts(self, shadow: Shadow, answer_ids: Sequence[str], local_only: bool = False) -> None:
        for answer_id in answer_ids:
            self.waiting.append(
                {
                    "id": answer_id,
                    "shadow_id": shadow.id,
                    "rollout_id": None,
                    "messages": [{"role": "user", "content": "MARKER9Q"}],
                    "real": "MARKER9R",
                    "shadow": "MARKER9S",
                    "local_only": local_only,
                }
            )

    def _take(self, most: int) -> list[dict[str, Any]]:
        taken, self.waiting = self.waiting[:most], self.waiting[most:]
        return taken

    def work(self) -> None:
        router = self.trial.world.router
        moves = RolloutWatch(router._parts)
        scoring = Scoring(
            router._parts, router.shadow_store, moves, router.rollouts.line_of, self._take
        )
        scoring.work(threading.Event(), CancelToken())


@pytest.fixture
def scorer(trial: Trial, monkeypatch: pytest.MonkeyPatch) -> Scorer:
    return Scorer(trial, monkeypatch)


def test_both_answers_are_scored_and_no_text_is_kept(trial: Trial, scorer: Scorer) -> None:
    shadow = trial.start(is_scored=True)
    assert trial.settings().shadows[0].keeps_texts is True
    answers = trial.answered(shadow, 6)
    assert trial.results(shadow).waiting == 6
    scorer.texts(shadow, answers[:5])
    scorer.texts(shadow, answers[5:], local_only=True)
    scorer.work()
    results = trial.results(shadow)
    assert (results.scores.only_real, results.scores.pairs, results.waiting) == (6, 6, 0)
    first = scorer.asked[0]
    assert (first["line_id"], first["answers"]) == (CLAIMS_LINE_ID, ("MARKER9R", "MARKER9S"))
    # The same budget limits the scoring, too.
    assert first["job_id"] == job_of(shadow.id)
    assert sorted(asked["local_only"] for asked in scorer.asked) == [False] * 5 + [True]
    trial.world.database.close()
    for file in trial.world.folder.rglob("*"):
        assert not file.is_file() or b"MARKER9" not in file.read_bytes()


def test_a_judge_that_cannot_say_it_leaves_the_pair_out(trial: Trial, scorer: Scorer) -> None:
    shadow = trial.start(is_scored=True)
    first, second, third = trial.answered(shadow, 3)
    scorer.good = (True, None)
    scorer.texts(shadow, [first])
    scorer.work()
    assert (
        trial.now(shadow).scoring_problem == "The judge could not say for one of the two answers."
    )
    scorer.error = EvaluationError("Sample: the judge is away.")
    scorer.texts(shadow, [second])
    scorer.work()
    results = trial.results(shadow)
    assert (results.not_scored, results.waiting, results.scores.pairs) == (2, 1, 0)
    assert trial.now(shadow).scoring_problem == "Sample: the judge is away."
    scorer.error, scorer.good = None, (True, True)
    scorer.texts(shadow, [third])
    scorer.work()
    assert trial.now(shadow).scoring_problem is None
    assert trial.results(shadow).scores.both == 1


def test_scores_that_never_come_are_given_up(trial: Trial) -> None:
    shadow = trial.start(is_scored=True)
    trial.answered(shadow, 2)
    trial.world.router.shadows.look_after()
    assert trial.results(shadow).waiting == 2
    assert trial.world.now is not None
    trial.world.now += SCORED_WITHIN + timedelta(minutes=1)
    trial.world.router.shadows.look_after()
    results = trial.results(shadow)
    assert (results.waiting, results.not_scored) == (0, 2)


def test_without_a_judge_nothing_can_be_scored(trial: Trial) -> None:
    trial.world.evaluation.live_problem = "Sample: nobody compared the judge with people."
    with pytest.raises(ShadowNotPossibleError, match="nobody compared the judge"):
        trial.start(is_scored=True)
    (claims, _) = trial.world.router.shadows.choices()
    assert claims.scoring_problem == "Sample: nobody compared the judge with people."
    assert trial.start().is_active


def test_a_free_model_needs_a_limit_for_its_scores(trial: Trial) -> None:
    trial.world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    with pytest.raises(ShadowNotPossibleError, match="needs a limit"):
        trial.start(PASSED_VERSION_ID, limit=None, is_scored=True)
    assert trial.start(PASSED_VERSION_ID, is_scored=True).limit == LIMIT


# The numbers


def test_the_verdict_needs_enough_pairs_that_differ() -> None:
    def verdict(both: int, only_real: int, only_shadow: int, neither: int = 0) -> ShadowVerdict:
        scores = PairedScores(
            both=both, only_real=only_real, only_shadow=only_shadow, neither=neither
        )
        return scores.verdict

    assert verdict(0, 29, 0) is ShadowVerdict.TOO_FEW
    assert verdict(80, 15, 5) is ShadowVerdict.WORSE
    assert verdict(80, 5, 15) is ShadowVerdict.BETTER
    assert verdict(90, 6, 4) is ShadowVerdict.NOT_SURE
    assert verdict(100, 0, 0) is ShadowVerdict.NOT_SURE


def test_the_difference_by_hand() -> None:
    scores = PairedScores(both=80, only_real=15, only_shadow=5, neither=0)
    assert (scores.real_rate, scores.shadow_rate) == (0.95, 0.85)
    # (5.5 - 15.5) / 102 ± 1.96 × √(21 - 100 / 102) / 102
    assert scores.difference == pytest.approx((-0.18402, -0.01206), abs=1e-4)


@pytest.mark.parametrize(("worse", "better"), [(0.05, 0.05), (0.10, 0.04), (0.02, 0.02)])
def test_the_true_difference_is_inside_in_about_95_of_100(worse: float, better: float) -> None:
    """With made-up scores and a fixed seed."""
    chance, inside, rounds = random.Random(179), 0, 2_000
    for _ in range(rounds):
        drawn = [chance.random() for _ in range(60)]
        only_real = sum(one < worse for one in drawn)
        only_shadow = sum(worse <= one < worse + better for one in drawn)
        found = PairedScores(
            both=60 - only_real - only_shadow,
            only_real=only_real,
            only_shadow=only_shadow,
            neither=0,
        ).difference
        assert found is not None
        inside += found[0] <= better - worse <= found[1]
    assert inside / rounds > 0.93
