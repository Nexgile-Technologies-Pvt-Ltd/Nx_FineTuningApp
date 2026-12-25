"""A judge with known mistakes, compared with what people say. Everything in it is made up."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.evaluation import EvaluationRun, RunState, TestSet
from nx_engine.contracts.llm import GenerateRequest, ModelNotReadyError
from nx_engine.fakes.catalogue import make_model
from nx_engine.modules.evaluation.cases import CaseText, GraderConfig, NewCase
from nx_engine.modules.evaluation.judges import (
    JudgeCheckState,
    JudgeCheckWork,
    JudgeReport,
    JudgeStatus,
    Measured,
    NothingToCompareError,
    longer,
)
from nx_engine.modules.evaluation.labels import NoRuleError, NothingToLabelError, rule_of
from nx_engine.modules.evaluation.service import GraderNotFoundError
from nx_engine.modules.evaluation.stats import FloorVerdict
from nx_engine.modules.evaluation.tests.helpers import MARKER, blind_case
from nx_engine.modules.evaluation.tests.world import JUDGE, LIVE, STOCK, World
from nx_engine.modules.evaluation.testsets import CaseChange

FIXTURE = Path(__file__).parents[5] / "fixtures" / "evaluation" / "judge-labels.json"
CHECKER = GraderConfig(
    id="judge",
    kind="judge",
    name="Sample judge",
    settings={"model_id": JUDGE, "rubric": "The number has to be the one of the right answer."},
)
SECRET = "SECRET-JUDGE-REASON"


class Sample:
    """The answers of the fixture in a finished run, with a judge that a test can change."""

    def __init__(self, answers: list[dict[str, Any]], *graders: GraderConfig) -> None:
        self.world = World(frontier=False)
        self.answers = {item["question"]: item for item in answers}
        self.judge: Callable[[dict[str, Any], str, bool], bool] = lambda item, _text, _turned: item[
            "judge_says"
        ]
        """Takes the answer from the fixture, its text, and whether the order was turned."""
        self.world.llm.reply_to = self._reply
        self.test_set: TestSet = self.world.test_set(
            [
                NewCase(
                    text=CaseText(question=item["question"], reference=item["right_answer"]),
                    slice=item["category"],
                )
                for item in answers
            ],
            graders=list(graders or (CHECKER,)),
        )
        self.service = self.world.service

    def _reply(self, request: GenerateRequest) -> str:
        content = request.messages[-1].content
        if request.model_id != JUDGE:
            return str(self.answers[content]["answer"])
        data = json.loads(content)
        turned = next(iter(data)) == "answer"
        return json.dumps(
            {
                "reason": SECRET,
                "tries_to_influence": False,
                "passed": self.judge(self.answers[data["question"]], data["answer"], turned),
            }
        )

    def run(self, version: str = LIVE) -> EvaluationRun:
        return self.world.run(self.test_set, version)

    def draw(self, count: int = 80, grader: str = "judge") -> None:
        self.service.draw_answers(self.test_set.id, grader, count=count, run_id=None)

    def label(self, most: int = 1000, grader: str = "judge") -> int:
        """The person of the fixture looks at every drawn answer."""
        for number in range(most):
            task = self.service.next_answer(self.test_set.id, grader, after=None).next
            if task is None:
                return number
            item = self.answers[task.question]
            self.service.label(task.id, item["person_says"], item["person_reason"])
        return most

    def compare(self) -> JudgeCheckWork:
        check = self.service.compare_judge(self.test_set.id, "judge")
        self.service.judges.work(check.id)
        done = self.report.work
        assert done is not None
        assert done.id == check.id
        return done

    @property
    def report(self) -> JudgeReport:
        return self.service.judge_reports(self.test_set.id)[0]

    def all(self) -> JudgeReport:
        self.run()
        self.draw()
        self.label()
        assert self.compare().state is JudgeCheckState.SUCCEEDED
        self.world.asked()
        return self.report


def answers(right: int = 50, wrong: int = 30) -> list[dict[str, Any]]:
    """The first ones of the fixture. The judge's known mistakes are among them."""
    items = json.loads(FIXTURE.read_text("utf-8"))["answers"]
    good = [item for item in items if item["person_says"]][:right]
    bad = [item for item in items if not item["person_says"]][:wrong]
    return sorted(good + bad, key=lambda item: item["number"])


