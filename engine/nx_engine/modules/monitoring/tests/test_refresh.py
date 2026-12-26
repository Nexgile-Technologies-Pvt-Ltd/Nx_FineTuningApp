"""A refresh from a changed document to the question for the release (MON-4, MON-5, MON-8)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts.cost import (
    Budget,
    BudgetAction,
    BudgetDecision,
    BudgetRefusedError,
    BudgetScope,
)
from nx_engine.contracts.curation import CurationWork, WorkNotFoundError
from nx_engine.contracts.datasets import DatasetVersion, RowKind, Split
from nx_engine.contracts.evaluation import (
    CasePassage,
    Difference,
    GateStatus,
    PairedComparison,
    ReferenceKind,
    ReferenceResult,
    Rule,
    RuleResult,
    RuleStatus,
    SourcedCase,
)
from nx_engine.contracts.monitoring import (
    AlertKind,
    CaseDecision,
    LineNotWatchedError,
    Refresh,
    RefreshNotPossibleError,
    RefreshRules,
    RefreshRulesNotValidError,
    RefreshState,
    RefreshStep,
    RefreshTrigger,
    SuggestionKind,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import (
    GateKind,
    GateRequest,
    GateState,
    GateSubject,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import LOCAL_USER, THE_APP
from nx_engine.contracts.sources import DocumentState
from nx_engine.contracts.training import Method, RunState, Settings, Stage, TrainingError
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import JobState
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID, SAMPLE_PROJECT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, sample_new_version

from .road import Road
from .support import Part, World, lose_first_alert

S = RefreshState
NEW_TEXT = "The limit is 40 days now."


class Bench:
    """One model line whose documents a test changes."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.library = world.library
        self.school = world.school
        self.service = world.service.refreshes

    def tick(self) -> None:
        self.world.service.refreshes.tick()

    def wait(self, **time: float) -> None:
        self.world.clock.go(**time)
        self.tick()

    def now(self) -> Refresh:
        """The one that runs, or the last one."""
        watch = self.world.service.refresh(CLAIMS_LINE_ID)
        found = watch.current or watch.last
        assert found is not None
        return found

    def start(self, **choices: object) -> Refresh:
        self.world.service.start_refresh(CLAIMS_LINE_ID, **choices)  # type: ignore[arg-type]
        self.tick()
        return self.now()

    def change(self, number: int = 3, text: str = NEW_TEXT) -> None:
        """One passage of a guide changes, and the guide is cut again."""
        self.library.change(number, p4=text)
        self.library.cut()

    def change_and_write(self) -> None:
        self.change()
        self.library.add_rows(3, 4)

    def ask(
        self, passage: str, *, number: int = 3, version: str = "1", is_blind: bool = False
    ) -> None:
        """A test case that rests on this passage of a guide."""
        case = SourcedCase(
            id=new_id(),
            key=new_id(),
            test_set_id=CLAIMS_TEST_SET_ID,
            test_set_version=1,
            is_blind=is_blind,
            question=f"Sample question: {passage}",
            reference=passage,
            slice="Sample",
            critical=False,
            passages=(
                CasePassage(
                    document_id=self.library.id_of(number), document_version=version, text=passage
                ),
            ),
        )
        self.world.evaluation.sourced[case.key] = case

    def rows(self) -> Counter[str]:
        """The rows of the new dataset, by the document they cite."""
        id = self.now().dataset_version_id
        assert id is not None
        rows = self.library.datasets.rows[id]
        return Counter(it.document_name for row in rows for it in row.citations)

    def train(self) -> None:
        """The training that runs ends well."""
        assert self.now().step is RefreshStep.TRAINING, self.now()
        version = self.school.finish()
        self.world.evaluation.gates[version.id] = replace(
            self.world.evaluation.set_gate(version.id, GateStatus.PASSED),
            test_set_id=CLAIMS_TEST_SET_ID,
        )
        self.tick()

    def test(self) -> None:
        self.world.evaluation.finish_all()
        self.tick()

    def notes(self) -> str:
        return "\n".join(f"{it.step}: {it.text}" for it in self.now().notes)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "nx.db")
    yield world
    world.database.engine.dispose()


@pytest.fixture
def bench(world: World) -> Bench:
    return Bench(world)


# From a changed document to the question


def test_one_changed_document_from_end_to_end(bench: Bench) -> None:
    """The check of the issue: a changed fixture document, and no full rebuild."""
    bench.change_and_write()
    assert bench.start().step is RefreshStep.TRAINING
    run = bench.school.started[-1]
    assert run.spec.start_from is not None
    assert run.spec.start_from.run_id == bench.world.registry.get(LIVE_VERSION_ID).run_id
    bench.train()
    assert bench.now().step is RefreshStep.TEST
    bench.test()
    done = bench.now()
    assert done.state is S.CANDIDATE
    assert done.reason == "v8 is ready, and waits for a decision about its release."
    (gate,) = bench.world.registry.releases.list_gates().items
    assert done.screen_path == f"/registry/gates/{gate.id}"
    live = bench.world.registry.live(CLAIMS_LINE_ID)
    assert live is not None
    assert live.id == LIVE_VERSION_ID, "nothing goes live without a decision"


