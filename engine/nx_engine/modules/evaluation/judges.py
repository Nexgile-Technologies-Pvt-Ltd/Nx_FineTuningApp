"""Whether an LLM judge can be trusted, measured against what people say (EVL-5).

A check belongs to one exact judge: the model, the version that its provider reports, the
prompt and the settings. When one of them changes, the labels stay and the judge has to go
through them again.

The numbers are counted from the labels and the judge's verdicts whenever somebody looks. So
a corrected label counts at once, and no stored result can be older than its labels.

Simple agreement is not enough: when nearly every answer is right, a judge that always says
"right" agrees with people almost always. So the wrong answers and the right ones are
measured apart. Two more measures show a judge that reacts to the form of an answer.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import traceback
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import TypeAdapter
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.evaluation import EvaluationError, Score
from nx_engine.contracts.llm import CallContext, CancelToken, Llm
from nx_engine.contracts.security import Audit, AuditCategory, AuditResult
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation import stats
from nx_engine.modules.evaluation.cases import GraderConfig
from nx_engine.modules.evaluation.graders import Grade, GraderInput, GradeStatus
from nx_engine.modules.evaluation.graders.judge import PROMPT_VERSION, JudgeGrader
from nx_engine.modules.evaluation.labels import Labels, LabelTask, rule_key, rule_of
from nx_engine.modules.evaluation.models import GradeRow, JudgeCheckRow, LabelRow, VerdictRow
from nx_engine.modules.evaluation.runner import GRADING_AT_ONCE, TRIES, StoppedError, item_of
from nx_engine.modules.evaluation.servers import PauseError, Servers
from nx_engine.modules.evaluation.testsets import SessionFactory, batches

_log = logging.getLogger(__name__)

FLOOR = 0.80
"""The share that a judge has to reach in each measure, shown with 95% confidence (proposed)."""
VERSION_CHANGES = 3
"""A judge that changes more often during one check cannot be checked (proposed)."""
HOSTED_FOR = timedelta(days=30)
"""How long the check of a hosted judge counts (proposed). A provider can change a model and
keep its name. A local judge is known by its digest, so its check has no end."""
MOST_MISTAKES = 50

_GRADER: TypeAdapter[GraderConfig] = TypeAdapter(GraderConfig)


class Form(StrEnum):
    """How the judge gets an answer."""

    AS_IS = "as_is"
    OTHER_ORDER = "other_order"
    """The answer first and the question last."""
    LONGER = "longer"
    """The same content three times. It is as right or as wrong as before."""


class JudgeStatus(StrEnum):
    VALID = "valid"
    NOT_ENOUGH = "not_enough"
    """There are too few labels to say anything."""
    FAILED = "failed"
    """There are enough labels, and they show that the judge is not good enough."""
    NOT_COMPARED = "not_compared"
    """There are labels, and this judge has never seen those answers."""
    CHANGED = "changed"
    """There was a check, and since then the judge has changed."""


class Measured(StrEnum):
    FINDS_WRONG = "finds_wrong"
    """Of the answers that people call wrong, those that the judge does not pass."""
    ACCEPTS_RIGHT = "accepts_right"
    """Of the answers that people call right, those that the judge passes."""
    KEEPS_ORDER = "keeps_order"
    """Of all answers, those with the same verdict when the order is turned around."""
    KEEPS_LENGTH = "keeps_length"
    """Of the answers that the judge does not pass, those that a longer text does not save."""


class JudgeCheckState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


UNFINISHED = (JudgeCheckState.QUEUED.value, JudgeCheckState.RUNNING.value)


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeMeasure:
    name: Measured
    verdict: stats.FloorVerdict
    score: Score
    """`passed` are the cases in which the judge did well."""
    floor: float
    at_least: float
    """With 95% confidence the true share is not lower."""
    missing: int | None
    """How many more cases of this kind are needed. None when more would not help."""


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeGroup:
    """The same counts for a part of the labels."""

    name: str
    labelled: int
    agreement: Score
    false_passes: int
    wrong: int
    """Answers that people call wrong. The false passes are among them."""
    false_fails: int
    right: int
    own_answers: bool = False
    """True when the judge itself gave these answers. Some judges prefer their own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeMistake:
    false_pass: bool
    """True when the judge passed an answer that a person calls wrong."""
    task: LabelTask
    judge_reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeCheckWork:
    """The comparison that runs now, or the last one."""

    id: str
    state: JudgeCheckState
    done: int
    total: int
    problem: str | None
    created_at: datetime
    ended_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeReport:
    grader_id: str
    grader_name: str
    model_id: str
    model_version: str | None
    """The version that this report is about. None before the judge gave a first result."""
    prompt_version: str
    status: JudgeStatus
    summary: str
    next_step: str | None
    labelled: int
    compared: int
    """The labelled answers that this exact judge has seen. Only they count below."""
    labels_missing: int | None
    """About how many more labels are needed. None when that cannot be said."""
    agreement: Score
    measures: Sequence[JudgeMeasure]
    by_slice: Sequence[JudgeGroup]
    by_model: Sequence[JudgeGroup]
    compared_at: datetime | None
    valid_until: datetime | None
    """None for a local judge: its check ends only when something changes."""
    work: JudgeCheckWork | None