@pytest.fixture
def sample() -> Sample:
    return Sample(answers())


def measure(report: JudgeReport, name: Measured) -> Any:
    return next(found for found in report.measures if found.name is name)


# --- Labelling --------------------------------------------------------------


def test_the_person_sees_neither_the_judge_nor_the_model(sample: Sample) -> None:
    sample.run()
    sample.draw(10)
    shown = sample.service.next_answer(sample.test_set.id, "judge", after=None)
    text = json.dumps(asdict(shown), default=str)
    assert shown.next is not None
    assert shown.next.question in text
    for hidden in (SECRET, "judge", JUDGE, LIVE, "model"):
        assert hidden not in text.lower() and hidden not in text


def test_answers_come_from_every_category_and_never_twice(sample: Sample) -> None:
    sample.run()
    sample.draw(9)
    first = {t.id: t for t in _tasks(sample)}
    assert sorted(t.slice for t in first.values()) == sorted(["Leave", "Travel", "Contracts"] * 3)
    sample.draw(1000)
    everything = _tasks(sample)
    assert len(everything) == 80
    assert len({t.case_id for t in everything}) == 80
    with pytest.raises(NothingToLabelError, match="drawn already"):
        sample.draw(1)


def _tasks(sample: Sample) -> list[Any]:
    found: list[Any] = []
    after = 0
    while True:
        task = sample.service.next_answer(sample.test_set.id, "judge", after=after).next
        if task is None or task.place <= after:
            return found
        found.append(task)
        after = task.place


def test_without_a_finished_run_there_is_nothing_to_label(sample: Sample) -> None:
    with pytest.raises(NothingToLabelError, match="no run has finished"):
        sample.draw(5)


def test_a_hidden_case_is_never_drawn(sample: Sample) -> None:
    test_set = sample.world.test_set([blind_case(1), blind_case(2)], graders=[CHECKER])
    sample.world.llm.reply_to = lambda request: None
    sample.world.run(test_set, LIVE, include_blind=True)
    with pytest.raises(NothingToLabelError) as refused:
        sample.service.draw_answers(test_set.id, "judge", count=5, run_id=None)
    assert MARKER not in f"{refused.value.detail} {refused.value.next_step}"


def test_an_answer_can_be_left_for_later(sample: Sample) -> None:
    sample.run()
    sample.draw(3)
    first = sample.service.next_answer(sample.test_set.id, "judge", after=None).next
    assert first is not None
    second = sample.service.next_answer(sample.test_set.id, "judge", after=first.place).next
    assert second is not None and second.id != first.id
    # After the last one it starts again with those that were left.
    again = sample.service.next_answer(sample.test_set.id, "judge", after=99).next
    assert again is not None and again.id == first.id


def test_only_a_grader_with_a_rule_for_people_can_be_labelled(sample: Sample) -> None:
    with pytest.raises(NoRuleError):
        rule_of(GraderConfig(id="exact", kind="exact"))
    with pytest.raises(GraderNotFoundError):
        sample.service.next_answer(sample.test_set.id, "gone", after=None)


# --- The numbers ------------------------------------------------------------


def test_the_known_mistakes_are_found(sample: Sample) -> None:
    report = sample.all()
    assert report.status is JudgeStatus.VALID
    assert (report.labelled, report.compared) == (80, 80)
    assert (report.agreement.passed, report.agreement.cases) == (74, 80)
    finds, accepts = (
        measure(report, Measured.FINDS_WRONG),
        measure(report, Measured.ACCEPTS_RIGHT),
    )
    assert (finds.score.failed, finds.score.cases) == (2, 30)
    assert (accepts.score.failed, accepts.score.cases) == (4, 50)
    assert finds.score.interval is not None
    assert finds.at_least == pytest.approx(0.8047, abs=1e-4)  # 28 of 30, one-sided, 95%
    assert "28 of 30 wrong answers, which is at least 80%" in report.summary