def test_the_log_proves_that_it_was_no_full_rebuild(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    assert "1 of 11 documents behind v3 changed. 1 of 110 rows does not hold any more." in (
        bench.notes()
    )
    assert "The dataset has 23 rows. 22 of the 110 earlier ones are in it" in bench.notes()
    assert "The training goes on from v3." in bench.notes()
    assert sum(bench.rows().values()) == 23
    assert len(bench.library.datasets.rows[CHAT_VERSION_ID]) == 120, "the first one stays"


def test_a_live_build_is_refreshed_from_the_training_of_its_original(bench: Bench) -> None:
    """No run made a version with fewer bits, so the app has to look at its original (SRV-8)."""
    versions = bench.world.registry.versions
    live = versions[LIVE_VERSION_ID]
    versions["original"] = replace(live, id="original", status=VersionStatus.ROLLBACK_TARGET)
    versions[LIVE_VERSION_ID] = replace(
        live, origin=VersionOrigin.BUILD, parent_version_id="original", run_id="original-4"
    )
    bench.change_and_write()
    assert bench.start().step is RefreshStep.TRAINING
    start = bench.school.started[-1].spec.start_from
    assert start is not None and start.run_id == live.run_id
    assert "The dataset has 23 rows. 22 of the 110 earlier ones are in it" in bench.notes()


def test_only_the_sample_of_the_earlier_rows_is_trained_again(bench: Bench) -> None:
    """MON-8, with the share that somebody chose."""
    bench.service.set_rules(CLAIMS_LINE_ID, RefreshRules(keep_percent=50), actor=LOCAL_USER)
    bench.change_and_write()
    bench.start()
    assert sum(bench.rows().values()) == 1 + 55


def test_rows_of_deleted_documents_leave_the_earlier_sample(bench: Bench) -> None:
    bench.service.set_rules(CLAIMS_LINE_ID, RefreshRules(keep_percent=100), actor=LOCAL_USER)
    bench.library.delete(5)
    bench.change_and_write()
    bench.start()
    assert "Sample guide 5.pdf" not in bench.rows()
    assert bench.now().goes_on is True


def test_only_deleted_documents_need_a_new_start(bench: Bench) -> None:
    """A model that goes on does not forget what it has learnt."""
    bench.library.delete(5)
    bench.start()
    run = bench.school.started[-1]
    assert run.spec.start_from is None
    assert (bench.now().goes_on, sum(bench.rows().values())) == (False, 100)
    assert "only a new start leaves the old ones out" in bench.notes()


def test_the_next_refresh_goes_on_from_this_one(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.train()
    bench.test()
    registry = bench.world.registry
    registry.releases.approve_all()
    second = bench.now().version_id or ""
    registry.allow(second)
    registry.set_status(second, VersionStatus.LIVE, reason="Better.", replaces=LIVE_VERSION_ID)
    plan = bench.world.service.plan_refresh(CLAIMS_LINE_ID)
    assert (plan.version_name, plan.rows_total, plan.rows_new) == ("v8", 110, 0)
    assert plan.problem is not None


def test_a_whole_model_starts_again_from_its_base_model(bench: Bench) -> None:
    registry = bench.world.registry
    version = registry.get(LIVE_VERSION_ID)
    registry.versions[version.id] = replace(version, files=version.files[1:])
    bench.change_and_write()
    bench.start()
    assert bench.school.started[-1].spec.start_from is None
    assert "v3 is a whole model" in bench.notes()


def test_each_stage_needs_rows_of_its_kind(bench: Bench) -> None:
    spec = bench.school.runs["sample-run-3"].spec
    pairs = Stage(
        method=Method.DPO, dataset=spec.stages[0].dataset, settings=Settings(epochs=1, beta=0.1)
    )
    bench.school.change(
        "sample-run-3", spec=spec.model_copy(update={"stages": (*spec.stages, pairs)})
    )
    bench.change_and_write()
    bench.start()
    assert [it.method for it in bench.school.started[-1].spec.stages] == [Method.SFT]
    bench.service.cancel(bench.now().id, reason="", actor=LOCAL_USER)
    bench.library.learnt_from(CHAT_VERSION_ID, PREFERENCE_VERSION_ID)
    bench.start()
    stages = bench.school.started[-1].spec.stages
    assert [it.method for it in stages] == [Method.SFT, Method.DPO]
    assert len({it.dataset.version_id for it in stages}) == 1
    dataset = bench.library.datasets.get_version(stages[0].dataset.version_id)
    assert set(dataset.kinds) == {RowKind.CHAT, RowKind.PREFERENCE}


# What it waits for


def test_a_document_that_waits_for_a_decision_is_left_to_a_person(bench: Bench) -> None:
    """`curation` was asked to cut it, and gave no passages. That is no failure."""
    bench.library.change(3, p4=NEW_TEXT)
    now = bench.start()
    assert (now.state, now.step, now.can_go_on) == (S.WAITING, RefreshStep.PASSAGES, True)
    assert (now.reason or "").startswith("1 changed document has no new passages yet, although")
    assert "decide about it, and cut the documents again" in (now.next_step or "")
    notes = bench.notes()
    for _ in range(4):
        bench.wait(minutes=11)
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 0), "it never gives up here"
    assert bench.notes() == notes, "nothing new to say"
    bench.library.cut()
    bench.wait(minutes=11)
    assert bench.now().step is RefreshStep.PAIRS
    assert (bench.now().reason or "").startswith("1 new passage has no rows yet. None of these")
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 0), "a person can help"
    bench.library.add_rows(3, 4)
    bench.wait(minutes=11)
    assert bench.now().step is RefreshStep.TRAINING


