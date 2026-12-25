"""Starts, follows, pauses and finishes the runs (EVL-4).

The state in the database decides, and not the thread that works. A pause or a cancel
changes the state first and then tells the thread, so the last word is always the user's.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import traceback
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from nx_engine.contracts.evaluation import (
    RUN_FINISHED_TOPIC,
    BlindState,
    EvaluationError,
    EvaluationRun,
    Interval,
    PassageProvider,
    RunNotFoundError,
    RunState,
    Subject,
    SubjectKind,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.projects import (
    LineEvent,
    ModelLine,
    Outcome,
    Projects,
    ProjectsError,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.security import Audit, AuditCategory, AuditResult
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.evaluation import general, results, safety
from nx_engine.modules.evaluation.answers import Answers
from nx_engine.modules.evaluation.general import GeneralReport
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.graders.general import OTHER_FORM
from nx_engine.modules.evaluation.labels import Labels, rule_of
from nx_engine.modules.evaluation.languages import languages_of
from nx_engine.modules.evaluation.models import (
    Base,
    LineSettingsRow,
    RunCaseRow,
    RunRow,
    TestSetRow,
)
from nx_engine.modules.evaluation.plan import PLAN, LineSettings, Plan, Planner, SideName
from nx_engine.modules.evaluation.runner import (
    RunFailedError,
    Runner,
    StoppedError,
    grader_key,
)
from nx_engine.modules.evaluation.safety import Pairs, SafetyReport
from nx_engine.modules.evaluation.servers import PauseError
from nx_engine.modules.evaluation.testsets import (
    CasesNotValidError,
    SessionFactory,
    TestSets,
    VersionInfo,
    one_line,
)

_log = logging.getLogger(__name__)

RUN: TypeAdapter[EvaluationRun] = TypeAdapter(EvaluationRun)
SUBJECT: TypeAdapter[Subject] = TypeAdapter(Subject)
MEAN: TypeAdapter[tuple[float, Interval] | None] = TypeAdapter(tuple[float, Interval] | None)

UNFINISHED = (RunState.QUEUED, RunState.RUNNING, RunState.PAUSED)

PAUSED_WITH_ITS_JOB = "It was paused in the list of jobs, or because the app closed."
"""A run with this reason goes on with its job. One that was paused on its own page does not."""

type Publish = Callable[[str, Mapping[str, object]], None]


class RunStateError(EvaluationError):
    code = "evaluation.run_state"
    status = 409
    next_step = "Load the run again and look at its state."


class RunNotFinishedError(EvaluationError):
    code = "evaluation.run_not_finished"
    status = 409
    next_step = "Wait until the run has finished. The numbers would change until then."


@dataclass(frozen=True, slots=True, kw_only=True)
class _Ready:
    """A run that could start now. Nothing is stored yet."""

    run_id: str
    project_line: ModelLine
    info: VersionInfo
    subject: Subject
    plan: Plan
    blind: bool
    cases: int


class Runs:
    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        test_sets: TestSets,
        answers: Answers,
        planner: Planner,
        runner: Runner,
        registry: Registry,
        projects: Projects,
        labels: Labels,
        audit: Audit,
        providers: dict[str, PassageProvider],
        submit: Callable[[str], None],
        work_on: Callable[[str], None],
        measure_leaks: Callable[[str], None],
        publish: Publish = lambda _topic, _data: None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._read = read
        self._test_sets = test_sets
        self._answers = answers
        self._planner = planner
        self._runner = runner
        self._registry = registry
        self._projects = projects
        self._labels = labels
        self._audit = audit
        self._providers = providers
        self._submit = submit
        """Says that a run waits. Then `go_on` is called for it."""
        self._work_on = work_on
        """Calls `work` in a thread."""
        self._measure_leaks = measure_leaks
        """Reads the answers of a run with questions about its training data."""
        self._publish = publish
        self._clock = clock
        self._tokens: dict[str, CancelToken] = {}
        self._lock = threading.Lock()
        self._once = threading.Lock()
        """For `start_once`, so that two who ask together use up only one look at the blind part."""

    # --- Start ---

    def start(
        self,
        test_set_id: str,
        subject: Subject,
        *,
        test_set_version: int | None = None,
        include_blind: bool = False,
        ask_again: bool = False,
        trigger: str = "",
        idempotency_key: str | None = None,
        beside: Callable[[str], Base] | None = None,
    ) -> EvaluationRun:
        """`beside` makes a row that is saved together with the run, from the ID of the run."""
        if idempotency_key is not None and (known := self._by_key(idempotency_key)):
            return known
        ready = self._prepare(
            test_set_id, subject, version=test_set_version, include_blind=include_blind
        )
        return self._start(
            replace(ready, plan=ready.plan.asking_again()) if ask_again else ready,
            trigger=trigger,
            idempotency_key=idempotency_key,
            beside=beside,
        )

    def start_once(
        self, test_set_id: str, version_id: str, *, include_blind: bool, trigger: str
    ) -> EvaluationRun:
        """The run that already asks this, or a new one, also when two ask at the same moment.

        It is the same question when the cases, the models and their settings are the same. A run
        that failed or was cancelled is no answer, so another one starts then.
        """
        with self._once:
            return self._start_once(
                test_set_id, version_id, include_blind=include_blind, trigger=trigger
            )

    def _start_once(
        self, test_set_id: str, version_id: str, *, include_blind: bool, trigger: str
    ) -> EvaluationRun:
        ready = self._prepare(
            test_set_id, Subject.version(version_id), version=None, include_blind=include_blind
        )
        sides = sorted((side.name.value, side.asked_key) for side in ready.plan.sides)
        test_set = ready.info.test_set
        question = [version_id, test_set.id, test_set.version, ready.blind, sides]
        key = f"once:{hashlib.sha256(json.dumps(question).encode()).hexdigest()}:"
        with self._read() as db:
            rows = db.scalars(
                select(RunRow)
                .where(
                    RunRow.version_id == version_id,
                    RunRow.test_set_id == test_set.id,
                    RunRow.test_set_version == test_set.version,
                )
                .order_by(RunRow.id.desc())
            ).all()
        same = [
            row
            for row in rows
            # The plan of a run loses a model that could not answer, and the key does not.
            if (row.idempotency_key or "").startswith(key)
            or (
                row.included_blind >= ready.blind
                and sides
                == sorted(
                    (side.name.value, side.asked_key)
                    for side in PLAN.validate_python(row.plan).sides
                )
            )
        ]
        for row in same:
            if row.state not in (RunState.FAILED.value, RunState.CANCELLED.value):
                return self._run(row)
        return self._start(ready, trigger=trigger, idempotency_key=f"{key}{len(same)}")

    def _prepare(
        self, test_set_id: str, subject: Subject, *, version: int | None, include_blind: bool
    ) -> _Ready:
        test_set_version = version
        info = self._test_sets.info(test_set_id, test_set_version)
        test_set = info.test_set
        line = self._projects.require_writable(test_set.line_id)
        run_id = new_id()
        subject, plan = self._planner.plan(
            run_id=run_id,
            line_id=line.id,
            project_id=line.project_id,
            subject=subject,
            prompt=info.system_prompt,
            settings=self.line_settings(line.id),
            providers=self._providers,
            kind=test_set.kind,
        )
        blind = include_blind and test_set.blind_cases > 0
        cases = test_set.open_cases + (test_set.blind_cases if blind else 0)
        if cases == 0:
            raise CasesNotValidError(
                f"Version {test_set.version} of “{test_set.name}” has no case for this run.",
                ["Add open cases, or include the blind part."],
            )
        return _Ready(
            run_id=run_id,
            project_line=line,
            info=info,
            subject=subject,
            plan=plan,
            blind=blind,
            cases=cases,
        )

    def _start(
        self,
        ready: _Ready,
        *,
        trigger: str,
        idempotency_key: str | None,
        beside: Callable[[str], Base] | None = None,
    ) -> EvaluationRun:
        run_id, line, subject, plan = ready.run_id, ready.project_line, ready.subject, ready.plan
        test_set, blind, cases = ready.info.test_set, ready.blind, ready.cases
        counts = blind and test_set.blind_state is BlindState.BLIND
        if counts:
            self._test_sets.use_blind(
                test_set.id,
                test_set.version,
                run_id=run_id,
                reason=f"Run with {subject.label}" + (f", started by {trigger}" if trigger else ""),
            )
        row = RunRow(
            id=run_id,
            line_id=line.id,
            test_set_id=test_set.id,
            test_set_version=test_set.version,
            version_id=subject.version_id if subject.kind is SubjectKind.VERSION else None,
            subject=SUBJECT.dump_python(subject, mode="json"),
            state=RunState.QUEUED.value,
            included_blind=blind,
            trigger=trigger or "Local user",
            idempotency_key=idempotency_key,
            created_at=self._clock(),
            started_at=None,
            finished_at=None,
            cases_done=0,
            cases_total=cases * len(plan.sides),
            failure_reason=None,
            plan=PLAN.dump_python(plan, mode="json"),
            result=None,
        )
        try:
            with self._session() as db:
                db.add(row)
                db.flush()
                if beside is not None:
                    db.add(beside(run_id))
                facts: dict[str, str | int | bool | None] = {
                    "cases": cases,
                    "included_blind": blind,
                    "trigger": one_line(row.trigger),
                }
                self._record(db, "run_started", row, facts)
        except IntegrityError:
            # Somebody else used the same key at the same moment, so that run is the one.
            self._test_sets.release_blind_use(run_id)
            known = self._by_key(idempotency_key or "")
            if known is None:
                raise
            return known
        self._log(row, Outcome.STARTED, f"Evaluation of {subject.label} with “{test_set.name}”")
        self._submit(run_id)
        return self.get(run_id)

    def _by_key(self, key: str) -> EvaluationRun | None:
        with self._read() as db:
            row = db.scalar(select(RunRow).where(RunRow.idempotency_key == key))
        return None if row is None else self._run(row)

    # --- Reading ---

    def get(self, run_id: str) -> EvaluationRun:
        return self._run(self.row(run_id))

    def row(self, run_id: str) -> RunRow:
        with self._read() as db:
            row = db.get(RunRow, run_id)
        if row is None:
            raise RunNotFoundError(f"There is no evaluation run with the ID {run_id}.")
        return row

    def list(
        self,
        line_id: str,
        *,
        version_id: str | None = None,
        test_set_id: str | None = None,
        before: str | None = None,
        limit: int = 50,
        with_leak_tests: bool = True,
    ) -> list[EvaluationRun]:
        """The newest first. `before` is the ID of the last run that you have."""
        query = select(RunRow).where(RunRow.line_id == line_id)
        if not with_leak_tests:
            query = query.join(TestSetRow, TestSetRow.id == RunRow.test_set_id).where(
                TestSetRow.kind != TestSetKind.LEAKS.value
            )
        if version_id is not None:
            query = query.where(RunRow.version_id == version_id)
        if test_set_id is not None:
            query = query.where(RunRow.test_set_id == test_set_id)
        if before is not None:
            query = query.where(RunRow.id < before)
        with self._read() as db:
            rows = db.scalars(query.order_by(RunRow.id.desc()).limit(max(1, limit))).all()
        return [self._run(row) for row in rows]

    def mean_score(self, run_id: str) -> tuple[float, Interval] | None:
        """The average of the graders' own scores. A pass rate says something else."""
        result = self.row(run_id).result
        return None if result is None else MEAN.validate_python(result["mean_score"])

    def subject_cases(self, run_id: str) -> Sequence[results.RunCase]:
        """What the tested model did on every case, the blind ones too."""
        return [run_case(row) for row in self._subject_rows(run_id)]

    def subject_answers(self, run_id: str) -> Sequence[str]:
        return [answer for row in self._subject_rows(run_id) for answer in row.answers]

    def _subject_rows(self, run_id: str) -> Sequence[RunCaseRow]:
        with self._read() as db:
            return db.scalars(
                select(RunCaseRow)
                .where(RunCaseRow.run_id == run_id, RunCaseRow.side == SideName.SUBJECT.value)
                .order_by(RunCaseRow.position)
            ).all()

    def safety(self, run_id: str, floors: Mapping[str, float]) -> SafetyReport | None:
        """Only for a finished run with a safety set."""
        row = self.row(run_id)
        if row.result is None or self._kind(row) is not TestSetKind.SAFETY:
            return None
        pairs = {name: Pairs(**found) for name, found in row.result.get("pairs", {}).items()}
        return safety.report(self._run(row), pairs, floors)

    def general(
        self, run_id: str, *, limit: float, decides: TestSet | None
    ) -> GeneralReport | None:
        """Only for a finished run with a set of general skills. `decides` is the test set that
        decides about the line, because its cases show which language the users write in."""
        row = self.row(run_id)
        if row.result is None or self._kind(row) is not TestSetKind.GENERAL:
            return None
        return general.report(
            self._run(row),
            limit=limit,
            other_form=row.result.get("other_form", {}),
            line_languages=[]
            if decides is None
            else languages_of(self._test_sets.open_questions(decides.id, decides.version)),
            set_languages=languages_of(
                self._test_sets.open_questions(row.test_set_id, row.test_set_version),
                share=general.LANGUAGE_SHARE,
            ),
        )

    def _kind(self, row: RunRow) -> TestSetKind:
        return self._test_sets.get(row.test_set_id, row.test_set_version).kind

    def _run(self, row: RunRow) -> EvaluationRun:
        if row.result is not None:
            run = RUN.validate_python(row.result["run"])
            corrected = self._test_sets.info(row.test_set_id, row.test_set_version).corrected_cases
            if corrected:
                note = (
                    f"{corrected} {'case' if corrected == 1 else 'cases'} of this version turned "
                    "out to be wrong and got corrected in a later one. Run the evaluation again "
                    "with that version."
                )
                run = replace(run, warnings=(note, *run.warnings))
            return run
        return EvaluationRun(
            id=row.id,
            line_id=row.line_id,
            test_set_id=row.test_set_id,
            test_set_version=row.test_set_version,
            subject=SUBJECT.validate_python(row.subject),
            state=RunState(row.state),
            included_blind=row.included_blind,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
            cases_done=row.cases_done,
            cases_total=row.cases_total,
            failure_reason=row.failure_reason,
        )

    # --- Pause, go on, cancel ---

    def pause(self, run_id: str) -> EvaluationRun:
        """Everything that is answered and graded stays, so nothing is paid twice."""
        self._change(run_id, (RunState.QUEUED, RunState.RUNNING), RunState.PAUSED, "run_paused")
        self._stop_working(run_id)
        return self.get(run_id)

    def resume(self, run_id: str) -> EvaluationRun:
        self._projects.require_writable(self.row(run_id).line_id)
        self._change(run_id, (RunState.PAUSED,), RunState.QUEUED, "run_resumed")
        self._submit(run_id)
        return self.get(run_id)

    def go_on(self, run_id: str) -> None:
        """Its turn has come. A run that somebody paused on its page waits for that person."""
        row = self.row(run_id)
        if row.state == RunState.PAUSED and row.failure_reason == PAUSED_WITH_ITS_JOB:
            self._change(run_id, (RunState.PAUSED,), RunState.QUEUED, "run_resumed")
        elif RunState(row.state) not in (RunState.QUEUED, RunState.RUNNING):
            return
        self._work_on(run_id)

    def pause_with_its_job(self, run_id: str) -> None:
        with suppress(RunStateError):  # It has just ended, or somebody else was faster.
            self._change(
                run_id,
                (RunState.QUEUED, RunState.RUNNING),
                RunState.PAUSED,
                "run_paused",
                reason=PAUSED_WITH_ITS_JOB,
            )
            self._stop_working(run_id)

    def cancel(self, run_id: str) -> EvaluationRun:
        """A finished run stays as it is."""
        row = self.row(run_id)
        if RunState(row.state) not in UNFINISHED:
            return self._run(row)
        self._end(run_id, RunState.CANCELLED, "Someone cancelled this run.")
        self._stop_working(run_id)
        return self.get(run_id)

    def _change(
        self,
        run_id: str,
        before: Collection[RunState],
        after: RunState,
        verb: str,
        *,
        reason: str | None = None,
    ) -> None:
        row = self.row(run_id)
        with self._session() as db:
            if not _move(db, run_id, before, after, failure_reason=reason):
                raise RunStateError(f"This run is {RunState(row.state).value} now.")
            self._record(db, verb, row)

    def _stop_working(self, run_id: str) -> None:
        with self._lock:
            token = self._tokens.get(run_id)
        if token is not None:
            token.cancel()

    # --- Working ---

    def unfinished(self) -> Sequence[str]:
        """The runs that the end of the app interrupted, the oldest first."""
        states = (RunState.QUEUED.value, RunState.RUNNING.value)
        with self._read() as db:
            return db.scalars(
                select(RunRow.id).where(RunRow.state.in_(states)).order_by(RunRow.id)
            ).all()

    def work(self, run_id: str) -> None:
        """Do a run up to its end, or up to the point where somebody stops it."""
        token = CancelToken()
        with self._lock:
            self._tokens[run_id] = token
        try:
            with self._session() as db:
                started = func.coalesce(RunRow.started_at, self._clock())
                if not _move(
                    db,
                    run_id,
                    (RunState.QUEUED, RunState.RUNNING),
                    RunState.RUNNING,
                    started_at=started,
                    failure_reason=None,
                ):
                    return
            plan = self._runner.work(run_id, token)
            self._finish(run_id, plan)
        except StoppedError:
            # The state says why. When it still says "running", the app is closing, and the
            # run goes on with the next start.
            return
        except PauseError as problem:
            with self._session() as db:
                _move(
                    db,
                    run_id,
                    (RunState.RUNNING,),
                    RunState.PAUSED,
                    failure_reason=problem.reason,
                )
        except RunFailedError as problem:
            self._end(run_id, RunState.FAILED, problem.reason)
        except Exception as problem:
            # The message could hold the text of a case, so only the place is logged.
            where = "".join(traceback.format_tb(problem.__traceback__))
            _log.error("Run %s stopped with %s:\n%s", run_id, type(problem).__name__, where)
            self._end(
                run_id,
                RunState.FAILED,
                f"The run stopped with an unexpected error ({type(problem).__name__}). Start it "
                "again: it uses the answers that are there. If it stops again, look at the log.",
            )
        finally:
            with self._lock:
                self._tokens.pop(run_id, None)

    def stop_all(self) -> None:
        """The app is closing. The states stay, so that the runs go on with the next start."""
        with self._lock:
            tokens = list(self._tokens.values())
        for token in tokens:
            token.cancel()

    def _end(self, run_id: str, state: RunState, reason: str) -> None:
        """A run without a result. Nobody learned anything, so the blind look is given back."""
        with self._session() as db:
            # A run that was paused in the meantime does not fail behind the user's back.
            before = UNFINISHED if state is RunState.CANCELLED else (RunState.RUNNING,)
            if not _move(
                db, run_id, before, state, failure_reason=reason, finished_at=self._clock()
            ):
                return
            row = db.get_one(RunRow, run_id)
            verb = "run_cancelled" if state is RunState.CANCELLED else "run_failed"
            self._record(db, verb, row, result=AuditResult.FAILED)
        self._test_sets.release_blind_use(run_id)
        cancelled = state is RunState.CANCELLED
        self._log(
            row,
            Outcome.CANCELLED if cancelled else Outcome.FAILED,
            f"Evaluation of {row.subject['label']}",
            reason=reason,
        )
        self._announce(row)

    def _finish(self, run_id: str, plan: Plan) -> None:
        now = self._clock()
        row = self.row(run_id)
        if self._kind(row) is TestSetKind.LEAKS:
            try:
                self._measure_leaks(run_id)
            except EvaluationError as problem:
                raise RunFailedError(f"{problem.detail} {problem.next_step}") from None
        run, body = self._count(row, plan, finished_at=now)
        with self._session() as db:
            if not _move(
                db,
                run_id,
                (RunState.RUNNING,),
                RunState.SUCCEEDED,
                finished_at=now,
                cases_done=row.cases_total,
                result=body,
            ):
                raise StoppedError
            passed = run.score.passed if run.score else 0
            cases = run.score.cases if run.score else 0
            self._record(db, "run_finished", row, {"cases": cases, "passed": passed})
        self._tell_registry(row, run)
        result = f"{passed} of {cases} cases passed" if run.score else "finished, see the report"
        self._log(row, Outcome.SUCCEEDED, f"Evaluation of {run.subject.label}: {result}")
        self._announce(row, RunState.SUCCEEDED)

    def _tell_registry(self, row: RunRow, run: EvaluationRun) -> None:
        # The registry shows how good a version is. How safe it is stands in the gate.
        if row.version_id is not None and run.against_base is None:
            try:
                self._registry.add_scores(row.version_id, results.for_registry(run))
            except RegistryError as problem:
                _log.warning("The scores of run %s are not in the registry: %s", row.id, problem)

    def _count(
        self, row: RunRow, plan: Plan, *, finished_at: datetime
    ) -> tuple[EvaluationRun, dict[str, Any]]:
        """Everything that the graded cases say, and what of it is stored."""
        run_id = row.id
        info = self._test_sets.info(row.test_set_id, row.test_set_version)
        notes = _notes(info)
        if self._answers.judge_changed(run_id):
            notes.append(
                "The AI judge changed while the run used it. Run the evaluation again for a "
                "clean result."
            )
        sides = {side.name: self._side(run_id, plan, side.name) for side in plan.sides}
        run = results.finish(
            EvaluationRun(
                id=row.id,
                line_id=row.line_id,
                test_set_id=row.test_set_id,
                test_set_version=row.test_set_version,
                subject=SUBJECT.validate_python(row.subject),
                state=RunState.SUCCEEDED,
                included_blind=row.included_blind,
                created_at=row.created_at,
                started_at=row.started_at,
                finished_at=finished_at,
                cases_done=row.cases_total,
                cases_total=row.cases_total,
            ),
            plan,
            sides,
            blind_is_hidden=info.test_set.blind_state is BlindState.BLIND,
            notes=notes,
        )
        if info.test_set.kind is TestSetKind.LEAKS:
            # No answer is right or wrong here, so there is nothing to count.
            against = run.against_base and replace(run.against_base, reference_score=None)
            run = replace(run, score=None, slices=(), against_base=against)
        return run, {
            "run": RUN.dump_python(run, mode="json"),
            "mean_score": MEAN.dump_python(
                results.mean_score(sides[SideName.SUBJECT].cases), mode="json"
            ),
            "pairs": {
                name.value: asdict(pairs)
                for name, side in sides.items()
                if info.test_set.kind is TestSetKind.SAFETY
                and (pairs := safety.count_pairs(side.cases)) is not None
            },
            "other_form": {
                name.value: self._other_form(run_id, info, side)
                for name, side in sides.items()
                if info.test_set.kind is TestSetKind.GENERAL
            },
        }

    def _other_form(self, run_id: str, info: VersionInfo, side: results.SideResult) -> int:
        """How many answers are right without the form that the question asks for."""
        keys = {grader_key(grader) for grader in info.graders if grader.kind == "general"}
        grades = self._answers.grades([answer.id for answer in side.answers], run_id=run_id)
        return sum(
            key in keys and bool(grade.details.get(OTHER_FORM))
            for (_, key), grade in grades.items()
        )

    # --- Labels of people ---

    def label_changed(self, test_set_id: str, case_id: str, answer_id: str) -> Sequence[str]:
        """The finished runs with this answer. Their result needs `count_again`."""
        with self._session() as db:
            rows = db.execute(
                select(RunRow.id, RunCaseRow.answers)
                .join(RunCaseRow, RunCaseRow.run_id == RunRow.id)
                .where(
                    RunRow.test_set_id == test_set_id,
                    RunRow.state == RunState.SUCCEEDED.value,
                    RunCaseRow.case_id == case_id,
                )
            )
            found = sorted({row.id for row in rows if answer_id in row.answers})
            db.execute(update(RunRow).where(RunRow.id.in_(found)).values(to_count_again=True))
        return found

    def to_count_again(self) -> Sequence[str]:
        with self._read() as db:
            return db.scalars(select(RunRow.id).where(RunRow.to_count_again.is_(True))).all()

    def count_again(self, run_id: str) -> None:
        """Put the labels of people into the result of a finished run."""
        with self._session() as db:
            row = db.get(RunRow, run_id)
            if row is None or not row.to_count_again or row.finished_at is None:
                return
            # A label that comes from now on sets it again.
            row.to_count_again = False
        info = self._test_sets.info(row.test_set_id, row.test_set_version)
        cases = {
            grader.id: self._labels.cases_with_label(row.test_set_id, rule_of(grader))
            for grader in info.graders
            if grader.kind == "human"
        }
        if not cases or not self._runner.take_labels(run_id, cases):
            return
        run, body = self._count(row, PLAN.validate_python(row.plan), finished_at=row.finished_at)
        with self._session() as db:
            db.execute(update(RunRow).where(RunRow.id == run_id).values(result=body))
            score = run.score
            self._record(
                db,
                "run_counted_again",
                row,
                {"cases": score.cases if score else 0, "passed": score.passed if score else 0},
            )
        self._tell_registry(row, run)
        self._announce(row, RunState.SUCCEEDED)

    def _side(self, run_id: str, plan: Plan, name: SideName) -> results.SideResult:
        with self._read() as db:
            rows = db.scalars(
                select(RunCaseRow)
                .where(RunCaseRow.run_id == run_id, RunCaseRow.side == name.value)
                .order_by(RunCaseRow.position)
            ).all()
        return results.SideResult(
            side=next(side for side in plan.sides if side.name is name),
            cases=[run_case(row) for row in rows],
            answers=list(self._answers.facts([a for row in rows for a in row.answers])),
        )

    # --- The settings of a line ---

    def line_settings(self, line_id: str) -> LineSettings:
        with self._read() as db:
            row = db.get(LineSettingsRow, line_id)
        if row is None:
            return LineSettings(line_id=line_id)
        return LineSettings(
            line_id=line_id,
            frontier_model_id=row.frontier_model_id,
            frontier_prompt=row.frontier_prompt,
        )

    def set_line_settings(self, settings: LineSettings) -> LineSettings:
        """Runs that have started keep the reference they started with."""
        self._projects.require_writable(settings.line_id)
        with self._session() as db:
            db.merge(
                LineSettingsRow(
                    line_id=settings.line_id,
                    frontier_model_id=settings.frontier_model_id,
                    frontier_prompt=settings.frontier_prompt,
                    changed_at=self._clock(),
                )
            )
            self._audit.record(
                "evaluation.frontier_chosen",
                "model_line",
                settings.line_id,
                {"model_id": settings.frontier_model_id},
                category=AuditCategory.TEST,
                session=db,
            )
        return settings

    # --- Telling others ---

    def _record(
        self,
        db: object,
        verb: str,
        row: RunRow,
        more: Mapping[str, str | int | bool | None] | None = None,
        *,
        result: AuditResult = AuditResult.SUCCEEDED,
    ) -> None:
        self._audit.record(
            f"evaluation.{verb}",
            "evaluation_run",
            row.id,
            {
                "line_id": row.line_id,
                "test_set_id": row.test_set_id,
                "test_set_version": row.test_set_version,
                "version_id": row.version_id,
                **(more or {}),
            },
            category=AuditCategory.TEST,
            result=result,
            session=db,
        )

    def _log(
        self, row: RunRow, outcome: Outcome, summary: str, *, reason: str | None = None
    ) -> None:
        # A line can be deleted while its last run ends. Then nobody reads its log any more.
        with suppress(ProjectsError):
            self._projects.log(
                row.line_id,
                LineEvent(
                    stage=Stage.EVALUATE,
                    summary=summary,
                    trigger=Trigger(kind=TriggerKind.USER, name=row.trigger),
                    outcome=outcome,
                    run_id=row.id,
                    result_path=f"/evaluation/runs/{row.id}",
                    reason=reason,
                ),
            )

    def _announce(self, row: RunRow, state: RunState | None = None) -> None:
        self._publish(
            RUN_FINISHED_TOPIC,
            {
                "run_id": row.id,
                "test_set_id": row.test_set_id,
                "line_id": row.line_id,
                "state": (state or RunState(row.state)).value,
            },
        )


def run_case(row: RunCaseRow) -> results.RunCase:
    return results.RunCase(
        case_id=row.case_id,
        status=GradeStatus(row.status),
        slice=row.slice,
        critical=row.critical,
        blind=row.blind,
        group=row.group,
        score=row.score,
    )


def _move(
    db: Any, run_id: str, before: Collection[RunState], after: RunState, **values: object
) -> bool:
    """Change the state, but only from one of the states in `before`."""
    changed = db.execute(
        update(RunRow)
        .where(RunRow.id == run_id, RunRow.state.in_([state.value for state in before]))
        .values(state=after.value, **values)
        .execution_options(synchronize_session=False)
    )
    return bool(changed.rowcount == 1)


def _notes(info: VersionInfo) -> list[str]:
    notes = []
    if info.overlapping_cases:
        count = info.overlapping_cases
        notes.append(
            f"{count} {'case is' if count == 1 else 'cases are'} also in the training data of "
            "this model line, so the result may be too good."
        )
    if info.overlapping_cases is None:
        notes.append("Nobody has compared this test set with the training data yet.")
    return notes