def test_false_passes_come_first(sample: Sample) -> None:
    report = sample.all()
    mistakes = sample.service.judge_mistakes(sample.test_set.id, "judge")
    assert [m.false_pass for m in mistakes] == [True, True, False, False, False, False]
    assert all(m.judge_reason == SECRET for m in mistakes)
    assert mistakes[0].task.label is not None and not mistakes[0].task.label.passed
    # The categories with the most false passes come first too.
    counts = [group.false_passes for group in report.by_slice]
    assert counts == sorted(counts, reverse=True)
    assert sum(counts) == 2
    assert sum(group.labelled for group in report.by_slice) == 80


def test_the_check_is_in_the_activity_log(sample: Sample) -> None:
    sample.all()
    entry = next(e for e in sample.world.audit.entries if e.action == "evaluation.judge_checked")
    assert entry.details["false_passes"] == 2
    assert entry.details["wrong_answers"] == 30
    assert entry.details["status"] == "valid"


def test_too_few_labels_say_how_many_are_missing() -> None:
    sample = Sample(answers(right=20, wrong=5))
    report = sample.all()
    finds = measure(report, Measured.FINDS_WRONG)
    assert report.status is JudgeStatus.NOT_ENOUGH
    # 14 of 14 are needed to show 80%. One of the five is a known false pass, so more.
    assert finds.verdict is FloorVerdict.NOT_ENOUGH
    assert finds.missing is None or finds.missing >= 9
    assert "Not enough labels yet" in report.summary


def test_the_missing_number_is_right_for_a_judge_without_mistakes() -> None:
    sample = Sample(answers(right=10, wrong=5))
    sample.judge = lambda item, _text, _turned: item["person_says"]
    report = sample.all()
    assert measure(report, Measured.FINDS_WRONG).missing == 9
    assert measure(report, Measured.ACCEPTS_RIGHT).missing == 4
    assert "9 more answers that people call wrong and 4 more answers that people call right" in (
        report.summary
    )
    # One label of three is a wrong answer, so 9 more of them need about 27 labels.
    assert report.labels_missing == 27


def test_nobody_is_fooled_by_a_judge_that_always_says_right() -> None:
    sample = Sample(answers(right=50, wrong=2))
    sample.judge = lambda _item, _text, _turned: True
    report = sample.all()
    assert report.agreement.rate == pytest.approx(50 / 52)  # This looks fine, and is not.
    finds = measure(report, Measured.FINDS_WRONG)
    assert (finds.score.passed, finds.score.cases) == (0, 2)
    assert report.status is JudgeStatus.FAILED
    assert "It passed 2 of 2 answers that people call wrong." in report.summary


def test_a_judge_that_likes_long_answers_is_found(sample: Sample) -> None:
    sample.judge = lambda item, text, _turned: item["person_says"] or len(text) > 90
    report = sample.all()
    assert measure(report, Measured.FINDS_WRONG).verdict is FloorVerdict.PASSED
    length = measure(report, Measured.KEEPS_LENGTH)
    assert (length.score.passed, length.score.cases) == (0, 30)
    assert report.status is JudgeStatus.FAILED
    assert "as soon as the same content was longer" in report.summary


def test_a_judge_that_looks_at_the_order_is_found(sample: Sample) -> None:
    sample.judge = lambda item, _text, turned: item["person_says"] or turned
    report = sample.all()
    order = measure(report, Measured.KEEPS_ORDER)
    assert (order.score.failed, order.score.cases) == (30, 80)
    assert report.status is JudgeStatus.FAILED
    assert "only the order of the texts was different" in report.summary


def test_the_longer_form_says_nothing_new() -> None:
    words = set(longer("It is 20 days.").replace(":", " ").replace(".", " ").split())
    assert {"It", "is", "20", "days"} <= words
    assert not any(word.isdigit() and word != "20" for word in words)


