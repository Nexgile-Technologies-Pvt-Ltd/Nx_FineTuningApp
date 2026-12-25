"""Grade answers that belong to no test case, with the graders of a test set.

The fit check asks the base model what it already knows, and needs somebody to say which
answers are right. Nothing is stored here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import AnswerGrade, AnswersNotGradedError, AnswerToGrade
from nx_engine.contracts.llm import CallContext, CancelToken, Llm
from nx_engine.modules.evaluation.graders import (
    CombinedGrade,
    GraderInput,
    GradeStatus,
    Tools,
    grade_all,
    make_grader,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.judges import JudgeReport, Judges, JudgeStatus, version_of
from nx_engine.modules.evaluation.runner import GRADING_AT_ONCE
from nx_engine.modules.evaluation.servers import PauseError, Servers
from nx_engine.modules.evaluation.testsets import TestSets, VersionInfo

_NOT_FOR_ONE_ANSWER: Mapping[str, str] = {
    "human": "In this test set a person decides about each answer.",
    "safety": "This is a safety set. Its check needs to know what each case expects.",
    "general": "This is a set of general skills. Its check needs to know what each case expects.",
    "citation": "This test set checks which passages an answer names, and a single answer has none.",
}


class SingleAnswers:
    def __init__(
        self,
        *,
        test_sets: TestSets,
        judges: Judges,
        servers: Servers,
        sandbox: Sandbox,
        llm: Llm,
    ) -> None:
        self._test_sets = test_sets
        self._judges = judges
        self._servers = servers
        self._sandbox = sandbox
        self._llm = llm

    def judge_models(self, test_set_id: str, version: int | None) -> Sequence[str]:
        info = self._test_sets.info(test_set_id, version)
        return tuple(dict.fromkeys(report.model_id for report in self._usable_judges(info)))

    def grade(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None,
        purpose: Purpose,
        context: CallContext,
        cancel: CancelToken,
    ) -> Sequence[AnswerGrade]:
        info = self._test_sets.info(test_set_id, version)
        judges = {report.grader_id: report for report in self._usable_judges(info)}
        if not answers:
            return ()
        tools = Tools(
            sandbox=self._sandbox, llm=self._llm, context=context, cancel=cancel, purpose=purpose
        )
        graders = [(config, make_grader(config, tools)) for config in info.graders]
        good = {(report.grader_id, report.model_version or "") for report in judges.values()}

        def ask(answer: AnswerToGrade) -> CombinedGrade | None:
            if cancel.cancelled:
                return None
            item = GraderInput(
                question=answer.question, answer=answer.answer, reference=answer.reference
            )
            return grade_all(graders, item, info.grader_rule)

        def read(grade: CombinedGrade | None) -> AnswerGrade:
            if grade is None or cancel.cancelled:
                return AnswerGrade(passed=None, reason="Stopped before this answer was graded.")
            for grader_id in judges:
                one = grade.grades[grader_id]
                if one.details.get("refused"):
                    raise AnswersNotGradedError(one.reason)
                self._check_version(info, judges[grader_id], version_of(one), good)
            decided = grade.status in (GradeStatus.PASSED, GradeStatus.FAILED)
            return AnswerGrade(passed=grade.passed if decided else None, reason=grade.reason)

        with ExitStack() as running:
            for model_id in sorted({report.model_id for report in judges.values()}):
                try:
                    running.enter_context(self._servers.judge_ready(model_id, context, cancel))
                except PauseError as problem:
                    if cancel.cancelled:
                        return [read(None) for _ in answers]
                    raise AnswersNotGradedError(problem.reason) from None
            # One answer goes first. When the judge refuses it, the others cost nothing.
            first = ask(answers[0])
            grades = [read(first)]
            if first is not None and not cancel.cancelled:
                for grader_id in judges:
                    if (one := first.grades[grader_id]).can_retry:
                        raise AnswersNotGradedError(f"The judge does not answer. {one.reason}")
            with ThreadPoolExecutor(GRADING_AT_ONCE, "nx-single-answers") as pool:
                waiting = [pool.submit(ask, answer) for answer in answers[1:]]
                try:
                    grades += [read(task.result()) for task in waiting]
                finally:
                    for task in waiting:
                        task.cancel()
        return grades

    def _usable_judges(self, info: VersionInfo) -> Sequence[JudgeReport]:
        """Raises when a grader cannot decide about an answer without a case, or when a judge
        does not count, because nobody compared it with people."""
        reports: list[JudgeReport] = []
        for config in info.graders:
            if config.kind in _NOT_FOR_ONE_ANSWER:
                raise AnswersNotGradedError(
                    f"{_NOT_FOR_ONE_ANSWER[config.kind]} So it cannot grade single answers.",
                    next_step="Choose a test set with other graders.",
                )
            if config.kind == "judge":
                report = self._judges.report(info.test_set.id, config)
                if report.status is not JudgeStatus.VALID:
                    raise AnswersNotGradedError(
                        f"The judge “{report.grader_name}” does not count yet. {report.summary}",
                        next_step=report.next_step,
                    )
                reports.append(report)
        return reports

    def _check_version(
        self, info: VersionInfo, judge: JudgeReport, version: str | None, good: set[tuple[str, str]]
    ) -> None:
        """A hosted judge can change from one answer to the next. Its check does not count for
        the new version."""
        if version is None or (judge.grader_id, version) in good:
            return
        config = next(it for it in info.graders if it.id == judge.grader_id)
        report = self._judges.report(info.test_set.id, config, version=version)
        if report.status is not JudgeStatus.VALID:
            raise AnswersNotGradedError(
                f"The judge “{judge.grader_name}” has another version now ({version}), and nobody "
                "has compared that one with people.",
                next_step="Compare the judge again. The labels stay.",
            )
        good.add((judge.grader_id, version))