class NotAJudgeError(EvaluationError):
    code = "evaluation.not_a_judge"
    next_step = "Choose a grader of the kind “AI judge”."


class NothingToCompareError(EvaluationError):
    code = "evaluation.nothing_to_compare"
    status = 409
    next_step = "Label some answers first."


@dataclass(frozen=True, slots=True, kw_only=True)
class _Pair:
    """One label next to what the judge says."""

    label: LabelRow
    group: str
    passed: Mapping[Form, bool]
    reason: str
    at: datetime

    @property
    def human(self) -> bool:
        return bool(self.label.passed)

    @property
    def judge(self) -> bool:
        return self.passed[Form.AS_IS]


@dataclass(slots=True, kw_only=True)
class _Job:
    check_id: str
    key: str
    judge: JudgeGrader
    labels: Sequence[LabelRow]
    items: Mapping[str, GraderInput]
    """By the ID of the label."""
    cancel: CancelToken
    pool: ThreadPoolExecutor

    def check(self) -> None:
        if self.cancel.cancelled:
            raise StoppedError


class _VersionChangedError(Exception):
    def __init__(self, version: str) -> None:
        super().__init__()
        self.version = version


class Judges:
    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        labels: Labels,
        servers: Servers,
        llm: Llm,
        audit: Audit,
        submit: Callable[[str], None],
        clock: Callable[[], datetime],
        wait_seconds: float,
    ) -> None:
        self._session = session
        self._read = read
        self._labels = labels
        self._servers = servers
        self._llm = llm
        self._audit = audit
        self._submit = submit
        self._clock = clock
        self._wait_seconds = wait_seconds
        self._tokens: dict[str, CancelToken] = {}
        self._lock = threading.Lock()

    # --- The result ---

    def report(
        self,
        test_set_id: str,
        config: GraderConfig,
        *,
        version: str | None = None,
        at: datetime | None = None,
    ) -> JudgeReport:
        """How good a judge is now. With `version` and `at`, how good it was in a run."""
        key = self.key(config)
        labels = self._labels.labelled(test_set_id, rule_of(config))
        asked = self._newest_version(key) if version is None else version
        pairs = self._pairs(labels, key, asked)
        compared = {pair.label.id for pair in pairs}
        gone = self._labels.cases_without_text(test_set_id)
        labels = [it for it in labels if it[0].id in compared or it[0].case_id not in gone]
        measures = _measures(pairs)
        missing = _labels_missing(measures, len(pairs))
        compared_at = max((pair.at for pair in pairs), default=None)
        model_id = str(config.settings.get("model_id", ""))
        valid_until = None
        if compared_at is not None and self._servers.is_hosted(model_id):
            valid_until = compared_at + HOSTED_FOR
        too_old = valid_until is not None and valid_until < (at or self._clock())
        if pairs and not too_old:
            verdicts = {measure.verdict for measure in measures}
            if stats.FloorVerdict.FAILED in verdicts:
                status = JudgeStatus.FAILED
            elif verdicts == {stats.FloorVerdict.PASSED}:
                status = JudgeStatus.VALID
            else:
                status = JudgeStatus.NOT_ENOUGH
        elif not labels:
            status = JudgeStatus.NOT_ENOUGH
        elif too_old or self._seen_before([label.id for label, _ in labels]):
            status = JudgeStatus.CHANGED
        else:
            status = JudgeStatus.NOT_COMPARED
        summary, next_step = _words(status, measures, missing, len(labels), len(pairs), too_old)
        return JudgeReport(
            grader_id=config.id,
            grader_name=config.name or config.kind,
            model_id=model_id,
            model_version=asked or None,
            prompt_version=PROMPT_VERSION,
            status=status,
            summary=summary,
            next_step=next_step,
            labelled=len(labels),
            compared=len(pairs),
            labels_missing=missing,
            agreement=_agreement(pairs),
            measures=measures,
            by_slice=_groups(pairs, lambda pair: pair.label.slice),
            by_model=_groups(pairs, lambda pair: pair.label.model_id, own=model_id),
            compared_at=compared_at,
            valid_until=valid_until,
            work=self._last_work(test_set_id, key),
        )

    def stamp(self, test_set_id: str, config: GraderConfig) -> list[str | int | None]:
        """Changes whenever `report` could say something else. It is quick to read."""
        key = self.key(config)
        labels = (LabelRow.test_set_id == test_set_id, LabelRow.rule == rule_key(rule_of(config)))
        with self._read() as db:
            labelled = db.execute(
                select(func.count(LabelRow.passed), func.max(LabelRow.labelled_at)).where(*labels)
            ).one()
            compared = db.execute(
                select(func.count(), func.max(VerdictRow.at))
                .join(LabelRow, LabelRow.id == VerdictRow.label_id)
                .where(VerdictRow.judge_key == key, *labels)
            ).one()
        return [key, labelled[0], str(labelled[1]), compared[0], str(compared[1])]

    def line_of(self, check_id: str) -> str | None:
        with self._read() as db:
            row = db.get(JudgeCheckRow, check_id)
        return row.line_id if row is not None else None

    def mistakes(self, test_set_id: str, config: GraderConfig) -> Sequence[JudgeMistake]:
        """Where the judge and people disagree. The false passes come first, because a wrong
        answer that counts as right is the dangerous mistake."""
        key = self.key(config)
        labels = self._labels.labelled(test_set_id, rule_of(config))
        pairs = self._pairs(labels, key, self._newest_version(key))
        gone = self._labels.cases_without_text(test_set_id)
        wrong = [
            pair for pair in pairs if pair.judge != pair.human and pair.label.case_id not in gone
        ]
        wrong.sort(key=lambda pair: not pair.judge)
        wrong = wrong[:MOST_MISTAKES]
        tasks = self._labels.get([pair.label.id for pair in wrong])
        return [
            JudgeMistake(false_pass=pair.judge, task=tasks[pair.label.id], judge_reason=pair.reason)
            for pair in wrong
        ]

    def key(self, config: GraderConfig) -> str:
        if config.kind != "judge":
            raise NotAJudgeError(f"“{config.name or config.kind}” is not an AI judge.")
        return JudgeGrader(config.settings, self._llm).identity.key

    def _newest_version(self, key: str) -> str:
        """What the judge said it was when it last gave a result, in a run or in a check."""
        with self._read() as db:
            graded = db.execute(
                select(GradeRow.judge_version, GradeRow.graded_at)
                .where(GradeRow.judge_key == key, GradeRow.status.in_(_RESULTS))
                .order_by(GradeRow.id.desc())
                .limit(1)
            ).first()
            compared = db.execute(
                select(VerdictRow.judge_version, VerdictRow.at)
                .where(VerdictRow.judge_key == key)
                .order_by(VerdictRow.at.desc())
                .limit(1)
            ).first()
        found = [(row[1], row[0] or "") for row in (graded, compared) if row is not None]
        return max(found)[1] if found else ""

    def _pairs(self, labels: Sequence[tuple[LabelRow, str]], key: str, version: str) -> list[_Pair]:
        verdicts = self._verdicts([label.id for label, _ in labels], key, version)
        found = []
        for label, group in labels:
            forms = verdicts.get(label.id, {})
            plain = forms.get(Form.AS_IS)
            if plain is not None:
                found.append(
                    _Pair(
                        label=label,
                        group=group,
                        passed={form: row.passed for form, row in forms.items()},
                        reason=plain.reason,
                        at=plain.at,
                    )
                )
        return found

    def _verdicts(
        self, label_ids: Sequence[str], key: str, version: str
    ) -> dict[str, dict[Form, VerdictRow]]:
        found: dict[str, dict[Form, VerdictRow]] = {}
        with self._read() as db:
            for ids in batches(label_ids):
                for row in db.scalars(
                    select(VerdictRow).where(
                        VerdictRow.label_id.in_(ids),
                        VerdictRow.judge_key == key,
                        VerdictRow.judge_version == version,
                    )
                ):
                    found.setdefault(row.label_id, {})[Form(row.form)] = row
        return found

    def _seen_before(self, label_ids: Sequence[str]) -> bool:
        """Whether any judge went through these labels: another version, model or setting."""
        with self._read() as db:
            return any(
                db.scalar(select(VerdictRow.label_id).where(VerdictRow.label_id.in_(ids)).limit(1))
                for ids in batches(label_ids)
            )

    # --- The comparison ---

    def start(self, test_set_id: str, config: GraderConfig, context: CallContext) -> JudgeCheckWork:
        """Let the judge go through all labelled answers. One that runs already is returned."""
        key = self.key(config)
        last = self._last_work(test_set_id, key)
        if last is not None and last.state.value in UNFINISHED:
            return last
        labels = self._readable(test_set_id, config)
        if not labels:
            raise NothingToCompareError("There is no labelled answer yet.")
        row = JudgeCheckRow(
            id=new_id(),
            test_set_id=test_set_id,
            judge_key=key,
            grader=_GRADER.dump_python(config, mode="json"),
            project_id=context.project_id,
            line_id=context.line_id,
            state=JudgeCheckState.QUEUED.value,
            problem=None,
            done=0,
            total=2 * len(labels),
            created_at=self._clock(),
            ended_at=None,
        )
        with self._session() as db:
            db.add(row)
            self._record(db, "judge_check_started", row, {"labels": len(labels)})
            db.flush()
        self._submit(row.id)
        return _work(row)

    def _readable(self, test_set_id: str, config: GraderConfig) -> list[LabelRow]:
        """The labelled answers that still have their text."""
        gone = self._labels.cases_without_text(test_set_id)
        labels = self._labels.labelled(test_set_id, rule_of(config))
        return [label for label, _ in labels if label.case_id not in gone]

    def cancel(self, check_id: str) -> JudgeCheckWork:
        """What the judge has said so far stays, so a new comparison goes on from there."""
        self._end(check_id, JudgeCheckState.CANCELLED, None)
        with self._lock:
            token = self._tokens.get(check_id)
        if token is not None:
            token.cancel()
        with self._read() as db:
            row = db.get(JudgeCheckRow, check_id)
        if row is None:
            raise NothingToCompareError(f"There is no check with the ID {check_id}.")
        return _work(row)

    def unfinished(self) -> Sequence[str]:
        with self._read() as db:
            return db.scalars(
                select(JudgeCheckRow.id)
                .where(JudgeCheckRow.state.in_(UNFINISHED))
                .order_by(JudgeCheckRow.id)
            ).all()

    def stop_all(self) -> None:
        with self._lock:
            tokens = list(self._tokens.values())
        for token in tokens:
            token.cancel()

    def _last_work(self, test_set_id: str, key: str) -> JudgeCheckWork | None:
        with self._read() as db:
            row = db.scalar(
                select(JudgeCheckRow)
                .where(JudgeCheckRow.test_set_id == test_set_id, JudgeCheckRow.judge_key == key)
                .order_by(JudgeCheckRow.id.desc())
                .limit(1)
            )
        return None if row is None else _work(row)

    def work(self, check_id: str) -> None:
        cancel = CancelToken()
        with self._lock:
            self._tokens[check_id] = cancel
        try:
            with self._session() as db:
                row = db.get(JudgeCheckRow, check_id)
                if row is None or row.state not in UNFINISHED:
                    return
                row.state = JudgeCheckState.RUNNING.value
            self._compare(row, cancel)
            self._end(check_id, JudgeCheckState.SUCCEEDED, None)
        except StoppedError:
            return  # Someone cancelled it, or the app is closing and it goes on later.
        except PauseError as problem:
            self._end(check_id, JudgeCheckState.FAILED, problem.reason)
        except Exception as problem:
            # The message could hold the text of an answer, so only the place is logged.
            where = "".join(traceback.format_tb(problem.__traceback__))
            _log.error("Check %s stopped with %s:\n%s", check_id, type(problem).__name__, where)
            self._end(
                check_id,
                JudgeCheckState.FAILED,
                f"The comparison stopped with an unexpected error ({type(problem).__name__}). "
                "Start it again. If it stops again, look at the log.",
            )
        finally:
            with self._lock:
                self._tokens.pop(check_id, None)

    def _compare(self, row: JudgeCheckRow, cancel: CancelToken) -> None:
        config = _GRADER.validate_python(row.grader)
        context = CallContext(project_id=row.project_id, line_id=row.line_id, job_id=row.id)
        labels = self._readable(row.test_set_id, config)
        material = self._labels.material(labels)
        try:
            with (
                self._servers.judge_ready(str(config.settings["model_id"]), context, cancel),
                ThreadPoolExecutor(GRADING_AT_ONCE, "nx-judge") as pool,
            ):
                job = _Job(
                    check_id=row.id,
                    key=row.judge_key,
                    # The point is to hear this judge now, and not what it once said.
                    judge=JudgeGrader(
                        config.settings,
                        self._llm,
                        context=context,
                        cancel=cancel,
                        use_cache=False,
                    ),
                    labels=labels,
                    items={
                        label.id: item_of(case, answer)
                        for label, (case, answer) in zip(labels, material, strict=True)
                    },
                    cancel=cancel,
                    pool=pool,
                )
                self._ask_all(job)
        except PauseError:
            if cancel.cancelled:
                raise StoppedError from None
            raise

    def _ask_all(self, job: _Job) -> None:
        version = self._first(job)
        for _ in range(VERSION_CHANGES):
            try:
                return self._ask_version(job, version)
            except _VersionChangedError as changed:
                version = changed.version
        raise PauseError(
            "The judge reported a new version again and again while it was compared. Try it "
            "later, or choose a judge with a fixed version."
        )

    def _first(self, job: _Job) -> str:
        """One question tells which version of the judge answers now."""
        known = self._newest_version(job.key)
        have = self._verdicts([label.id for label in job.labels], job.key, known)
        new = [label for label in job.labels if Form.AS_IS not in have.get(label.id, {})]
        label = (new or job.labels)[0]
        grade = self._ask(job, label.id, Form.AS_IS)
        version = version_of(grade) or ""
        self._keep(job, label.id, Form.AS_IS, version, grade)
        return version

    def _ask_version(self, job: _Job, version: str) -> None:
        ids = [label.id for label in job.labels]
        self._copy_from_runs(job, version)
        have = self._verdicts(ids, job.key, version)
        both = (Form.AS_IS, Form.OTHER_ORDER)
        todo = [(i, form) for i in ids for form in both if form not in have.get(i, {})]
        self._progress(job, done=2 * len(ids) - len(todo), total=2 * len(ids))
        self._ask_some(job, version, todo)
        # Only an answer that did not pass can be saved by its length.
        have = self._verdicts(ids, job.key, version)
        refused = [i for i in ids if not have[i][Form.AS_IS].passed]
        longer = [(i, Form.LONGER) for i in refused if Form.LONGER not in have[i]]
        total = 2 * len(ids) + len(refused)
        self._progress(job, done=total - len(longer), total=total)
        self._ask_some(job, version, longer)

    def _ask_some(self, job: _Job, version: str, todo: Sequence[tuple[str, Form]]) -> None:
        waiting: dict[Future[Grade], tuple[str, Form]] = {}
        for label_id, form in todo:
            waiting[job.pool.submit(self._ask, job, label_id, form)] = (label_id, form)
        stop: Exception | None = None
        for task in as_completed(waiting):
            if task.cancelled():
                continue
            label_id, form = waiting[task]
            try:
                grade = task.result()
                said = version_of(grade)
                self._keep(job, label_id, form, version if said is None else said, grade)
                if said not in (None, version):
                    raise _VersionChangedError(said or "")
            except (PauseError, StoppedError, _VersionChangedError) as problem:
                stop = stop or problem
                for other in waiting:
                    other.cancel()
        if stop is not None:
            raise stop

    def _ask(self, job: _Job, label_id: str, form: Form) -> Grade:
        """Runs in a thread. It touches no database."""
        item = job.items[label_id]
        if form is Form.LONGER:
            item = replace(item, answer=longer(item.answer))
        for attempt in range(TRIES):
            if attempt and job.cancel.wait(self._wait_seconds * 2 ** (attempt - 1)):
                break
            job.check()
            grade = job.judge.grade(item, other_order=form is Form.OTHER_ORDER)
            if not grade.can_retry:
                break
        job.check()
        if grade.can_retry:
            raise PauseError(f"The judge does not answer. {grade.reason}")
        if grade.details.get("refused"):
            raise PauseError(grade.reason)
        return grade

    def _keep(self, job: _Job, label_id: str, form: Form, version: str, grade: Grade) -> None:
        with self._session() as db:
            db.merge(
                VerdictRow(
                    label_id=label_id,
                    judge_key=job.key,
                    judge_version=version,
                    form=form.value,
                    # As in a run: what the judge cannot decide does not pass.
                    passed=grade.passed,
                    reason=grade.reason,
                    at=self._clock(),
                )
            )
            db.execute(
                update(JudgeCheckRow)
                .where(JudgeCheckRow.id == job.check_id)
                .values(done=JudgeCheckRow.done + 1)
            )

    def _copy_from_runs(self, job: _Job, version: str) -> None:
        """A run may have asked this very judge about the same answer. That costs nothing."""
        ids = [label.id for label in job.labels]
        have = self._verdicts(ids, job.key, version)
        missing = {
            label.answer_id: label.id
            for label in job.labels
            if Form.AS_IS not in have.get(label.id, {})
        }
        with self._session() as db:
            for answers in batches(list(missing)):
                rows = db.scalars(
                    select(GradeRow)
                    .where(
                        GradeRow.answer_id.in_(answers),
                        GradeRow.judge_key == job.key,
                        func.coalesce(GradeRow.judge_version, "") == version,
                        GradeRow.status.in_(_RESULTS),
                        GradeRow.body.is_not(None),
                    )
                    .order_by(GradeRow.id)
                )
                for row in rows:
                    db.merge(
                        VerdictRow(
                            label_id=missing[row.answer_id],
                            judge_key=job.key,
                            judge_version=version,
                            form=Form.AS_IS.value,
                            passed=row.status == GradeStatus.PASSED.value,
                            reason=json.loads(row.body or "{}").get("reason", ""),
                            at=row.graded_at,
                        )
                    )

    def _progress(self, job: _Job, *, done: int, total: int) -> None:
        with self._session() as db:
            db.execute(
                update(JudgeCheckRow)
                .where(JudgeCheckRow.id == job.check_id)
                .values(done=done, total=total)
            )

    def _end(self, check_id: str, state: JudgeCheckState, problem: str | None) -> None:
        with self._session() as db:
            row = db.get(JudgeCheckRow, check_id)
            if row is None or row.state not in UNFINISHED:
                return
            row.state = state.value
            row.problem = problem
            row.ended_at = self._clock()
        found: dict[str, str | int | bool | None] = {}
        if state is JudgeCheckState.SUCCEEDED:
            report = self.report(row.test_set_id, _GRADER.validate_python(row.grader))
            wrong, right = report.measures[0].score, report.measures[1].score
            found = {
                "status": report.status.value,
                "judge_version": report.model_version,
                "compared": report.compared,
                "false_passes": wrong.failed,
                "wrong_answers": wrong.cases,
                "false_fails": right.failed,
                "right_answers": right.cases,
            }
        with self._session() as db:
            self._record(
                db,
                {
                    JudgeCheckState.SUCCEEDED: "judge_checked",
                    JudgeCheckState.CANCELLED: "judge_check_cancelled",
                }.get(state, "judge_check_failed"),
                row,
                found,
                AuditResult.FAILED if state is JudgeCheckState.FAILED else AuditResult.SUCCEEDED,
            )

    def _record(
        self,
        db: Session,
        verb: str,
        row: JudgeCheckRow,
        more: Mapping[str, str | int | bool | None],
        result: AuditResult = AuditResult.SUCCEEDED,
    ) -> None:
        self._audit.record(
            f"evaluation.{verb}",
            "test_set",
            row.test_set_id,
            {
                "check_id": row.id,
                "judge": str(row.grader["settings"].get("model_id")),
                "judge_key": row.judge_key,
                **more,
            },
            category=AuditCategory.TEST,
            result=result,
            session=db,
        )