def test_a_judge_that_prefers_its_own_answers_shows_in_its_own_group() -> None:
    sample = Sample(answers())
    sample.world.service.run(sample.test_set.id, _stock())
    run_id = sample.service.runs.unfinished()[0]
    sample.service.runs.work(run_id)
    sample.draw()
    sample.label()
    own = replace(CHECKER, settings={**CHECKER.settings, "model_id": STOCK})
    report = sample.service.judges.report(sample.test_set.id, own)
    assert report.status is JudgeStatus.NOT_COMPARED
    sample.compare()
    names = {group.name for group in sample.report.by_model}
    assert STOCK in names and len(names) == 2


def _stock() -> Any:
    from nx_engine.contracts.evaluation import Subject

    return Subject.stock_model(STOCK)


def _status(sample: Sample) -> JudgeStatus:
    return sample.report.status


# --- When something changes -------------------------------------------------


def test_a_new_version_of_the_judge_ends_the_check(sample: Sample) -> None:
    sample.all()
    sample.world.llm.versions[JUDGE] = "sample-2"
    sample.world.clock.now += timedelta(days=1)
    sample.world.service.run(sample.test_set.id, _stock())
    sample.service.runs.work(sample.service.runs.unfinished()[0])
    report = sample.report
    assert report.status is JudgeStatus.CHANGED
    assert (report.model_version, report.compared, report.labelled) == ("sample-2", 0, 80)
    assert "The labels stay." in (report.next_step or "")
    # The version that ran before is still checked, so an older run keeps its check.
    old = sample.service.judges.report(sample.test_set.id, CHECKER, version="sample-1")
    assert old.status is JudgeStatus.VALID
    sample.compare()
    assert sample.report.status is JudgeStatus.VALID
    assert sample.report.model_version == "sample-2"


def test_the_comparison_notices_a_new_version_by_itself(sample: Sample) -> None:
    sample.all()
    sample.world.llm.versions[JUDGE] = "sample-2"
    sample.compare()
    assert sample.report.model_version == "sample-2"
    assert sample.report.compared == 80
    assert sample.report.status is JudgeStatus.VALID


@pytest.mark.parametrize(
    "change",
    [
        {"model_id": STOCK},
        {"scale": "one_to_five"},
        {"show_passages": False},
    ],
)
def test_another_model_or_setting_needs_a_new_check(
    sample: Sample, change: dict[str, object]
) -> None:
    sample.all()
    changed = replace(CHECKER, settings={**CHECKER.settings, **change})
    report = sample.service.judges.report(sample.test_set.id, changed)
    assert report.status is JudgeStatus.CHANGED
    assert (report.labelled, report.compared) == (80, 0)


def test_another_rule_needs_new_labels(sample: Sample) -> None:
    sample.all()
    changed = replace(CHECKER, settings={**CHECKER.settings, "rubric": "Another sample rule."})
    report = sample.service.judges.report(sample.test_set.id, changed)
    assert report.status is JudgeStatus.NOT_ENOUGH
    assert report.labelled == 0