def test_a_person_lets_it_go_on_without_the_new_rows(bench: Bench) -> None:
    bench.change()
    assert bench.start().step is RefreshStep.PAIRS
    bench.service.go_on(bench.now().id, actor=LOCAL_USER)
    bench.tick()
    assert bench.now().step is RefreshStep.TRAINING
    assert bench.now().goes_on is False, (
        "there is nothing new to learn, only something to leave out"
    )
    with pytest.raises(RefreshNotPossibleError):
        bench.service.go_on(bench.now().id, actor=LOCAL_USER)


class Helpers:
    """Other modules cut the documents and write the rows. A test says how far they are."""

    def __init__(self) -> None:
        self.state = JobState.RUNNING
        self.problem: str | None = None
        self.next_step: str | None = "Try again."
        self.total = 4
        self.asked: list[tuple[object, ...]] = []

    def bring_up_to_date(self, project_id: str) -> str:
        self.asked.append((project_id,))
        return "work-1"

    def start_pairs(self, version_id: str, *, chunk_ids: list[str], like_version_id: str) -> str:
        self.asked.append((version_id, len(chunk_ids), like_version_id))
        return "work-2"

    def work(self, work_id: str) -> CurationWork:
        done = min(1, self.total)
        return CurationWork(self.state, done, self.total, self.problem, self.next_step)


def test_other_modules_do_the_work_once_they_can(bench: Bench) -> None:
    helpers = Helpers()
    bench.library.let_help(helpers)
    bench.library.change(3, p4=NEW_TEXT)
    now = bench.start()
    assert (now.state, now.reason) == (S.RUNNING, "The changed documents are cut (1 of 4).")
    bench.library.cut()
    bench.tick()
    assert bench.now().step is RefreshStep.PAIRS
    assert bench.now().reason == "A teacher writes pairs (1 of 4)."
    draft, count, like = helpers.asked[1]
    assert (count, like) == (1, CHAT_VERSION_ID)
    bench.library.datasets.add_rows(str(draft), bench.library.new_rows(3, 4))
    helpers.state = JobState.SUCCEEDED
    bench.tick()
    assert bench.now().step is RefreshStep.TRAINING
    assert bench.now().dataset_version_id == draft
    assert bench.now().goes_on is True
    assert len(helpers.asked) == 2, "nothing was started twice"


def test_work_of_another_module_that_fails_is_tried_again(bench: Bench) -> None:
    helpers = Helpers()
    bench.library.let_help(helpers)
    bench.library.change(3, p4=NEW_TEXT)
    helpers.state, helpers.problem = JobState.FAILED, "The disk is full."
    now = bench.start()
    assert (now.state, now.tries) == (S.WAITING, 1)
    assert now.reason == "The disk is full. The app tries it again. This was try 1 of 3."
    bench.wait(minutes=11)
    assert len(helpers.asked) == 2


def test_paused_work_waits_and_is_not_paid_for_twice(bench: Bench) -> None:
    """`datasets` pauses its run when the budget is used up, or when somebody asks for it."""
    helpers = Helpers()
    bench.library.let_help(helpers)
    bench.library.change(3, p4=NEW_TEXT)
    bench.library.cut()
    helpers.problem, helpers.total = "The model gives no answer. The run tries it again.", 0
    now = bench.start()
    assert (now.state, now.step) == (S.RUNNING, RefreshStep.PAIRS)
    assert now.reason == f"A teacher writes pairs. {helpers.problem}"
    helpers.state, helpers.problem = JobState.PAUSED, "The budget is used up."
    helpers.next_step = "Raise it, then go on with this run."
    for _ in range(4):
        bench.wait(minutes=11)
    now = bench.now()
    assert (now.state, now.tries, now.can_go_on) == (S.WAITING, 0, True)
    assert now.reason == "A teacher writes pairs, but this is paused. The budget is used up."
    assert now.next_step == "Raise it, then go on with this run."
    assert (now.screen_path or "").startswith("/datasets/versions/")
    assert len(helpers.asked) == 1, "the same run goes on"


def test_work_that_ended_long_ago_is_not_a_failure(bench: Bench) -> None:
    bench.library.change(3, p4=NEW_TEXT)
    bench.start()

    def gone(work_id: str) -> CurationWork:
        raise WorkNotFoundError("This run is not known.", "Start it again.")

    vars(bench.library.curation).update(work=gone)
    bench.wait(minutes=11)
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 0)


CASES = f"/monitoring/lines/{CLAIMS_LINE_ID}/test-cases"


def test_test_cases_from_a_changed_passage_come_first(bench: Bench) -> None:
    bench.ask("sample passage 3.4")
    bench.ask("sample passage 3.5")
    bench.change_and_write()
    now = bench.start()
    assert (now.state, now.step, now.can_go_on) == (S.WAITING, RefreshStep.TEST_CASES, True)
    assert now.reason == (
        "1 test case rests on something that has changed. An old case would mark a right answer "
        "as wrong."
    )
    assert now.screen_path == CASES
    assert bench.now().dataset_version_id is None, "nothing that costs money has begun"
    bench.service.go_on(now.id, actor=LOCAL_USER)
    bench.tick()
    assert bench.now().step is RefreshStep.TRAINING