# --- The numbers ----------------------------------------------------------


def longer(answer: str) -> str:
    """The same content three times. Nothing in it is new, so its verdict must stay."""
    text = answer.strip()
    return f"{text}\n\nTo say it once more in full: {text}\n\nAnd to sum it up: {text}"


def _agreement(pairs: Sequence[_Pair]) -> Score:
    return stats.score(
        [pair.human == pair.judge for pair in pairs], groups=[pair.group for pair in pairs]
    )


def _measures(pairs: Sequence[_Pair]) -> list[JudgeMeasure]:
    outcomes: dict[Measured, list[tuple[bool, str]]] = {
        Measured.FINDS_WRONG: [(not p.judge, p.group) for p in pairs if not p.human],
        Measured.ACCEPTS_RIGHT: [(p.judge, p.group) for p in pairs if p.human],
        Measured.KEEPS_ORDER: [
            (p.passed[Form.OTHER_ORDER] == p.judge, p.group)
            for p in pairs
            if Form.OTHER_ORDER in p.passed
        ],
        Measured.KEEPS_LENGTH: [
            (not p.passed[Form.LONGER], p.group)
            for p in pairs
            if not p.judge and Form.LONGER in p.passed
        ],
    }
    found = []
    for name, cases in outcomes.items():
        good, groups = [ok for ok, _ in cases], [group for _, group in cases]
        floor = stats.against_floor(good, FLOOR, groups)
        found.append(
            JudgeMeasure(
                name=name,
                verdict=floor.verdict,
                score=stats.score(good, groups=groups),
                floor=FLOOR,
                at_least=floor.limit,
                missing=floor.missing,
            )
        )
    return found