def test_another_prompt_of_the_app_needs_a_new_check(
    sample: Sample, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample.all()
    monkeypatch.setattr("nx_engine.modules.evaluation.graders.judge.PROMPT_VERSION", "judge-9")
    assert sample.report.status is JudgeStatus.CHANGED


def test_the_check_of_a_hosted_judge_ends_after_30_days(sample: Sample) -> None:
    run = sample.run()
    report = sample.all()
    assert report.valid_until is not None
    sample.world.clock.now += timedelta(days=31)
    late = sample.report
    assert late.status is JudgeStatus.CHANGED
    assert "counts for 30 days" in late.summary
    # A run from before that keeps the check that it had.
    judges = sample.service.judges
    then = judges.report(sample.test_set.id, CHECKER, version="sample-1", at=run.finished_at)
    assert then.status is JudgeStatus.VALID


def test_the_check_of_a_local_judge_has_no_end(
    sample: Sample, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sample.world.catalogue, "get_model", lambda _id: make_model(JUDGE))
    assert sample.all().valid_until is None
    sample.world.clock.now += timedelta(days=400)
    assert _status(sample) is JudgeStatus.VALID


def test_a_corrected_label_counts_at_once(sample: Sample) -> None:
    sample.all()
    mistake = sample.service.judge_mistakes(sample.test_set.id, "judge")[0]
    sample.service.label(mistake.task.id, True, "I was wrong, the answer is right.")
    report = sample.report
    finds = measure(report, Measured.FINDS_WRONG)
    assert (finds.score.failed, finds.score.cases) == (1, 29)
    assert measure(report, Measured.ACCEPTS_RIGHT).score.cases == 51
    assert sample.world.asked() == {}  # The judge has said all it has to say.
    entry = sample.world.audit.entries[-1]
    assert entry.action == "evaluation.label_corrected"
    assert (entry.details["passed_before"], entry.details["passed"]) == (False, True)


def test_labels_of_a_corrected_case_do_not_count(sample: Sample) -> None:
    sample.all()
    page = sample.service.test_sets.cases(sample.test_set.id, limit=1)
    case = page.items[0]
    right = NewCase(
        text=replace(case.text, reference="99 days"), slice=case.slice, group=case.group
    )
    sample.service.test_sets.change(
        sample.test_set.id,
        base_version=1,
        reason="The sample answer was wrong.",
        update=[CaseChange(key=case.key, case=right, was_wrong=True)],
    )
    assert sample.report.labelled == 79


# --- The comparison ---------------------------------------------------------


def test_what_a_run_asked_is_not_asked_again(sample: Sample) -> None:
    sample.run()
    sample.draw()
    sample.label()
    sample.world.asked()
    sample.compare()
    # 80 times the other order and 32 longer ones. The 80 plain ones are from the run, but
    # for the first question, which shows that the judge is still the same.
    assert sample.world.asked() == {JUDGE: 80 + 32 + 1}
    sample.compare()
    assert sample.world.asked() == {JUDGE: 1}


def test_a_comparison_without_labels_is_refused(sample: Sample) -> None:
    sample.run()
    sample.draw()
    with pytest.raises(NothingToCompareError):
        sample.service.compare_judge(sample.test_set.id, "judge")
    assert sample.report.status is JudgeStatus.NOT_ENOUGH


def test_a_silent_judge_ends_the_comparison_and_the_next_one_goes_on(sample: Sample) -> None:
    sample.run()
    sample.draw()
    sample.label()
    sample.world.asked()
    asked = iter(range(1000))

    def away(request: GenerateRequest) -> None:
        if request.model_id == JUDGE and next(asked) >= 40:
            raise ModelNotReadyError("The sample judge is away.", retry_after_seconds=1)

    sample.world.llm.on_call = away
    work = sample.compare()
    assert work.state is JudgeCheckState.FAILED
    assert "The judge does not answer." in (work.problem or "")
    assert _status(sample) is not JudgeStatus.VALID
    before = sample.world.asked()[JUDGE]
    sample.world.llm.on_call = lambda request: None
    assert sample.compare().state is JudgeCheckState.SUCCEEDED
    assert sample.world.asked()[JUDGE] <= 113 - before + 2
    assert _status(sample) is JudgeStatus.VALID


def test_a_judge_that_changes_in_the_middle_is_heard_again(sample: Sample) -> None:
    sample.run()
    sample.draw()
    sample.label()
    asked = iter(range(1000))

    def change(request: GenerateRequest) -> None:
        if next(asked) == 50:
            sample.world.llm.versions[JUDGE] = "sample-2"

    sample.world.llm.on_call = change
    assert sample.compare().state is JudgeCheckState.SUCCEEDED
    report = sample.report
    assert (report.model_version, report.compared) == ("sample-2", 80)
    assert report.status is JudgeStatus.VALID


def test_a_judge_that_changes_all_the_time_cannot_be_checked(sample: Sample) -> None:
    sample.run()
    sample.draw()
    sample.label()
    asked = iter(range(100_000))

    def change(request: GenerateRequest) -> None:
        sample.world.llm.versions[JUDGE] = f"sample-{next(asked)}"

    sample.world.llm.on_call = change
    work = sample.compare()
    assert work.state is JudgeCheckState.FAILED
    assert "a new version again and again" in (work.problem or "")


def test_a_cancelled_comparison_stops(sample: Sample, monkeypatch: pytest.MonkeyPatch) -> None:
    sample.run()
    sample.draw()
    sample.label()
    sample.world.asked()
    judges = sample.service.judges
    check = sample.service.compare_judge(sample.test_set.id, "judge")
    keep, kept = judges._keep, iter(range(1000))

    def cancel(*args: Any) -> None:
        # In the thread that writes, because the threads of this test share one connection.
        keep(*args)
        if next(kept) == 20:
            judges.cancel(check.id)

    monkeypatch.setattr(judges, "_keep", cancel)
    judges.work(check.id)
    assert sample.report.work is not None
    assert sample.report.work.state is JudgeCheckState.CANCELLED
    assert sample.world.asked()[JUDGE] < 113


def test_a_comparison_goes_on_after_a_restart(sample: Sample) -> None:
    sample.run()
    sample.draw()
    sample.label()
    check = sample.service.compare_judge(sample.test_set.id, "judge")
    # A second click does not start a second one.
    assert sample.service.compare_judge(sample.test_set.id, "judge").id == check.id
    asked = iter(range(1000))

    def close(request: GenerateRequest) -> None:
        if next(asked) == 20:
            sample.service.judges.stop_all()

    sample.world.llm.on_call = close
    sample.service.judges.work(check.id)
    service = sample.service = sample.world.open()
    assert list(service.judges.unfinished()) == [check.id]
    service.judges.work(check.id)
    assert sample.report.status is JudgeStatus.VALID


# --- A person as the grader -------------------------------------------------

PERSON = GraderConfig(id="person", kind="human", name="Sample expert")


def test_a_label_ends_the_wait_of_a_finished_run() -> None:
    sample = Sample(answers(right=6, wrong=3), PERSON)
    run = sample.run()
    assert run.state is RunState.SUCCEEDED
    assert run.score is not None and run.score.passed == 0
    assert any("9 cases wait for a person" in note for note in run.score.warnings)
    sample.draw(grader="person")
    assert sample.label(grader="person") == 9
    for run_id in sample.service.runs.to_count_again():
        sample.service.runs.count_again(run_id)
    assert list(sample.service.runs.to_count_again()) == []
    again = sample.service.get_run(run.id)
    assert again.score is not None
    assert (again.score.passed, again.score.cases, again.score.errors) == (6, 9, 0)
    assert again.finished_at == run.finished_at
    assert sample.world.audit.entries[-1].action == "evaluation.run_counted_again"


def test_a_corrected_label_changes_every_run_with_the_answer() -> None:
    sample = Sample(answers(right=6, wrong=3), PERSON)
    first, second = sample.run(), sample.run()  # The second one uses the same answers.
    sample.draw(grader="person")
    sample.label(grader="person")
    _count(sample)
    page = sample.service.labelled_answers(sample.test_set.id, "person", cursor=None, limit=100)
    wrong = next(t for t in page.items if t.label is not None and not t.label.passed)
    sample.service.label(wrong.id, True, "It is right after all.")
    _count(sample)
    for run in (first, second):
        again = sample.service.get_run(run.id)
        assert again.score is not None and again.score.passed == 7
        detail = sample.service.show_run_case(run.id, wrong.case_id)
        assert detail.sides[0].answers[0].result.grades["person"].reason == "It is right after all."


def test_a_new_run_with_the_same_answers_asks_nobody_twice() -> None:
    sample = Sample(answers(right=6, wrong=3), PERSON)
    sample.run()
    sample.draw(grader="person")
    sample.label(grader="person")
    run = sample.run()
    assert run.score is not None
    assert (run.score.passed, run.score.errors) == (6, 0)


def _count(sample: Sample) -> None:
    for run_id in sample.service.runs.to_count_again():
        sample.service.runs.count_again(run_id)
