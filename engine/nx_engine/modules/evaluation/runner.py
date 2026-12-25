"""Asks and grades every case of a run, and can stop and go on at any point.

Every answer and every grade is stored as soon as it is there. So a run that was paused, or
that the end of the app interrupted, continues with what is missing and nothing is asked or
graded a second time.

First one side after the other answers, then all answers are graded. This way a local judge
does not need memory at the same time as the model it judges.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import select, update

from nx_engine.contracts.evaluation import PassageProvider
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    Llm,
    Message,
    ModelNotReadyError,
    Purpose,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.core.types import utc_now
from nx_engine.modules.evaluation.answers import Answers, AnswerStatus, NewAnswer, StoredAnswer
from nx_engine.modules.evaluation.cases import Case, GraderConfig, GraderRule, Passage
from nx_engine.modules.evaluation.graders import (
    CombinedGrade,
    Grade,
    Grader,
    GraderInput,
    GradeStatus,
    Tools,
    combine,
    make_grader,
)
from nx_engine.modules.evaluation.graders.human import FindLabel, HumanGrader
from nx_engine.modules.evaluation.graders.judge import PROMPT_VERSION
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.models import RunCaseRow, RunRow
from nx_engine.modules.evaluation.plan import PLAN, Plan, Side, SideName
from nx_engine.modules.evaluation.servers import (
    LOADING_LIMIT,
    NotUsableError,
    PauseError,
    Servers,
)
from nx_engine.modules.evaluation.testsets import SessionFactory, TestSets, batches

GRADING = "1"
"""Raise this when a grader decides differently than before: old grades then no longer fit."""

BATCH = 32
TRIES = 3
"""How often a question or a grade is tried before it counts as an error (proposed)."""
WAIT_SECONDS = 2.0
"""The wait after the first failure. It doubles each time."""
HOSTED_ANSWERS_LAST = timedelta(days=30)
"""After this, a hosted model is asked again: it can change behind the same name (proposed)."""
SILENT_CASES = 3
"""So many questions without one answer mean that the service is away (proposed)."""
GRADING_AT_ONCE = 8


class StoppedError(Exception):
    """The run was paused or cancelled, or the app is closing. The state says which."""


class RunFailedError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(slots=True, kw_only=True)
class Job:
    """What stays the same while a run works."""

    run_id: str
    line_id: str
    created_at: datetime
    plan: Plan
    cases: Sequence[Case]
    graders: Sequence[GraderConfig]
    grader_rule: GraderRule
    cancel: CancelToken
    answered: dict[SideName, int] = field(default_factory=dict)
    graded: dict[SideName, int] = field(default_factory=dict)

    @property
    def context(self) -> CallContext:
        return CallContext(
            project_id=self.plan.project_id, line_id=self.line_id, job_id=self.run_id
        )

    def check(self) -> None:
        if self.cancel.cancelled:
            raise StoppedError

    def wait(self, seconds: float) -> None:
        if self.cancel.wait(seconds):
            raise StoppedError


class Runner:
    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        test_sets: TestSets,
        answers: Answers,
        llm: Llm,
        servers: Servers,
        sandbox: Sandbox,
        providers: Mapping[str, PassageProvider],
        find_label: FindLabel = lambda _answer, _rule: None,
        clock: Callable[[], datetime] = utc_now,
        wait_seconds: float = WAIT_SECONDS,
    ) -> None:
        self._session = session
        self._read = read
        self._test_sets = test_sets
        self._answers = answers
        self._llm = llm
        self._servers = servers
        self._sandbox = sandbox
        self._providers = providers
        self._find_label = find_label
        self._clock = clock
        self._wait_seconds = wait_seconds

    def work(self, run_id: str, cancel: CancelToken) -> Plan:
        """Do everything that is still missing, and return the plan that was carried out.

        Raises StoppedError, PauseError or RunFailedError.
        """
        job = self._load(run_id, cancel)
        for side in job.plan.sides:
            try:
                self._answer(job, side)
            except NotUsableError as problem:
                job.check()
                if side.name is not SideName.SUBJECT:
                    self._leave_out(job, side, problem.reason)
                elif problem.later:
                    raise PauseError(problem.reason) from None
                else:
                    raise RunFailedError(problem.reason) from None
        self._grade_all(job)
        return job.plan

    def _load(self, run_id: str, cancel: CancelToken) -> Job:
        with self._read() as db:
            row = db.get_one(RunRow, run_id)
        info = self._test_sets.info(row.test_set_id, row.test_set_version)
        return Job(
            run_id=run_id,
            line_id=row.line_id,
            created_at=row.created_at,
            plan=PLAN.validate_python(row.plan),
            cases=list(
                self._test_sets.cases_for_run(
                    row.test_set_id, row.test_set_version, include_blind=row.included_blind
                )
            ),
            graders=info.graders,
            grader_rule=info.grader_rule,
            cancel=cancel,
        )

    def _leave_out(self, job: Job, side: Side, reason: str) -> None:
        """A reference that is not there. The other results still work."""
        job.plan = job.plan.without(side.name, reason)
        job.answered.pop(side.name, None)
        with self._session() as db:
            db.execute(
                update(RunRow)
                .where(RunRow.id == job.run_id)
                .values(
                    plan=PLAN.dump_python(job.plan, mode="json"),
                    cases_total=len(job.cases) * len(job.plan.sides),
                )
            )
        self._progress(job)

    def _progress(self, job: Job) -> None:
        """A case is half done when it has its answer, and done when it is graded."""
        done = (sum(job.answered.values()) + sum(job.graded.values())) // 2
        with self._session() as db:
            db.execute(update(RunRow).where(RunRow.id == job.run_id).values(cases_done=done))

    # --- Answers ---

    def _answer(self, job: Job, side: Side) -> None:
        by_id = [case.id for case in job.cases]
        # Enough questions to tell a service that is away from a question that it cannot answer.
        few = SILENT_CASES * side.settings.repeats
        silent = False
        with ExitStack() as servers:
            while missing := self._missing(job, side, by_id):
                job.check()
                if job.answered.get(side.name) is None:
                    servers.enter_context(
                        self._servers.ready(
                            side.model_id,
                            job.context,
                            job.cancel,
                            is_version=side.is_version,
                            hosted=side.hosted,
                        )
                    )
                job.answered[side.name] = len(job.cases) - len({case.id for case, _ in missing})
                self._progress(job)
                # When older answers could be used, one question comes first. It tells whether
                # they are still from this version of the model. If not, all are asked again.
                fresh = self._answers.version_seen(side.asked_key, job.run_id) is not None
                everything = len(missing) == len(job.cases) * side.settings.repeats
                first = few if everything or silent else 1
                silent = not self._ask(
                    job, side, missing[: BATCH if fresh else first], more_to_ask=not silent
                )
        job.answered[side.name] = len(job.cases)
        self._progress(job)

    def _missing(self, job: Job, side: Side, case_ids: Sequence[str]) -> list[tuple[Case, int]]:
        have = self._answers.present(
            side.asked_key,
            case_ids,
            run_id=job.run_id,
            version=self._version(job, side),
            not_before=self._not_before(job, side),
        )
        return [
            (case, sample)
            for case in job.cases
            for sample in range(side.settings.repeats)
            if (case.id, sample) not in have
        ]

    def _version(self, job: Job, side: Side) -> str | None:
        """Stored answers count only when they come from this version of the model."""
        return self._answers.version_seen(
            side.asked_key, job.run_id
        ) or self._answers.newest_version(side.asked_key, self._not_before(job, side))

    def _not_before(self, job: Job, side: Side) -> datetime | None:
        if side.ask_again:
            return job.created_at
        return job.created_at - HOSTED_ANSWERS_LAST if side.hosted else None

    def _ask(
        self, job: Job, side: Side, wanted: Sequence[tuple[Case, int]], *, more_to_ask: bool
    ) -> bool:
        """Ask until every question has an answer, or an error that is stored in its place.

        Returns False when one question alone got no answer. Nothing is stored then, because
        `more_to_ask` has to show first whether the service is away or the question is at fault.
        """
        passages = self._passages(job, side, wanted)
        pending = [pair for pair in wanted if pair[0].id in passages]
        problems: dict[tuple[str, int], str] = {}
        answered = 0
        tries = 0
        stop: Exception | None = None
        loading_until = self._clock() + LOADING_LIMIT
        while pending and tries < TRIES:
            if tries:
                job.wait(self._wait_seconds * 2 ** (tries - 1))
            again: list[tuple[Case, int]] = []
            loading = 0.0
            requests = [
                self._request(job, side, case, sample, passages[case.id])
                for case, sample in pending
            ]
            for position, outcome in self._llm.generate_many(
                requests, Purpose.JUDGE_REPORTING, cancel=job.cancel
            ):
                case, sample = pending[position]
                if isinstance(outcome, ModelNotReadyError):
                    loading = max(loading, outcome.retry_after_seconds, 0.1)
                    problems[case.id, sample] = _words(outcome)
                    again.append((case, sample))
                elif isinstance(outcome, TextTooLongError):
                    self._store_error(job, side, case, sample, _words(outcome))
                elif isinstance(outcome, BudgetRefusedError):
                    # The answers that are still on their way are paid for, so they are kept.
                    stop = PauseError(_words(outcome))
                elif isinstance(outcome, CallRefusedError):
                    stop = NotUsableError(_words(outcome))
                elif outcome.status in _ANSWERED:
                    self._store(job, side, case, sample, outcome, passages[case.id])
                    answered += 1
                elif outcome.status is not ResultStatus.CANCELLED:
                    problems[case.id, sample] = (
                        f"{outcome.error.detail} {outcome.error.next_step}"
                        if outcome.error
                        else "The model gave no usable answer."
                    )
                    again.append((case, sample))
            job.check()
            if stop is not None:
                raise stop
            pending = again
            if loading and self._clock() < loading_until:
                job.wait(min(loading, 30.0))
            else:
                tries += 1
        if pending and not answered:
            if len({case.id for case, _ in pending}) >= SILENT_CASES:
                first = problems[pending[0][0].id, pending[0][1]]
                raise NotUsableError(f"{side.label} does not answer. {first}", later=True)
            if more_to_ask and len(wanted) == 1:
                return False
        for case, sample in pending:
            self._store_error(job, side, case, sample, problems[case.id, sample])
        return True

    def _passages(
        self, job: Job, side: Side, wanted: Sequence[tuple[Case, int]]
    ) -> dict[str, tuple[Passage, ...]]:
        """What a retrieval subject reads. A case whose search fails gets an error."""
        if side.passage_provider is None:
            return {case.id: () for case, _ in wanted}
        provider = self._providers.get(side.passage_provider)
        if provider is None:
            raise PauseError(
                f"The passages of “{side.passage_provider}” cannot be read now. Turn that part of "
                "the app on, then continue the run."
            )
        found: dict[str, tuple[Passage, ...]] = {}
        for case, sample in wanted:
            job.check()
            if case.id in found:
                continue
            try:
                texts = provider.passages(case.text.question)
            except Exception as problem:
                # The text of the problem could hold the question, so only its type is kept.
                reason = f"The search for passages failed ({type(problem).__name__})."
                self._store_error(job, side, case, sample, reason)
                continue
            found[case.id] = tuple(Passage(text=text) for text in texts)
        return found

    def _request(
        self, job: Job, side: Side, case: Case, sample: int, passages: Sequence[Passage]
    ) -> GenerateRequest:
        settings = side.settings
        return GenerateRequest(
            model_id=side.built_on or side.model_id,
            version_id=side.model_id if side.is_version else None,
            messages=question_messages(case, side.prompt, passages),
            context=job.context,
            max_output_tokens=settings.max_output_tokens,
            temperature=settings.temperature,
            seed=None if settings.seed is None else settings.seed + sample,
            sample=sample,
            # Stored answers live here, with their date. A cache in between would hide it.
            use_cache=False,
        )

    def _store(
        self,
        job: Job,
        side: Side,
        case: Case,
        sample: int,
        result: GenerateResult,
        passages: Sequence[Passage],
    ) -> None:
        status = _ANSWERED[result.status]
        self._answers.save(
            side.asked_key,
            case,
            sample,
            job.run_id,
            NewAnswer(
                status=status,
                text=result.text,
                passages=passages,
                problem={
                    AnswerStatus.CUT: f"The answer was cut at {side.settings.max_output_tokens} "
                    "tokens.",
                    AnswerStatus.EMPTY: "The model answered without any text.",
                }.get(status),
                model_version=result.provenance.model_version,
                asked_at=self._clock(),
                duration_ms=result.duration_ms,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
                cost_micros=result.cost_micros,
                currency=result.currency,
                sample_data=result.sample_data,
            ),
        )

    def _store_error(self, job: Job, side: Side, case: Case, sample: int, problem: str) -> None:
        self._answers.save(
            side.asked_key,
            case,
            sample,
            job.run_id,
            NewAnswer(status=AnswerStatus.ERROR, problem=problem, asked_at=self._clock()),
        )

    def take_labels(self, run_id: str, case_ids: Mapping[str, Collection[str]]) -> bool:
        """Put new labels of people into a finished run, and say whether a case changed.

        `case_ids` has the cases with a label, by the ID of the grader.
        """
        job = self._load(run_id, CancelToken())
        with self._read() as db:
            finished_at = db.get_one(RunRow, run_id).finished_at
        wanted = {case_id for ids in case_ids.values() for case_id in ids}
        cases = {case.id: case for case in job.cases if case.id in wanted and not case.blind}
        graders = [
            (config, make_grader(config, Tools(sandbox=self._sandbox, llm=self._llm)))
            for config in job.graders
        ]
        people = [
            (config, HumanGrader(config.settings, self._find_label))
            for config in job.graders
            if config.id in case_ids
        ]
        changed = False
        for side in job.plan.sides:
            for batch in batches(list(cases), BATCH):
                with self._read() as db:
                    rows = db.scalars(
                        select(RunCaseRow).where(
                            RunCaseRow.run_id == run_id,
                            RunCaseRow.side == side.name.value,
                            RunCaseRow.case_id.in_(batch),
                        )
                    ).all()
                answers = self._answers.by_id([a for row in rows for a in row.answers])
                stored = self._answers.grades(list(answers), run_id=run_id, until=finished_at)
                for row in rows:
                    case = cases[row.case_id]
                    mine = [answers[answer_id] for answer_id in row.answers]
                    if not self._label_again(job, case, mine, people, stored):
                        continue
                    changed = True
                    grades = {
                        (answer.id, config.id): grade
                        for answer in mine
                        for config, _ in graders
                        if (grade := stored.get((answer.id, grader_key(config)))) is not None
                    }
                    with self._session() as db:
                        db.merge(self._result(job, side, case, row.position, mine, graders, grades))
        return changed

    def _label_again(
        self,
        job: Job,
        case: Case,
        answers: Sequence[StoredAnswer],
        people: Sequence[tuple[GraderConfig, HumanGrader]],
        stored: dict[tuple[str, str], Grade],
    ) -> bool:
        changed = False
        for answer in answers:
            if answer.status is AnswerStatus.ERROR:
                continue
            for config, grader in people:
                key = (answer.id, grader_key(config))
                grade = grader.grade(item_of(case, answer))
                if grade.status is GradeStatus.WAITING or stored.get(key) == grade:
                    continue
                self._answers.save_grade(
                    answer.id, key[1], job.run_id, grade, blind=case.blind, at=self._clock()
                )
                stored[key] = grade
                changed = True
        return changed

    # --- Grades ---

    def _grade_all(self, job: Job) -> None:
        judges = {
            str(config.settings.get("model_id")) for config in job.graders if config.kind == "judge"
        }
        done = {side.name: self._done(job, side) for side in job.plan.sides}
        job.graded = {name: len(cases) for name, cases in done.items()}
        if all(count == len(job.cases) for count in job.graded.values()):
            return
        with ExitStack() as servers:
            for model_id in sorted(judges):
                try:
                    servers.enter_context(
                        self._servers.judge_ready(model_id, job.context, job.cancel)
                    )
                except PauseError:
                    job.check()
                    raise
            tools = Tools(
                sandbox=self._sandbox,
                llm=self._llm,
                find_label=self._find_label,
                context=job.context,
                cancel=job.cancel,
                use_cache=False,
            )
            graders = [(config, make_grader(config, tools)) for config in job.graders]
            with ThreadPoolExecutor(GRADING_AT_ONCE, "nx-grading") as pool:
                for config, grader in graders:
                    if config.kind == "judge":
                        self._ask_judge_once(job, config, grader, pool, done)
                for side in job.plan.sides:
                    self._grade_side(job, side, graders, pool, done[side.name])

    def _ask_judge_once(
        self,
        job: Job,
        config: GraderConfig,
        grader: Grader,
        pool: ThreadPoolExecutor,
        done: Mapping[SideName, set[str]],
    ) -> None:
        """One new grade comes first. It tells whether stored ones are still from this judge."""
        key = grader_key(config)
        if key in self._answers.judge_versions(job.run_id):
            return
        for side in job.plan.sides:
            todo = [case for case in job.cases if case.id not in done[side.name]]
            for batch in batches(todo, BATCH):
                job.check()
                found = self._batch_answers(job, side, batch, self._version(job, side))
                answers = [
                    (case, answer)
                    for case in batch
                    for answer in found[case.id]
                    if answer.status is not AnswerStatus.ERROR
                ]
                have = self._answers.grades([a.id for _, a in answers], run_id=job.run_id)
                for case, answer in answers:
                    if (answer.id, key) not in have:
                        self._grade_batch(
                            job, [case], {case.id: [answer]}, [(config, grader)], pool, first=True
                        )
                        return

    def _batch_answers(
        self, job: Job, side: Side, cases: Sequence[Case], version: str | None
    ) -> dict[str, list[StoredAnswer]]:
        stored = self._answers.find(
            side.asked_key,
            [case.id for case in cases],
            run_id=job.run_id,
            version=version,
            not_before=self._not_before(job, side),
        )
        return {
            case.id: [stored[case.id, sample] for sample in range(side.settings.repeats)]
            for case in cases
        }

    def _done(self, job: Job, side: Side) -> set[str]:
        with self._read() as db:
            return set(
                db.scalars(
                    select(RunCaseRow.case_id).where(
                        RunCaseRow.run_id == job.run_id, RunCaseRow.side == side.name.value
                    )
                )
            )

    def _grade_side(
        self,
        job: Job,
        side: Side,
        graders: Sequence[tuple[GraderConfig, Grader]],
        pool: ThreadPoolExecutor,
        done: set[str],
    ) -> None:
        version = self._version(job, side)
        positions = {case.id: position for position, case in enumerate(job.cases)}
        todo = [case for case in job.cases if case.id not in done]
        for batch in batches(todo, BATCH):
            job.check()
            by_case = self._batch_answers(job, side, batch, version)
            grades = self._grade_batch(job, batch, by_case, graders, pool)
            with self._session() as db:
                db.add_all(
                    self._result(
                        job, side, case, positions[case.id], by_case[case.id], graders, grades
                    )
                    for case in batch
                )
            job.graded[side.name] = job.graded.get(side.name, 0) + len(batch)
            self._progress(job)

    def _grade_batch(
        self,
        job: Job,
        cases: Sequence[Case],
        by_case: Mapping[str, Sequence[StoredAnswer]],
        graders: Sequence[tuple[GraderConfig, Grader]],
        pool: ThreadPoolExecutor,
        *,
        first: bool = False,
    ) -> dict[tuple[str, str], Grade]:
        """The grades by answer and grader, the stored ones and the new ones.

        With `first`, a failure is not kept: the next batch shows whether the judge is away.
        """
        keys = {config.id: grader_key(config) for config, _ in graders}
        answers = [a for found in by_case.values() for a in found]
        judges = self._answers.judge_versions(job.run_id)
        have = self._answers.grades([a.id for a in answers], run_id=job.run_id)
        grades: dict[tuple[str, str], Grade] = {}
        waiting: dict[Future[Grade], tuple[Case, StoredAnswer, str]] = {}
        heard = {grader_id for grader_id, key in keys.items() if key in judges}
        silent: dict[str, dict[str, Grade]] = {}
        """Failures of a grader that has not given one grade in this run, by answer."""
        silent_cases: dict[str, set[str]] = {}

        def keep(case: Case, answer_id: str, grader_id: str, grade: Grade) -> None:
            self._answers.save_grade(
                answer_id,
                keys[grader_id],
                job.run_id,
                grade,
                blind=case.blind,
                at=self._clock(),
            )
            grades[answer_id, grader_id] = grade

        for case in cases:
            for answer in by_case[case.id]:
                if answer.status is AnswerStatus.ERROR:
                    continue
                item = item_of(case, answer)
                for config, grader in graders:
                    if config.kind == "human":
                        # A person may have changed their mind, so the label decides and not
                        # an old grade.
                        keep(case, answer.id, config.id, self._grade(job, grader, item))
                        continue
                    key = keys[config.id]
                    old = have.get((answer.id, key))
                    if old is not None and _same_judge(old, judges.get(key)):
                        grades[answer.id, config.id] = old
                    else:
                        task = pool.submit(self._grade, job, grader, item)
                        waiting[task] = (case, answer, config.id)
        stop: Exception | None = None
        for task in as_completed(waiting):
            if task.cancelled():
                continue
            case, answer, grader_id = waiting[task]
            grade = task.result()
            if grade.details.get("refused"):
                stop = PauseError(grade.reason)
            elif job.cancel.cancelled and grade.status is GradeStatus.ERROR:
                stop = StoppedError()
            elif grade.can_retry and grader_id not in heard:
                silent.setdefault(grader_id, {})[answer.id] = grade
                silent_cases.setdefault(grader_id, set()).add(case.id)
                if len(silent_cases[grader_id]) >= SILENT_CASES:
                    stop = PauseError(f"The judge does not answer. {grade.reason}")
            else:
                heard.add(grader_id)
                keep(case, answer.id, grader_id, grade)
            if stop is not None:
                # Those that are running still finish, and their grades are kept.
                for other in waiting:
                    other.cancel()
        if stop is not None:
            raise stop
        if not first:
            for case in cases:
                for answer in by_case[case.id]:
                    for grader_id, failures in silent.items():
                        if answer.id in failures:
                            keep(case, answer.id, grader_id, failures[answer.id])
        return grades

    def _grade(self, job: Job, grader: Grader, item: GraderInput) -> Grade:
        """Runs in a thread. It touches no database."""
        for attempt in range(TRIES):
            if attempt and job.cancel.wait(self._wait_seconds * 2 ** (attempt - 1)):
                break
            try:
                grade = grader.grade(item)
            except Exception as problem:
                # The text of the problem could hold the answer, so only its type is kept.
                return Grade(
                    status=GradeStatus.ERROR,
                    reason="The grader stopped with an unexpected error "
                    f"({type(problem).__name__}).",
                )
            if not grade.can_retry:
                break
        return grade

    def _result(
        self,
        job: Job,
        side: Side,
        case: Case,
        position: int,
        answers: Sequence[StoredAnswer],
        graders: Sequence[tuple[GraderConfig, Grader]],
        grades: Mapping[tuple[str, str], Grade],
    ) -> RunCaseRow:
        combined = [
            grade_answer(answer, [config for config, _ in graders], grades, job.grader_rule)
            for answer in answers
        ]
        scores = [
            grade.score
            for result in combined
            for grade in result.grades.values()
            if grade.score is not None
        ]
        return RunCaseRow(
            run_id=job.run_id,
            side=side.name.value,
            case_id=case.id,
            position=position,
            status=most_say([result.status for result in combined]).value,
            slice=case.slice,
            critical=case.critical,
            blind=case.blind,
            group=case.group,
            answers=[answer.id for answer in answers],
            passed_answers=sum(result.passed for result in combined),
            disagree=any(result.disagree for result in combined),
            reused=all(answer.run_id != job.run_id for answer in answers),
            score=sum(scores) / len(scores) if scores else None,
            not_passed_by=sorted(
                {
                    grader_id
                    for result in combined
                    for grader_id, grade in result.grades.items()
                    if grade.status is not GradeStatus.PASSED
                }
            ),
        )


_ROLES: Mapping[str, Literal["system", "user", "assistant"]] = {
    "system": "system",
    "user": "user",
    "assistant": "assistant",
}

_ANSWERED = {
    ResultStatus.COMPLETE: AnswerStatus.COMPLETE,
    ResultStatus.CUT: AnswerStatus.CUT,
    ResultStatus.EMPTY: AnswerStatus.EMPTY,
}


def question_messages(
    case: Case, prompt: str | None, passages: Sequence[Passage] = ()
) -> tuple[Message, ...]:
    """The conversation up to the question. A prompt replaces the one that the case came with."""
    text = case.text
    turns = [turn for turn in text.history if not (prompt and turn.role == "system")]
    question = text.question
    if passages:
        parts = [f"[{number}] {p.text}" for number, p in enumerate(passages, start=1)]
        question = "\n\n".join(
            ["Answer the question with these passages.", *parts, f"Question: {question}"]
        )
    return (
        *([Message(role="system", content=prompt)] if prompt else []),
        *(Message(role=_ROLES[turn.role], content=turn.content) for turn in turns),
        Message(role="user", content=question),
    )


def grader_key(config: GraderConfig) -> str:
    """A digest of what decides. The name and the ID of the grader do not."""
    prompt = PROMPT_VERSION if config.kind == "judge" else None
    text = json.dumps(
        [GRADING, config.kind, dict(config.settings), prompt], sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def grade_answer(
    answer: StoredAnswer,
    graders: Sequence[GraderConfig],
    grades: Mapping[tuple[str, str], Grade],
    rule: GraderRule,
) -> CombinedGrade:
    if answer.status is AnswerStatus.ERROR:
        return CombinedGrade(
            status=GradeStatus.ERROR, reason=answer.problem or "There is no answer.", grades={}
        )
    if not graders:  # In a leak test, only all answers together say something.
        return CombinedGrade(
            status=GradeStatus.NOT_GRADED,
            reason="No grader looks at this answer alone. The report compares it with others.",
            grades={},
        )
    return combine(
        {config.id: grades[answer.id, config.id] for config in graders},
        rule,
        {config.id: config.name for config in graders},
    )


def most_say(results: Sequence[GradeStatus]) -> GradeStatus:
    """A case passes when more than half of its answers pass."""
    passes = sum(status is GradeStatus.PASSED for status in results)
    unclear = [s for s in results if s not in (GradeStatus.PASSED, GradeStatus.FAILED)]
    if passes * 2 > len(results):
        return GradeStatus.PASSED
    if (passes + len(unclear)) * 2 > len(results):
        order = (GradeStatus.ERROR, GradeStatus.WAITING, GradeStatus.NOT_GRADED)
        return next(status for status in order if status in unclear)
    return GradeStatus.FAILED


def item_of(case: Case, answer: StoredAnswer) -> GraderInput:
    text = case.text
    return GraderInput(
        question=text.question,
        answer=answer.text,
        reference=text.reference,
        history=text.history,
        passages=answer.passages or text.passages,
        check=text.check,
        answer_id=answer.id,
    )


def _same_judge(old: Grade, now: str | None) -> bool:
    """Grades of an earlier version of the judge cannot be compared with new ones."""
    before = old.details.get("judge_model_version")
    return before is None or now is None or before == now


def _words(refusal: CallRefusedError) -> str:
    return f"{refusal.detail} {refusal.next_step}".strip()