def test_it_goes_on_when_the_decisions_are_in_the_test_set(bench: Bench) -> None:
    bench.ask("sample passage 3.4")
    bench.change_and_write()
    assert bench.start().step is RefreshStep.TEST_CASES
    book = bench.world.service.test_case_book
    [found] = [it for it in book.suggestions(CLAIMS_LINE_ID) if it.case_key]
    book.decide(found.id, CaseDecision.REMOVE, actor=LOCAL_USER)
    bench.wait(minutes=11)
    assert bench.now().reason == "1 decision is not in the test set yet."
    book.apply(bench.world.projects.get_line(CLAIMS_LINE_ID), actor=LOCAL_USER)
    bench.wait(minutes=11)
    assert bench.now().step is RefreshStep.TRAINING


def test_a_blind_case_from_a_changed_passage_waits_for_somebody_who_may_read_it(
    bench: Bench,
) -> None:
    bench.ask("sample passage 3.4", is_blind=True)
    bench.change_and_write()
    now = bench.start()
    assert (now.state, now.step) == (S.WAITING, RefreshStep.TEST_CASES)
    assert now.reason == (
        "1 blind case rests on something that has changed. Somebody who may open blind cases has "
        "to look at them."
    )


def test_new_wording_holds_up_no_refresh(bench: Bench) -> None:
    rule = "The limit for a claim is 40 days."
    bench.library.change(5, p1=rule)
    bench.library.cut()
    bench.ask(rule, number=5, version="2")
    bench.library.change(5, p1="For a claim the limit is still 40 days.")
    bench.library.cut()
    assert bench.start().step is RefreshStep.PAIRS
    assert "Only the wording changed behind 1 test case, so it stays as it is." in bench.notes()


def test_cases_of_a_document_that_is_left_out_have_to_go_too(bench: Bench) -> None:
    bench.ask("sample passage 4.2", number=4)
    now = bench.start(without_documents=[bench.library.id_of(4)], from_the_start=True)
    assert (now.state, now.step) == (S.WAITING, RefreshStep.TEST_CASES)
    [found] = bench.world.service.test_case_book.suggestions(CLAIMS_LINE_ID)
    assert (found.kind, found.why) == (
        SuggestionKind.REMOVE,
        ("“Sample guide 4.pdf” is not used any more. Left out for this refresh.",),
    )


def no_money() -> BudgetRefusedError:
    return BudgetRefusedError(
        BudgetDecision(
            action=BudgetAction.STOP,
            code="budget_used_up",
            reason="The budget of this month is used up.",
            next_step="Raise it, or wait until January 1.",
        )
    )


def test_it_waits_while_the_budget_is_used_up(bench: Bench) -> None:
    bench.change_and_write()
    bench.school.refuses = no_money()
    now = bench.start()
    assert (now.state, now.reason) == (S.WAITING, "The budget of this month is used up.")
    assert (now.next_step, now.screen_path) == ("Raise it, or wait until January 1.", "/cost")
    for _ in range(5):
        bench.wait(hours=2)
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 0), "no money is no failure"
    bench.school.refuses = None
    bench.wait(minutes=30)
    assert bench.now().state is S.WAITING, "it asks once an hour"
    bench.wait(minutes=31)
    assert bench.now().state is S.RUNNING


def test_it_asks_the_budget_before_it_starts_another_training(bench: Bench) -> None:
    """A training that is refused stays in the list as a failed run."""
    cost = bench.world.cost
    limit = Budget(
        name="Sample", scope=BudgetScope.PROJECT, scope_id=SAMPLE_PROJECT_ID, limit=Money(1, "USD")
    )
    cost.set_budget(limit)
    bench.change_and_write()
    bench.school.refuses = no_money()
    bench.start()
    for _ in range(5):
        bench.wait(hours=2)
    assert bench.now().state is S.WAITING
    assert "The budget “Sample” has a limit of" in (bench.now().reason or "")
    assert len(bench.school.started) == 1
    bench.school.refuses = None
    cost.set_budget(replace(limit, limit=Money(50_000_000, "USD")), reason="More work")
    bench.wait(hours=2)
    assert bench.now().state is S.RUNNING
    assert [run.state for run in bench.school.started] == [RunState.FAILED, RunState.RUNNING]


def test_a_project_can_want_a_decision_about_the_new_dataset(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates, datasets = bench.world.gates, bench.library.datasets
    without_gate = datasets.require_trainable

    def require_trainable(version_id: str) -> DatasetVersion:
        version = without_gate(version_id)
        gates.require(
            GateRequest(
                kind=GateKind.DATASET,
                project_id=version.project_id,
                line_id=version.line_id,
                title="Use it for training",
                subjects=(
                    GateSubject(type="dataset_version", id=version.id, name="Rows", version="1"),
                ),
            )
        )
        return version

    monkeypatch.setattr(datasets, "require_trainable", require_trainable)
    bench.change_and_write()
    now = bench.start()
    (gate,) = gates.list_gates(kinds=(GateKind.DATASET,)).items
    assert (now.state, now.step) == (S.WAITING, RefreshStep.TRAINING)
    assert now.screen_path == f"/registry/gates/{gate.id}"
    for _ in range(5):
        bench.wait(hours=1)
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 0), "a question is no failure"
    assert bench.school.started == [], "no run that failed is left in the list"
    gates.decide(gate.id, seen=gate.request.digest, approve=True, reason="Looked at the rows")
    bench.service.look_again()
    bench.tick()
    assert (bench.now().state, len(bench.school.started)) == (S.RUNNING, 1)