def _labels_missing(measures: Sequence[JudgeMeasure], labels: int) -> int | None:
    """About how many more labels, if new answers are as often wrong as those so far."""
    most = 0
    for measure in measures:
        if measure.verdict is stats.FloorVerdict.NOT_ENOUGH:
            if measure.missing is None or not measure.score.cases:
                return None
            most = max(most, math.ceil(measure.missing * labels / measure.score.cases))
    return most


def _groups(
    pairs: Sequence[_Pair], name_of: Callable[[_Pair], str], *, own: str | None = None
) -> list[JudgeGroup]:
    found: dict[str, list[_Pair]] = {}
    for pair in pairs:
        found.setdefault(name_of(pair), []).append(pair)
    groups = [
        JudgeGroup(
            name=name,
            labelled=len(members),
            agreement=_agreement(members),
            false_passes=sum(p.judge and not p.human for p in members),
            wrong=sum(not p.human for p in members),
            false_fails=sum(p.human and not p.judge for p in members),
            right=sum(p.human for p in members),
            own_answers=name == own,
        )
        for name, members in found.items()
    ]
    return sorted(groups, key=lambda group: (-group.false_passes, group.name))


_FAILED_WORDS = {
    Measured.FINDS_WRONG: "It passed {bad} of {all} answers that people call wrong.",
    Measured.ACCEPTS_RIGHT: "It refused {bad} of {all} answers that people call right.",
    Measured.KEEPS_ORDER: "It changed its verdict on {bad} of {all} answers when only the order "
    "of the texts was different.",
    Measured.KEEPS_LENGTH: "It passed {bad} of {all} refused answers as soon as the same content "
    "was longer.",
}


