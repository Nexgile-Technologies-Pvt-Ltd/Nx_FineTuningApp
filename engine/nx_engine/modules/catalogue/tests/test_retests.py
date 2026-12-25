"""Tests of a live model line against new base models (E12.6). EVERY MODEL, SCORE AND PRICE HERE IS
MADE UP."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts.catalogue import ModelKind, RunsHere
from nx_engine.contracts.compute import Machine, Workload
from nx_engine.contracts.cost import (
    Activity,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.evaluation import (
    Difference,
    Rule,
    RuleResult,
    RuleStatus,
    SubjectKind,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.pricing import TokenUsage
from nx_engine.contracts.projects import LineAction, LineArchivedError
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.training import RunState
from nx_engine.core.db import Database
from nx_engine.core.types import Money, utc_now
from nx_engine.fakes.compute import workstation
from nx_engine.fakes.datasets import PREFERENCE_VERSION_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, SMALL_TEST_SET_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_SMALL
from nx_engine.fakes.registry import sample_build
from nx_engine.modules.catalogue.records import RuleEffect, RuleField, Scope
from nx_engine.modules.catalogue.retests.plan import RetestNotPossibleError
from nx_engine.modules.catalogue.retests.records import (
    Retest,
    RetestEvery,
    RetestOutcome,
    RetestSchedule,
    RetestState,
    RetestStep,
    RetestTrigger,
)
from nx_engine.modules.catalogue.weights import loads

from .retests_support import (
    LINE,
    LIVE_PASSED,
    NEW,
    OTHER,
    TODAY,
    LineWorld,
    ids,
    in_letters,
    in_words,
)
from .sample_hub import SampleHub

DOLLAR = 1_000_000


@pytest.fixture
def world(
    workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[LineWorld]:
    monkeypatch.setattr(loads, "LOOK_EVERY", 0.01)
    hub = SampleHub()
    made = LineWorld(hub, tmp_path)
    yield made
    hub.gate.set()
    made.close()
    hub.close()


def small_gpu() -> Machine:
    """A small model fits. A large one does not, and neither does a training."""
    computer = workstation()
    [gpu] = computer.gpus
    return replace(computer, gpus=(replace(gpu, memory_free_bytes=8_000_000_000),))


def usd(micros: int) -> Money:
    return Money(amount_micros=micros, currency="USD")


# --- keep, retune or stop tuning --------------------------------------------------------


def test_an_untuned_model_that_is_good_enough_ends_the_tuning(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, LIVE_PASSED)
    test = world.follow(world.start(NEW, tune=True))
    assert (test.state, test.outcome) == (RetestState.SUCCEEDED, RetestOutcome.STOP_TUNING)
    assert test.headline == "Ministral 3 3B is good enough without tuning."
    [found] = test.models
    assert found.untuned
    assert (found.untuned.passed, found.untuned.cases, found.untuned.passes) == (176, 200, True)
    assert found.untuned.difference is Difference.NO_CLEAR_DIFFERENCE
    assert "176 of 200" in test.detail


def test_good_enough_without_tuning_starts_a_new_fit_verdict(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, LIVE_PASSED)
    world.fit.new_answer = verdict = world.fit.latest_verdict(LINE)
    test = world.follow(world.start(NEW))
    assert world.fit.checked_again == [(LINE, "Ministral 3 3B is good enough without tuning.")]
    assert verdict and test.fit_verdict_id == verdict.id


def test_without_a_new_verdict_the_result_still_stands(world: LineWorld) -> None:
    """`fit` gives none when nobody has answered its questions for the line."""
    world.bring_here(NEW)
    world.passes(NEW, LIVE_PASSED)
    test = world.follow(world.start(NEW))
    assert test.outcome is RetestOutcome.STOP_TUNING
    assert test.fit_verdict_id is None
    assert test.next_step.startswith("Look at the fit check.")


def test_nothing_is_trained_when_a_model_is_good_enough_untuned(world: LineWorld) -> None:
    """The dear part comes last, so it is not paid for in vain."""
    world.bring_here(NEW)
    world.bring_here(OTHER)
    world.passes(NEW, 100)
    world.passes(OTHER, 180)
    before = len(world.training.list_runs(LINE))
    test = world.follow(world.start(NEW, OTHER, tune=True))
    assert test.outcome is RetestOutcome.STOP_TUNING
    assert test.best_model_id == OTHER
    assert len(world.training.list_runs(LINE)) == before
    assert test.models[0].not_tuned == (
        "Gemma 4 E2B is good enough without tuning, so nothing was trained."
    )


def test_a_better_candidate_means_retune(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW, tune=True), passes=192)
    assert test.outcome is RetestOutcome.RETUNE
    [found] = test.models
    assert found.tuned and found.tuned.saw_blind
    assert (found.version_name, found.tuned.passed) == ("v2", 192)
    assert test.headline == "v2, tuned on Ministral 3 3B, is better than v1."


def test_an_open_rule_about_something_else_does_not_stop_the_look_at_the_hidden_cases(
    world: LineWorld,
) -> None:
    """A new candidate has no safety test yet. The page of the version asks for it."""
    safety = RuleResult(
        rule=Rule.SAFETY,
        status=RuleStatus.NOT_MEASURED,
        title="As safe as before tuning",
        detail="Sample: this version has no safety test.",
    )
    world.evaluation.open_rules = (safety,)
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW, tune=True), passes=192)
    [found] = test.models
    assert found.tuned and found.tuned.saw_blind
    assert (found.tuned.passes, found.tuned.why) == (None, safety.detail)
    assert test.outcome is RetestOutcome.RETUNE
    assert safety.detail in test.detail
    assert "finish its tests" in test.next_step


def test_an_equal_candidate_is_worth_it_only_when_it_costs_clearly_less(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW, tune=True), passes=LIVE_PASSED)
    assert test.outcome is RetestOutcome.KEEP
    assert test.headline == "Keep v1. No new model is a clear step forward."
    world.evaluation.live_cost = 100_000
    test = world.follow(world.start(NEW, tune=True), passes=LIVE_PASSED)
    assert test.outcome is RetestOutcome.RETUNE
    assert test.headline.endswith("is as good as v1 and costs less.")
    assert test.models[0].live_cost == usd(100_000)


def test_keep_without_a_candidate_says_what_to_do(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW))
    assert test.outcome is RetestOutcome.KEEP
    assert test.models[0].tuned is None and test.models[0].training_run_id is None
    assert test.next_step.startswith("Test again and tune a candidate")


def test_a_test_full_of_errors_says_nothing(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 190)
    finished = world.evaluation._finished

    def with_errors(run):  # type: ignore[no-untyped-def]
        run = finished(run)
        return replace(run, score=replace(run.score, errors=20))

    world.evaluation._finished = with_errors  # type: ignore[method-assign]
    test = world.follow(world.start(NEW))
    assert test.outcome is RetestOutcome.KEEP
    assert test.models[0].untuned and test.models[0].untuned.passes is None
    assert "20 of 200 cases ended in an error" in test.detail


# --- the test set and the policy of the line ----------------------------------------------


def test_it_uses_the_test_set_and_the_policy_of_the_line(world: LineWorld) -> None:
    world.bring_here(NEW)
    test = world.follow(world.start(NEW))
    used = world.evaluation.get_test_set(CLAIMS_TEST_SET_ID)
    assert (test.test_set_id, test.test_set_version) == (used.id, used.version)
    [run] = world.evaluation.runs.values()
    assert (run.test_set_id, run.test_set_version) == (used.id, used.version)
    assert run.subject.kind is SubjectKind.STOCK_MODEL
    assert world.evaluation.assessed == [run.id], "the rules of the line judge, and no others"


def test_the_set_that_decided_about_the_live_version_is_taken(world: LineWorld) -> None:
    gate = world.evaluation.gate(world.live.id)
    world.evaluation.gates[world.live.id] = replace(gate, test_set_id=SMALL_TEST_SET_ID)
    small = world.evaluation.test_sets[SMALL_TEST_SET_ID]
    assert small.line_id == LINE
    assert world.retests.planner.subject(LINE).test_set.id == small.id


def test_a_newer_version_of_the_test_set_does_not_change_a_test(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.bring_here(OTHER)
    world.evaluation.finish_at_once = False
    test = world.start(NEW, OTHER)
    world.retests.tick()
    [first] = world.evaluation.runs.values()
    old = world.evaluation.test_sets[CLAIMS_TEST_SET_ID]
    asked: list[int | None] = []
    get = world.evaluation.get_test_set

    def by_version(test_set_id: str, *, version: int | None = None):  # type: ignore[no-untyped-def]
        asked.append(version)
        return get(test_set_id)

    world.evaluation.get_test_set = by_version  # type: ignore[method-assign]
    world.evaluation.finish(first.id)
    world.retests.tick()
    assert set(asked) == {old.version}
    assert world.retests.get(test.id).test_set_version == old.version


def test_a_line_without_a_live_version_or_a_test_set_cannot_be_tested(world: LineWorld) -> None:
    world.evaluation.test_sets.clear()
    with pytest.raises(RetestNotPossibleError, match="has no test set"):
        world.start(NEW)
    world.registry.versions.clear()
    with pytest.raises(RetestNotPossibleError, match="No version of this model line"):
        world.start(NEW)


# --- nothing goes live from here ------------------------------------------------------------


def test_nothing_goes_live_from_here(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    changes = len(world.registry.changes)
    test = world.follow(world.start(NEW, tune=True), passes=198)
    assert test.outcome is RetestOutcome.RETUNE
    candidate = world.registry.get(test.models[0].version_id or "")
    assert candidate.status is VersionStatus.CANDIDATE
    assert not world.registry.can_serve(candidate.id).allowed
    assert len(world.registry.changes) == changes
    live = world.registry.live(LINE)
    assert live and live.id == world.live.id
    assert world.registry.releases.list_gates().items == ()
    assert "Nothing goes live from here." in test.next_step


# --- the corner cases -------------------------------------------------------------------------


def test_a_model_that_does_not_fit_this_computer_is_listed_as_not_tested(world: LineWorld) -> None:
    world.compute.machine = small_gpu()
    large = "granite-4.2-30b"
    plan = world.retests.plan(LINE, [NEW, large], tune=False)
    by_id = {one.model_id: one for one in plan.models}
    assert by_id[large].step is RetestStep.DONE
    assert by_id[large].not_tested
    world.bring_here(NEW)
    test = world.follow(world.start(NEW, large))
    assert test.state is RetestState.SUCCEEDED
    assert test.models[1].not_tested == by_id[large].not_tested
    assert test.models[1].untuned is None


def test_a_training_that_does_not_fit_is_not_started(world: LineWorld) -> None:
    world.compute.machine = small_gpu()
    plan = world.retests.plan(LINE, [NEW], tune=True)
    assert plan.models[0].not_tuned == (
        "Sample estimate. These numbers are made up. Sample: load the weights in 4 bits."
    )
    world.bring_here(NEW)
    world.passes(NEW, 120)
    before = len(world.training.list_runs(LINE))
    test = world.follow(world.start(NEW, tune=True))
    assert len(world.training.list_runs(LINE)) == before
    assert test.models[0].untuned and test.models[0].tuned is None


def test_a_test_that_can_say_nothing_does_not_start(world: LineWorld) -> None:
    world.compute.machine = small_gpu()
    with pytest.raises(RetestNotPossibleError) as refused:
        world.start("granite-4.2-30b")
    assert refused.value.detail.startswith("None of these models can be tested now. ")
    assert world.retests.of_line(LINE) == []


def test_a_model_that_cannot_be_loaded_says_so_before_the_start(
    world: LineWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as nobody_allowed_it:
        nobody_allowed_it.setattr(world.files.addresses, "is_allowed", lambda _: False)
        [found] = world.retests.plan(LINE, [NEW], tune=True).models
        with pytest.raises(RetestNotPossibleError):
            world.start(NEW)
    assert found.step is RetestStep.DONE
    assert found.not_tested == found.not_tuned
    assert "may not load models from" in (found.not_tested or "")
    assert world.retests.plan(LINE, [NEW], tune=False).models[0].not_tested is None


def test_only_models_that_could_not_be_tested_give_no_answer(
    world: LineWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    test = world.start(NEW)
    monkeypatch.setattr(world.files.addresses, "is_allowed", lambda _: False)
    test = world.follow(test)
    assert (test.state, test.outcome) == (RetestState.FAILED, None)
    assert test.headline == "No new model could be tested."
    assert test.detail


def test_another_tokenizer_changes_the_lengths_and_the_cost(world: LineWorld) -> None:
    """One token for each letter, and not for each word: the rows are longer than the limit."""
    world.go_live(world.trained(world.spec(max_length=64)))
    world.bring_here(TODAY, in_words())
    world.bring_here(NEW, in_letters())
    asked: list[int] = []
    estimate = world.compute.estimate

    def remember(spec, target_id="local"):  # type: ignore[no-untyped-def]
        if isinstance(spec, Workload):  # whether it can answer here
            return estimate(spec, target_id)
        length = spec["stages"][0]["settings"]["max_length"]
        asked.append(length)
        found = estimate(spec, target_id)
        cost = replace(found.cost, low_micros=length * 1_000, high_micros=length * 2_000)
        return replace(found, cost=cost)

    world.compute.estimate = remember  # type: ignore[method-assign]
    plan = world.retests.plan(LINE, [NEW], tune=True)
    tokens = plan.models[0].tokens
    assert tokens and not tokens.same_tokenizer and tokens.before
    assert tokens.after > tokens.before
    assert (tokens.limit_before, tokens.limit) == (64, asked[-1])
    assert tokens.limit >= tokens.longest > 64
    training = plan.models[0].training
    assert training and training.high == usd(tokens.limit * 2_000)
    assert plan.cost.high == usd(tokens.limit * 2_000)


def test_the_same_tokenizer_changes_nothing(world: LineWorld) -> None:
    world.bring_here(TODAY)
    world.bring_here(NEW)
    tokens = world.retests.plan(LINE, [NEW], tune=True).models[0].tokens
    assert tokens and tokens.same_tokenizer
    assert (tokens.before, tokens.limit) == (tokens.after, 512)


def test_lengths_are_counted_as_soon_as_the_files_are_here(world: LineWorld) -> None:
    world.go_live(world.trained(world.spec(max_length=64)))
    world.bring_here(TODAY)
    world.offer(NEW, in_letters())
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    assert test.models[0].tokens is None, "nobody knows its tokenizer before the download"
    test = world.follow(test, passes=192)
    assert test.models[0].tokens and test.models[0].tokens.limit > 64
    trained = world.training.get_run(test.models[0].training_run_id or "")
    assert trained.spec.stages[0].settings.max_length == test.models[0].tokens.limit


def test_a_training_that_became_dearer_than_a_person_saw_is_not_started(world: LineWorld) -> None:
    world.offer(NEW, in_letters())
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    estimate = world.compute.estimate

    def dearer(spec, target_id="local"):  # type: ignore[no-untyped-def]
        found = estimate(spec, target_id)
        return replace(found, cost=replace(found.cost, high_micros=3 * DOLLAR))

    world.compute.estimate = dearer  # type: ignore[method-assign]
    test = world.follow(test)
    assert test.models[0].training_run_id is None
    assert test.models[0].not_tuned == (
        "Its training would cost up to 3.00 USD, and the estimate at the start was 2.00 USD. "
        "Start a new test to say yes to this."
    )


def test_the_limit_on_looks_at_the_blind_part_applies(world: LineWorld) -> None:
    claims = world.evaluation.test_sets[CLAIMS_TEST_SET_ID]
    used_up = replace(claims, blind_runs_used=claims.blind_run_limit)
    world.evaluation.test_sets[claims.id] = used_up
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW, tune=True), passes=192)
    tuned = test.models[0].tuned
    assert tuned and not tuned.saw_blind and tuned.passes is None
    assert "10 are allowed" in tuned.why
    assert test.outcome is RetestOutcome.RETUNE, "the open part says so, and the gate still asks"
    assert "10 are allowed" in test.detail


def test_only_a_promising_candidate_uses_up_a_look(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    used = world.evaluation.test_sets[CLAIMS_TEST_SET_ID].blind_runs_used
    world.follow(world.start(NEW, tune=True), passes=130)
    assert world.evaluation.test_sets[CLAIMS_TEST_SET_ID].blind_runs_used == used
    assert not any(run.included_blind for run in world.evaluation.runs.values())
    world.follow(world.start(NEW, tune=True), passes=192)
    assert world.evaluation.test_sets[CLAIMS_TEST_SET_ID].blind_runs_used == used + 1


def test_a_model_whose_terms_do_not_allow_it_is_not_offered(world: LineWorld) -> None:
    subject = world.retests.planner.subject(LINE)
    before, left_out = world.retests.planner.offered(subject)
    assert NEW in ids(before)
    draft = world.catalogue.draft_rule(
        RuleEffect.BLOCK, RuleField.MODEL, NEW, "Made up.", Scope.workspace()
    )
    world.catalogue.add_rule(draft)
    after, more = world.retests.planner.offered(subject)
    assert NEW not in ids(after)
    assert more == left_out + 1
    with pytest.raises(RetestNotPossibleError, match="not offered"):
        world.retests.plan(LINE, [NEW], tune=False)


def test_only_other_models_with_weights_are_offered(world: LineWorld) -> None:
    offered, _ = world.retests.planner.offered(world.retests.planner.subject(LINE))
    assert TODAY not in ids(offered)
    assert {one.kind for one in offered} == {ModelKind.OPEN_WEIGHTS}
    assert "qwen3-embedding-0.6b" not in ids(offered)


def test_a_rule_that_comes_during_a_test_stops_the_model(world: LineWorld) -> None:
    world.bring_here(NEW)
    test = world.start(NEW, tune=True)
    draft = world.catalogue.draft_rule(
        RuleEffect.BLOCK, RuleField.MODEL, NEW, "Made up.", Scope.workspace()
    )
    world.catalogue.add_rule(draft)
    test = world.follow(test)
    assert "Made up." in (test.models[0].not_tested or "")
    assert not world.evaluation.runs


def test_a_model_that_cannot_chat_is_tested_only_after_tuning(world: LineWorld) -> None:
    pretrained = "gemma-4-12b"
    world.bring_here(pretrained)
    test = world.follow(world.start(pretrained, tune=True), passes=192)
    [found] = test.models
    assert found.untuned is None
    assert found.not_tested and found.not_tested.startswith("It cannot chat")
    assert found.tuned and test.outcome is RetestOutcome.RETUNE


# --- the same training again --------------------------------------------------------------------


def test_the_candidate_learns_from_the_same_data(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.follow(world.start(NEW, tune=True), passes=192)
    spec = world.training.get_run(test.models[0].training_run_id or "").spec
    was = world.training.get_run(world.live.run_id).spec
    assert spec.base_model.id == NEW
    assert spec.stages == was.stages
    assert spec.adapter.target_modules == "all-linear"


def test_a_version_that_went_on_from_another_is_trained_with_all_of_its_rows(
    world: LineWorld,
) -> None:
    more = world.datasets.get_version(PREFERENCE_VERSION_ID)
    stage = world.spec().stages[0]
    second = stage.model_copy(
        update={
            "dataset": stage.dataset.model_copy(update={"version_id": more.id}),
        }
    )
    newer = world.trained(world.went_on_from(world.live, world.spec(stages=(second,))))
    world.go_live(newer)
    _, spec = world.retests.planner.spec(world.retests.planner.subject(LINE), NEW)
    assert spec.start_from is None
    assert [one.dataset.version_id for one in spec.stages] == [stage.dataset.version_id, more.id]


def test_a_build_with_fewer_bits_is_trained_like_its_original(world: LineWorld) -> None:
    """No run of `training` made it, so its original says what it learned."""
    was = world.training.get_run(world.live.run_id).spec
    build = world.registry.register(sample_build(world.live))
    world.go_live(build)
    _, spec = world.retests.planner.spec(world.retests.planner.subject(LINE), NEW)
    assert spec.stages == was.stages


def test_a_version_after_many_steps_needs_a_person(world: LineWorld) -> None:
    for _ in range(4):
        version = world.registry.live(LINE)
        assert version
        world.go_live(world.trained(world.went_on_from(version, world.spec())))
    [found] = world.retests.plan(LINE, [NEW], tune=True).models
    assert found.not_tuned and "more than 4 steps" in found.not_tuned
    assert found.not_tested is None, "it can still be tested without tuning"


def test_a_version_from_elsewhere_cannot_be_trained_again(world: LineWorld) -> None:
    world.training._runs.clear()
    [found] = world.retests.plan(LINE, [NEW], tune=True).models
    assert found.not_tuned and "is not in this workspace" in found.not_tuned


# --- the cost before the start ----------------------------------------------------------------------


def test_the_estimate_comes_before_the_start(world: LineWorld) -> None:
    world.offer(NEW)
    plan = world.retests.plan(LINE, [NEW], tune=True)
    assert plan.cost.is_complete
    assert (plan.cost.low, plan.cost.high) == (usd(1 * DOLLAR), usd(2 * DOLLAR))
    assert plan.cost.download_bytes and plan.cost.download_bytes > 1_000
    assert not world.evaluation.runs, "a plan starts nothing"
    assert world.retests.of_line(LINE) == []


def test_a_test_is_counted_like_the_last_one(world: LineWorld) -> None:
    claims = world.evaluation.test_sets[CLAIMS_TEST_SET_ID]
    from nx_engine.contracts.evaluation import Subject

    run = world.evaluation.run(claims.id, Subject.version(world.live.id))
    world.evaluation.runs[run.id] = replace(run, job_id="job-1", cases_total=200)
    world.cost.record(
        CostEntry(
            key="sample",
            occurred_at=utc_now(),
            scope=CostScope(
                activity=Activity.EVALUATION, project_id=world.live.project_id, job_id="job-1"
            ),
            source=CostSource(SourceKind.JOB, "job-1"),
            item=SAMPLE_SMALL,
            path=SAMPLE_DIRECT,
            usage=TokenUsage(1_000_000, 100_000, requests=200),
        )
    )
    spent = world.cost.entries().items[0].amount
    assert spent and spent.micros > 0
    plan = world.retests.plan(LINE, [NEW], tune=False)
    # The set has 300 cases with the hidden ones, and the last run had 200.
    assert plan.cost.high == usd(spent.micros * 300 // 200)
    assert plan.cost.notes[0].startswith("One test is counted as the test of")


def test_a_cost_that_nobody_knows_is_not_shown_as_zero(world: LineWorld) -> None:
    world.evaluation.judge_models = lambda *_, **__: ["claude-haiku-5-5"]  # type: ignore[method-assign]
    cost = world.retests.plan(LINE, [NEW], tune=False).cost
    assert (cost.low, cost.high, cost.is_complete) == (None, None, False)
    assert "A judge at a provider grades the answers" in cost.notes[0]


def test_a_test_that_became_dearer_does_not_start(world: LineWorld) -> None:
    with pytest.raises(RetestNotPossibleError) as refused:
        world.retests.start(LINE, [NEW], tune=True, seen=usd(1 * DOLLAR))
    assert refused.value.code == "catalogue.retest_cost_changed"
    assert world.retests.of_line(LINE) == []


# --- going on ------------------------------------------------------------------------------------------


def test_a_model_is_loaded_first(world: LineWorld) -> None:
    world.offer(NEW)
    test = world.start(NEW)
    world.hub.gate.clear()
    world.retests.tick()
    now = world.retests.get(test.id)
    assert now.says == "Ministral 3 3B is being loaded."
    load_id = now.models[0].load_id
    world.retests.tick()
    assert world.retests.get(test.id).models[0].load_id == load_id
    world.hub.gate.set()
    assert world.follow(test).state is RetestState.SUCCEEDED


def test_a_paused_part_waits_for_a_person(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    world.retests.tick()
    [run] = [one for one in world.training.list_runs(LINE) if one.state is RunState.RUNNING]
    world.training.pause(run.id)
    world.retests.tick()
    now = world.retests.get(test.id)
    assert (now.state, now.says) == (
        RetestState.WAITING,
        "The training on Ministral 3 3B is paused.",
    )
    world.training.resume(run.id)
    world.retests.tick()
    assert world.retests.get(test.id).state is RetestState.RUNNING


def test_a_restart_goes_on_and_starts_nothing_twice(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    world.retests.tick()
    trainings = len(world.training.list_runs(LINE))
    # The app stopped after the start of the training and before the note about it.
    now = world.retests.get(test.id)
    forgot = now.models[0].model_copy(update={"training_run_id": None})
    with world.retests._session() as session:
        from nx_engine.modules.catalogue.retests import store

        store.save(session, now.model_copy(update={"models": [forgot]}))
    world.restart()
    test = world.follow(test, passes=192)
    assert test.outcome is RetestOutcome.RETUNE
    assert len(world.training.list_runs(LINE)) == trainings
    kinds = [run.subject.kind for run in world.evaluation.runs.values()]
    assert kinds.count(SubjectKind.STOCK_MODEL) == 1


def test_a_failed_training_leaves_the_first_result(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    world.retests.tick()
    [run] = [one for one in world.training.list_runs(LINE) if one.state is RunState.RUNNING]
    world.training._change(run.id, state=RunState.FAILED, reason="Sample: out of memory.")
    test = world.follow(test)
    assert test.outcome is RetestOutcome.KEEP
    assert test.models[0].not_tuned == "Sample: out of memory."
    assert test.models[0].untuned


def test_a_failed_test_run_says_why(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.evaluation.finish_at_once = False
    test = world.start(NEW)
    world.retests.tick()
    [run] = world.evaluation.runs.values()
    world.evaluation.finish(run.id, failure_reason="Sample: the model did not start.")
    test = world.follow(test)
    assert (test.state, test.detail) == (RetestState.FAILED, "Sample: the model did not start.")


def test_a_cancel_stops_everything(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.evaluation.finish_at_once = False
    test = world.start(NEW, tune=True)
    world.retests.tick()
    test = world.retests.cancel(test.id)
    assert test.state is RetestState.CANCELLED
    [run] = world.evaluation.runs.values()
    assert run.state is TestState.CANCELLED
    world.evaluation.finish_at_once = True
    world.passes(NEW, 120)
    test = world.start(NEW, tune=True)
    world.retests.tick()
    world.retests.cancel(test.id)
    assert world.training.list_runs(LINE)[0].state is RunState.CANCELLED
    assert world.retests.open_of(LINE) is None


def test_another_live_version_ends_the_test(world: LineWorld) -> None:
    world.bring_here(NEW)
    world.evaluation.finish_at_once = False
    test = world.start(NEW)
    world.retests.tick()
    world.go_live(world.trained(world.spec()))
    world.retests.tick()
    test = world.retests.get(test.id)
    assert test.state is RetestState.FAILED
    assert test.headline == "v1 is not live any more, so there is nothing to compare."


def test_a_line_has_one_open_test(world: LineWorld) -> None:
    world.start(NEW)
    with pytest.raises(RetestNotPossibleError, match="already open"):
        world.start(OTHER)


def test_a_test_has_at_least_one_and_at_most_five_models(world: LineWorld) -> None:
    with pytest.raises(RetestNotPossibleError, match="No model is chosen"):
        world.retests.plan(LINE, [], tune=False)
    offered, _ = world.retests.planner.offered(world.retests.planner.subject(LINE))
    with pytest.raises(RetestNotPossibleError, match="5 new models at most"):
        world.retests.plan(LINE, ids(offered)[:6], tune=False)


def test_every_change_is_in_the_activity_log_and_the_run_log(world: LineWorld) -> None:
    world.bring_here(NEW)
    test = world.follow(world.start(NEW))
    found = [one for one in world.actions() if one[0].startswith("catalogue.retest")]
    assert found == [
        ("catalogue.retest_started", "started"),
        ("catalogue.retest_ended", "succeeded"),
    ]
    entries = [one.event for one in world.projects.entries if one.event.run_id == test.id]
    assert [one.outcome.value for one in entries] == ["started", "succeeded"]
    assert {one["topic"] for one in world.told} == {"catalogue.retest"}
    assert {one["project_id"] for one in world.told} == {test.project_id}


# --- the schedule ----------------------------------------------------------------------------------------


def _due(world: LineWorld, **values: object) -> list[Retest]:
    world.retests.set_schedule(LINE, RetestSchedule(every=RetestEvery.MONTH, **values))  # type: ignore[arg-type]
    world.later(days=29)
    world.retests.tick()
    assert world.retests.of_line(LINE) == [], "it is not the day yet"
    world.later(days=1)
    world.retests.tick()
    return world.retests.of_line(LINE)


def test_a_schedule_asks_before_it_costs_anything(world: LineWorld) -> None:
    [test] = _due(world)
    assert (test.state, test.trigger) == (RetestState.ASKS, RetestTrigger.SCHEDULE)
    assert len(test.models) == 3
    assert "asks before it tests them" in world.retests.schedule(LINE).note
    world.retests.tick()
    assert not world.evaluation.runs and not world.files.loads.newest()
    for one in test.models:
        world.offer(one.model_id)
    world.retests.say_yes(test.id, seen=test.cost.high)
    assert world.follow(test).state is RetestState.SUCCEEDED


def test_a_schedule_takes_models_close_in_size(world: LineWorld) -> None:
    [test] = _due(world)
    assert ids(test.models)[:2] == [NEW, OTHER]


def test_a_schedule_starts_alone_only_within_the_limit(world: LineWorld) -> None:
    with pytest.raises(RetestNotPossibleError, match="needs a limit"):
        world.retests.set_schedule(LINE, RetestSchedule(starts_alone=True))
    planner = world.retests.planner
    for entry in planner.offered(planner.subject(LINE))[0]:
        world.offer(entry.id)
    values = {"starts_alone": True, "tune": True}
    [test] = _due(world, **values, most_cost=usd(1 * DOLLAR))
    assert test.state is RetestState.ASKS, "three trainings cost up to six"
    world.retests.cancel(test.id)
    world.retests.set_schedule(
        LINE,
        RetestSchedule(
            every=RetestEvery.QUARTER, starts_alone=True, tune=True, most_cost=usd(6 * DOLLAR)
        ),
    )
    world.later(days=91)
    world.retests.tick()
    newest = world.retests.of_line(LINE)[0]
    assert newest.id != test.id
    assert newest.state in (RetestState.RUNNING, RetestState.WAITING)
    assert not set(ids(newest.models)) & set(ids(test.models)), "nobody wanted those"


def test_a_schedule_asks_when_its_models_cannot_be_loaded(
    world: LineWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(world.files.addresses, "is_allowed", lambda _: False)
    [test] = _due(world, starts_alone=True, most_cost=usd(1_000 * DOLLAR))
    assert test.state is RetestState.ASKS
    assert all(one.not_tested for one in test.models)


def test_an_unknown_cost_never_starts_alone(world: LineWorld) -> None:
    world.evaluation.judge_models = lambda *_, **__: ["claude-haiku-5-5"]  # type: ignore[method-assign]
    [test] = _due(world, starts_alone=True, most_cost=usd(1_000 * DOLLAR))
    assert test.state is RetestState.ASKS


def test_a_schedule_without_a_new_model_says_so(world: LineWorld) -> None:
    world.catalogue.runs_here = lambda model_id: replace(  # type: ignore[method-assign]
        type(world.catalogue).runs_here(world.catalogue, model_id), result=RunsHere.NO
    )
    assert _due(world) == []
    kept = world.retests.schedule(LINE)
    assert kept.note == "There was no new model that runs on this computer."
    assert kept.next_at and (kept.next_at - world.now).days == 30


def test_a_schedule_waits_while_a_test_is_open(world: LineWorld) -> None:
    world.retests.set_schedule(LINE, RetestSchedule(every=RetestEvery.MONTH))
    world.evaluation.finish_at_once = False
    world.bring_here(NEW)
    test = world.start(NEW)
    world.later(days=30)
    world.retests.tick()
    assert [one.id for one in world.retests.of_line(LINE)] == [test.id]
    kept = world.retests.schedule(LINE)
    assert kept.next_at and (kept.next_at - world.now).days == 1


def test_a_person_can_say_no(world: LineWorld) -> None:
    [test] = _due(world)
    ended = world.retests.cancel(test.id)
    assert (ended.state, ended.headline) == (
        RetestState.CANCELLED,
        "Somebody decided not to start this test.",
    )
    with pytest.raises(RetestNotPossibleError, match="does not wait"):
        world.retests.say_yes(test.id, seen=None)


# --- when a line goes ----------------------------------------------------------------------------------------


def test_an_open_test_stops_an_archive_and_a_delete(world: LineWorld) -> None:
    world.bring_here(NEW)
    test = world.start(NEW)
    [blocker] = world.retests.blockers(LINE, LineAction.DELETE)
    assert "is running" in blocker.reason
    world.follow(test)
    assert world.retests.blockers(LINE, LineAction.DELETE) == ()
    [held] = world.retests.holdings(LINE)
    assert (held.kind, held.count) == ("tests of new base models", 1)
    world.retests.set_schedule(LINE, RetestSchedule(every=RetestEvery.MONTH))
    world.retests.delete_line(LINE)
    world.retests.delete_line(LINE)
    assert world.retests.holdings(LINE) == ()
    assert world.retests.schedule(LINE).every is None


def test_an_archived_line_is_not_tested(world: LineWorld) -> None:
    world.retests.set_schedule(LINE, RetestSchedule(every=RetestEvery.MONTH))
    world.projects.lines[LINE] = replace(world.projects.lines[LINE], archived_at=world.now)
    with pytest.raises(LineArchivedError):
        world.start(NEW)
    world.later(days=31)
    world.retests.tick()
    assert world.retests.of_line(LINE) == []