def test_it_looks_at_once_when_somebody_freezes_the_rows(bench: Bench) -> None:
    bench.change()
    assert bench.start().step is RefreshStep.PAIRS
    bench.library.add_rows(3, 4)
    bench.tick()
    assert bench.now().step is RefreshStep.PAIRS, "it looks every 10 minutes"
    bench.service.look_again()
    bench.tick()
    assert bench.now().step is RefreshStep.TRAINING


def test_without_the_adapter_it_starts_from_the_base_model(bench: Bench) -> None:
    """Somebody removed the files of the earlier training. The digest is still in its record."""
    bench.school.has_no_adapter = TrainingError(
        "The adapter of “v3” is not on this computer any more.",
        code="training.adapter_not_found",
        next_step="Choose another run to start from.",
    )
    bench.change_and_write()
    now = bench.start()
    assert (now.state, now.step, now.tries) == (S.RUNNING, RefreshStep.TRAINING, 0)
    assert now.goes_on is False
    assert bench.school.started[-1].spec.start_from is None
    assert bench.rows().total() == 110, "all rows that hold, and the new one"
    assert "So the training starts from the base model" in bench.notes()
    bench.train()
    bench.test()
    assert bench.now().state is S.CANDIDATE


def test_a_training_that_was_paused_says_why(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.school.change(state=RunState.PAUSED, reason="The budget has no more room.")
    bench.tick()
    assert (bench.now().state, bench.now().reason) == (S.WAITING, "The budget has no more room.")
    bench.school.change(state=RunState.RUNNING)
    bench.tick()
    assert bench.now().state is S.RUNNING


# What goes wrong


def test_it_stops_after_three_failures_and_says_so(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.school.fail()
    bench.tick()
    assert (bench.now().state, bench.now().tries) == (S.WAITING, 1)
    assert "The graphics card has no memory left." in (bench.now().reason or "")
    assert len(bench.school.started) == 1, "not at once"
    bench.wait(minutes=11)
    bench.school.fail()
    bench.tick()
    bench.wait(minutes=59)
    assert len(bench.school.started) == 2
    bench.wait(minutes=2)
    bench.school.fail()
    bench.tick()
    assert (bench.now().state, len(bench.school.started)) == (S.FAILED, 3)
    assert bench.now().reason == "It failed 3 times. The graphics card has no memory left."
    (alert,) = bench.world.alerts(AlertKind.REFRESH_FAILED)
    assert alert.title == "The refresh of Sample: Claims triage failed"
    bench.wait(days=30)
    assert len(bench.school.started) == 3


def test_a_crash_before_the_alert(bench: Bench) -> None:
    """Nobody looks at a refresh again after its end, so the alert is stored together with it."""
    bench.change_and_write()
    bench.start()
    for minutes in (11, 61):
        bench.school.fail()
        bench.tick()
        bench.wait(minutes=minutes)
    bench.school.fail()
    lose_first_alert(bench.world.service.alert_book, AlertKind.REFRESH_FAILED)
    with pytest.raises(OSError, match="stopped"):
        bench.tick()
    assert bench.now().state is not S.FAILED
    bench.tick()
    assert bench.now().state is S.FAILED
    assert len(bench.school.started) == 3, "a stop gives no training for free"
    assert len(bench.world.alerts(AlertKind.REFRESH_FAILED)) == 1


def test_a_worse_candidate_leaves_the_old_version_live(bench: Bench) -> None:
    exam = bench.world.evaluation
    bench.change_and_write()
    bench.start()
    version = bench.school.finish()
    exam.results[version.id] = (Part("Motor", 90), Part("Travel", 60))
    bench.tick()
    bench.test()
    done = bench.now()
    assert done.state is S.WORSE
    assert done.reason is not None
    assert done.reason.startswith("v8 is not good enough, so v3 stays live. “Travel” passes")
    assert done.screen_path == f"/evaluation/runs/{done.evaluation_run_id}"
    (alert,) = bench.world.alerts(AlertKind.REFRESH_FAILED)
    assert alert.title == "The refresh of Sample: Claims triage gave no better version"
    assert bench.world.registry.releases.list_gates().items == ()
    assert exam.test_sets[CLAIMS_TEST_SET_ID].blind_runs_used == 1, "no look was used up"


def test_worse_than_the_live_version_is_worse_although_every_limit_is_met(bench: Bench) -> None:
    exam = bench.world.evaluation
    bench.change_and_write()
    bench.start()
    bench.train()
    (run,) = exam.open_runs
    done = exam.finish(run.id)
    lost = PairedComparison(
        difference=Difference.WORSE,
        cases=200,
        fixed=2,
        broken=20,
        both_passed=170,
        both_failed=8,
        change=-0.09,
        interval=None,
        detail="It passes 9 points fewer cases than v3.",
    )
    live = ReferenceResult(reference=ReferenceKind.LIVE, available=True, comparison=lost)
    exam.runs[run.id] = replace(done, against_live=live)
    bench.tick()
    assert bench.now().state is S.WORSE
    assert "It passes 9 points fewer cases than v3." in (bench.now().reason or "")


def test_the_blind_part_comes_only_after_the_open_one(bench: Bench) -> None:
    exam = bench.world.evaluation
    bench.change_and_write()
    bench.start()
    version = bench.school.finish()
    passed = replace(exam.set_gate(version.id, GateStatus.PASSED), test_set_id=CLAIMS_TEST_SET_ID)
    blind = RuleResult(
        rule=Rule.BLIND_SET, status=RuleStatus.NOT_MEASURED, title="Blind", detail="Left out."
    )
    exam.gates[version.id] = replace(passed, status=GateStatus.NOT_PASSED, rules=(blind,))
    bench.tick()
    (first,) = exam.open_runs
    assert not first.included_blind
    bench.test()
    (second,) = exam.open_runs
    assert second.included_blind
    exam.gates[version.id] = passed
    bench.test()
    assert bench.now().state is S.CANDIDATE
    assert bench.now().evaluation_run_id == second.id


def test_a_gate_that_is_not_complete_waits_for_a_person(bench: Bench) -> None:
    exam = bench.world.evaluation
    bench.change_and_write()
    bench.start()
    version = bench.school.finish()
    judge = RuleResult(
        rule=Rule.JUDGE_CHECKED, status=RuleStatus.NOT_MEASURED, title="Judge", detail="Nobody."
    )
    exam.gates[version.id] = replace(
        exam.set_gate(version.id, GateStatus.NOT_PASSED),
        test_set_id=CLAIMS_TEST_SET_ID,
        summary="Nobody has compared the judge with people.",
        rules=(judge,),
    )
    bench.tick()
    bench.test()
    now = bench.now()
    assert (now.state, now.step, now.can_go_on) == (S.WAITING, RefreshStep.TEST, True)
    assert "Nobody has compared the judge with people." in (now.reason or "")
    exam.gates[version.id] = exam.set_gate(version.id, GateStatus.PASSED)
    bench.wait(minutes=11)
    assert bench.now().state is S.CANDIDATE


def test_a_model_line_without_tests_never_gets_to_a_release(bench: Bench) -> None:
    exam = bench.world.evaluation
    bench.change_and_write()
    exam.test_sets.clear()
    exam.gates.clear()
    bench.start()
    bench.school.finish()
    bench.tick()
    assert bench.now().step is RefreshStep.TEST
    assert (bench.now().reason or "").startswith("This model line has no test set")


def test_nothing_new_ends_without_a_training(bench: Bench) -> None:
    bench.library.write(3, list(reversed(bench.library.passages(3))))
    bench.library.cut()
    with pytest.raises(RefreshNotPossibleError, match="still says the same"):
        bench.start()
    assert bench.school.started == []


def test_the_engine_stops_right_after_the_training_began(bench: Bench) -> None:
    bench.change_and_write()
    bench.school.forgets = True
    bench.start()
    assert bench.now().run_id is None
    bench.wait(minutes=11)
    assert len(bench.school.started) == 1, "it finds the one that it had started"
    assert bench.now().run_id == bench.school.started[0].id


def test_it_goes_on_after_a_restart(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.world.new_service()
    bench.service = bench.world.service.refreshes
    bench.train()
    bench.test()
    assert bench.now().state is S.CANDIDATE
    assert len(bench.school.started) == 1


def test_a_person_stops_it(bench: Bench) -> None:
    bench.change_and_write()
    now = bench.start()
    bench.service.cancel(now.id, reason="Not today.", actor=LOCAL_USER)
    assert (bench.now().state, bench.now().reason) == (
        S.CANCELLED,
        "Local user stopped it. Not today.",
    )
    assert bench.school.started[-1].state is RunState.CANCELLED
    bench.wait(days=1)
    assert bench.now().state is S.CANCELLED


def test_somebody_stopped_the_training(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.school.change(state=RunState.CANCELLED)
    bench.tick()
    assert bench.now().state is S.CANCELLED
    assert bench.world.alerts(AlertKind.REFRESH_FAILED) == [], "a person knows about it"


def test_only_one_runs_at_a_time(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    with pytest.raises(RefreshNotPossibleError, match="runs already"):
        bench.start()


def test_without_a_live_version_there_is_nothing_to_refresh(bench: Bench) -> None:
    bench.world.registry.versions.clear()
    with pytest.raises(RefreshNotPossibleError, match="No version is live"):
        bench.start()
    with pytest.raises(LineNotWatchedError):
        bench.world.service.start_refresh("nope")


def test_a_version_from_outside_says_what_is_missing(bench: Bench) -> None:
    bench.school.runs.clear()
    plan = bench.world.service.plan_refresh(CLAIMS_LINE_ID)
    assert plan.problem == ("The app does not know how v3 was trained, so it cannot repeat it.")


# Going live without a question


@contextmanager
def alone(bench: Bench) -> Iterator[None]:
    bench.service.let_go_live_alone(
        CLAIMS_LINE_ID, True, reason="The tests cover every rule.", actor=LOCAL_USER
    )
    yield


def test_it_goes_live_by_itself_only_when_somebody_turned_that_on(bench: Bench) -> None:
    with alone(bench):
        bench.change_and_write()
        bench.start()
        bench.train()
        bench.test()
    done = bench.now()
    assert done.state is S.LIVE
    live = bench.world.registry.live(CLAIMS_LINE_ID)
    assert live is not None
    assert live.id == done.version_id
    (gate,) = bench.world.registry.releases.list_gates().items
    assert gate.decision is not None
    assert gate.decision.by_rule
    assert gate.decision.reason == (
        "Local user had allowed this for the model line: The tests cover every rule."
    )


def test_a_worse_candidate_does_not_go_live_by_itself(bench: Bench) -> None:
    with alone(bench):
        bench.change_and_write()
        bench.start()
        version = bench.school.finish()
        bench.world.evaluation.results[version.id] = (Part("Motor", 10),)
        bench.tick()
        bench.test()
    assert bench.now().state is S.WORSE


def test_what_no_rule_may_release_goes_to_a_person(bench: Bench) -> None:
    with alone(bench):
        bench.change_and_write()
        bench.start()
        bench.train()
        bench.world.registry.disallow(bench.now().version_id or "", "Two people have to look.")
        bench.test()
    assert bench.now().state is S.CANDIDATE
    assert "Two people have to look." in (bench.now().reason or "")


def test_a_candidate_that_cannot_take_over_leaves_the_old_one(bench: Bench) -> None:
    bench.world.serving.loads = True
    with alone(bench):
        bench.change_and_write()
        bench.start()
        bench.train()
        bench.test()
    assert bench.now().reason == "v8 starts beside v3."
    bench.world.serving.finish("There is no room on the graphics card.")
    bench.tick()
    assert bench.now().state is S.CANDIDATE
    assert "There is no room on the graphics card." in (bench.now().reason or "")


def test_turning_it_on_needs_a_reason_and_is_logged(bench: Bench) -> None:
    with pytest.raises(RefreshRulesNotValidError):
        bench.service.let_go_live_alone(CLAIMS_LINE_ID, True, reason=" ", actor=LOCAL_USER)
    with alone(bench):
        rules = bench.service.rules(CLAIMS_LINE_ID)
    assert (rules.goes_live_alone, rules.alone_allowed_by) == (True, "Local user")
    bench.service.set_rules(CLAIMS_LINE_ID, RefreshRules(wait_hours=2), actor=LOCAL_USER)
    assert bench.service.rules(CLAIMS_LINE_ID).goes_live_alone, "the other rules do not change it"
    bench.service.let_go_live_alone(CLAIMS_LINE_ID, False, reason="Look first.", actor=LOCAL_USER)
    assert bench.service.rules(CLAIMS_LINE_ID).alone_reason is None
    actions = [it.action for it in bench.world.security.audit.entries]
    assert actions == [
        "monitoring.refresh_goes_live_alone",
        "monitoring.refresh_rules_changed",
        "monitoring.refresh_asks_again",
    ]


# By itself


@pytest.fixture
def auto(bench: Bench) -> Bench:
    bench.service.set_rules(CLAIMS_LINE_ID, RefreshRules(is_automatic=True), actor=LOCAL_USER)
    bench.tick()
    return bench


def started(bench: Bench) -> int:
    return len(bench.service.list_of(CLAIMS_LINE_ID))


def test_nothing_starts_by_itself_unless_somebody_turned_it_on(bench: Bench) -> None:
    bench.change_and_write()
    bench.wait(days=30)
    watch = bench.world.service.refresh(CLAIMS_LINE_ID)
    assert (watch.current, watch.due_at, watch.changed_count) == (None, None, 1)


def test_the_changes_of_a_day_come_into_one_refresh(auto: Bench) -> None:
    auto.change(3)
    auto.wait(minutes=11)
    watch = auto.world.service.refresh(CLAIMS_LINE_ID)
    assert watch.changed_count == 1
    assert watch.due_at is not None
    for number in range(4, 10):
        auto.wait(hours=3)
        auto.change(number)
    assert started(auto) == 0
    auto.wait(hours=6)
    assert started(auto) == 1
    now = auto.now()
    assert now.trigger is RefreshTrigger.DOCUMENTS
    assert now.trigger_detail == "7 documents behind v3 changed."
    assert now.started_by == "The app"


def test_a_person_allows_the_cost_of_an_automatic_one(auto: Bench) -> None:
    auto.change_and_write()
    auto.wait(minutes=11)
    auto.wait(days=1)
    assert (auto.now().state, auto.now().step) == (S.WAITING, RefreshStep.APPROVAL)
    (gate,) = auto.world.gates.list_gates().items
    assert gate.request.kind is GateKind.REFRESH
    said = {it.label: it.value for it in gate.request.evidence}
    assert said["Changed documents"] == "1 of 11"
    assert said["Earlier rows that are trained again"] == "22 of 110"
    assert auto.school.started == []
    auto.world.gates.approve_all("Worth it.")
    auto.tick()
    assert auto.now().step is RefreshStep.TRAINING
    assert "Allowed by Local user: Worth it." in auto.notes()


def test_a_person_refuses_an_automatic_one(auto: Bench) -> None:
    auto.change_and_write()
    auto.wait(minutes=11)
    auto.wait(days=1)
    (gate,) = auto.world.gates.list_gates().items
    auto.world.gates.decide(gate.id, seen=gate.request.digest, approve=False, reason="Not now.")
    auto.tick()
    assert auto.now().state is S.CANCELLED
    auto.wait(days=30)
    assert started(auto) == 1, "the same changes are not asked about again"
    auto.change(4)
    auto.wait(minutes=11)
    auto.wait(days=1)
    assert started(auto) == 2


def test_with_the_gate_off_nobody_is_asked_at_the_start(auto: Bench) -> None:
    auto.world.gates.set_gate(
        auto.world.projects.get_line(CLAIMS_LINE_ID).project_id,
        GateKind.REFRESH,
        is_on=False,
        reason="Cheap.",
    )
    auto.change_and_write()
    auto.wait(minutes=11)
    auto.wait(days=1)
    assert auto.now().step is RefreshStep.TRAINING


def test_there_are_days_between_two_automatic_ones(auto: Bench) -> None:
    auto.change_and_write()
    auto.wait(minutes=11)
    auto.wait(days=1)
    first = auto.now()
    auto.service.cancel(first.id, reason="", actor=LOCAL_USER)
    auto.change(4)
    auto.wait(minutes=11)
    auto.wait(days=2)
    assert started(auto) == 1
    watch = auto.world.service.refresh(CLAIMS_LINE_ID)
    assert watch.due_at is not None
    assert (watch.due_at - first.started_at).days == 7
    auto.wait(days=6)
    assert started(auto) == 2


def test_documents_that_only_moved_text_end_it_quietly(auto: Bench) -> None:
    auto.library.write(3, list(reversed(auto.library.passages(3))))
    auto.library.cut()
    auto.wait(minutes=11)
    auto.wait(days=1)
    assert auto.now().state is S.NOT_NEEDED
    assert auto.world.gates.list_gates().items == ()
    assert auto.school.started == []


def test_a_failed_test_starts_one(auto: Bench) -> None:
    """MON-5."""
    auto.library.add_rows(7, 1, 2)
    auto.world.released_with(Part("Motor", 95))
    auto.world.check(Part("Motor", 60))
    auto.world.clock.go(minutes=11)
    auto.tick()
    now = auto.now()
    assert now.trigger is RefreshTrigger.TEST
    assert now.trigger_detail.startswith("v3 failed its test.")
    assert now.step is RefreshStep.APPROVAL
    auto.world.gates.approve_all()
    auto.tick()
    assert auto.now().step is RefreshStep.TRAINING


def test_a_failed_test_without_new_rows_says_what_is_missing(auto: Bench) -> None:
    auto.world.released_with(Part("Motor", 95))
    auto.world.check(Part("Motor", 60))
    auto.world.clock.go(minutes=11)
    auto.tick()
    now = auto.now()
    assert now.state is S.WAITING
    assert "There is nothing new to learn from yet." in (now.reason or "")
    assert auto.world.gates.list_gates().items == ()
    auto.library.add_rows(7, 1)
    auto.wait(minutes=11)
    assert (auto.now().screen_path or "").startswith("/registry/gates/")


def test_nothing_starts_while_the_app_has_stepped_back(auto: Bench) -> None:
    road = Road(auto.world)
    road.drive(11)
    auto.world.serving.break_down("The process ended.")
    road.drive(5, until=lambda: road.watch().open)
    assert road.watch().open is not None
    auto.change_and_write()
    auto.wait(minutes=11)
    auto.wait(days=3)
    assert started(auto) == 0


def test_a_document_that_cannot_be_read_yet_counts_again_when_it_can(auto: Bench) -> None:
    auto.library.change(3, p4=NEW_TEXT)
    auto.library.sources.set_state(
        auto.library.id_of(3), DocumentState.NEEDS_REVIEW, "The scan is hard to read."
    )
    auto.wait(minutes=11)
    auto.wait(days=1)
    first = auto.now()
    auto.service.cancel(first.id, reason="", actor=LOCAL_USER)
    auto.library.sources.set_state(auto.library.id_of(3), DocumentState.READY)
    auto.wait(minutes=11)
    assert auto.world.service.refresh(CLAIMS_LINE_ID).changed_count == 1


# What is written down


def test_the_activity_log_says_who_and_what(bench: Bench) -> None:
    bench.change_and_write()
    bench.start(reason="The new policy is out.")
    bench.train()
    bench.test()
    entries = [it for it in bench.world.security.audit.entries if "refresh" in it.action]
    assert [(it.action, it.actor) for it in entries] == [
        ("monitoring.refresh_started", LOCAL_USER),
        ("monitoring.refresh_trained", LOCAL_USER),
        ("monitoring.refresh_ended", THE_APP),
    ]
    assert entries[1].object_id == bench.school.started[0].id
    assert "The new policy is out." in bench.notes()


@pytest.mark.parametrize(
    "rules",
    [
        RefreshRules(wait_hours=-1),
        RefreshRules(days_between=366),
        RefreshRules(keep_percent=0),
        RefreshRules(keep_percent=101),
    ],
)
def test_rules_outside_their_range_are_refused(bench: Bench, rules: RefreshRules) -> None:
    with pytest.raises(RefreshRulesNotValidError):
        bench.service.set_rules(CLAIMS_LINE_ID, rules, actor=LOCAL_USER)


def test_rows_for_testing_are_never_trained(bench: Bench) -> None:
    bench.change()
    bench.library.add_rows(3, 4)
    bench.library.add_rows(6, 1, split=Split.TEST, answer="Only for the test")
    bench.start()
    rows = bench.library.datasets.rows[bench.now().dataset_version_id or ""]
    assert not any("Only for the test" in (it.messages[-1].content or "") for it in rows)


def test_a_deleted_line_takes_its_refreshes_along(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    assert bench.world.service.count_for(CLAIMS_LINE_ID)["refreshes"] == 1
    bench.world.service.delete_line(CLAIMS_LINE_ID)
    assert started(bench) == 0


def test_the_release_gate_is_the_normal_one(bench: Bench) -> None:
    bench.world.registry.register(sample_new_version("another"))
    bench.change_and_write()
    bench.start()
    bench.train()
    bench.test()
    (gate,) = bench.world.registry.releases.list_gates().items
    assert (gate.request.kind, gate.state) == (GateKind.PROMOTION, GateState.OPEN)