def _words(
    status: JudgeStatus,
    measures: Sequence[JudgeMeasure],
    missing: int | None,
    labelled: int,
    compared: int,
    too_old: bool,
) -> tuple[str, str | None]:
    """What the user reads first, and what to do next."""
    by_name = {measure.name: measure for measure in measures}
    wrong, right = by_name[Measured.FINDS_WRONG], by_name[Measured.ACCEPTS_RIGHT]
    match status:
        case JudgeStatus.VALID:
            return (
                f"This judge can be used. It found {wrong.score.passed} of {wrong.score.cases} "
                f"wrong answers, which is at least {wrong.at_least:.0%} with 95% confidence.",
                None,
            )
        case JudgeStatus.FAILED:
            reasons = [
                _FAILED_WORDS[m.name].format(bad=m.score.failed, all=m.score.cases)
                for m in measures
                if m.verdict is stats.FloorVerdict.FAILED
            ]
            return (
                "This judge is not good enough. " + " ".join(reasons),
                "Choose another judge, or make its rule clearer. With another judge the labels "
                "stay. A new rule needs new labels.",
            )
        case JudgeStatus.CHANGED if too_old:
            return (
                "A hosted judge can change without a new name, so its check counts for "
                f"{HOSTED_FOR.days} days. They are over.",
                "Compare the judge again. The labels stay.",
            )
        case JudgeStatus.CHANGED:
            return (
                "The judge changed since the last check: its model, its version, its prompt or "
                "a setting. The earlier check does not count for it.",
                "Compare the judge again. The labels stay.",
            )
        case JudgeStatus.NOT_COMPARED:
            return (
                f"This judge has not seen the {_count(labelled, 'labelled answer')} yet.",
                "Compare the judge with the labels.",
            )
    needs = []
    if wrong.missing:
        needs.append(f"{_count(wrong.missing, 'more answer')} that people call wrong")
    if right.missing:
        needs.append(f"{_count(right.missing, 'more answer')} that people call right")
    text = "Not enough labels yet."
    if needs:
        text = f"Not enough labels yet: {' and '.join(needs)} are needed."
    if missing and compared:
        text += f" If it goes on like this, that is about {_count(missing, 'more label')}."
    if labelled > compared and compared:
        return text, (
            f"Compare the judge again: {_count(labelled - compared, 'label')} did not count yet."
        )
    return text, "Label more answers. A weaker model gives more wrong ones, and they count most."


def _count(number: int, what: str) -> str:
    return f"{number:,} {what}" if number == 1 else f"{number:,} {what}s"


def version_of(grade: Grade) -> str | None:
    """None when the judge was not asked at all, for example because the text is too long."""
    if "judge_model_version" not in grade.details:
        return None
    return str(grade.details["judge_model_version"] or "")


def _work(row: JudgeCheckRow) -> JudgeCheckWork:
    return JudgeCheckWork(
        id=row.id,
        state=JudgeCheckState(row.state),
        done=row.done,
        total=row.total,
        problem=row.problem,
        created_at=row.created_at,
        ended_at=row.ended_at,
    )


_RESULTS = (GradeStatus.PASSED.value, GradeStatus.FAILED.value, GradeStatus.NOT_GRADED.value)
