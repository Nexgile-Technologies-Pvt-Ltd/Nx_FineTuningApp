"""Starts leak tests, keeps what they found, and plants marker rows."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter
from sqlalchemy import delete, select, update

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetsError,
    DatasetVersion,
    Split,
    VersionState,
)
from nx_engine.contracts.evaluation import (
    AnswerSettings,
    EvaluationError,
    EvaluationRun,
    Subject,
    TestSetKind,
)
from nx_engine.contracts.registry import Registry, Version
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.answers import Answers, AnswerStatus
from nx_engine.modules.evaluation.deleting import erase, kept, refuse_while_at_work
from nx_engine.modules.evaluation.leaks import findings, markers, questions
from nx_engine.modules.evaluation.leaks.findings import Found, LeakReport, LeakTexts
from nx_engine.modules.evaluation.leaks.questions import Tried
from nx_engine.modules.evaluation.models import (
    CaseRow,
    LeakExceptionRow,
    LeakTestRow,
    RunCaseRow,
    RunRow,
)
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.runs import UNFINISHED, Runs
from nx_engine.modules.evaluation.testsets import (
    SessionFactory,
    TestSets,
    batches,
    need_reason,
    one_line,
)

ANSWER_TOKENS = 96
"""Enough for ten words of the training data, and short enough for hundreds of questions."""
LONGEST_EXCEPTION = 20_000

_TRIED: TypeAdapter[Tried] = TypeAdapter(Tried)
_FOUND: TypeAdapter[Found] = TypeAdapter(Found)


class LeakTestNotPossibleError(EvaluationError):
    code = "evaluation.leak_test_not_possible"
    status = 409


class MarkersNotPlantedError(EvaluationError):
    code = "evaluation.markers_not_planted"
    status = 409


class LeakTestNotFoundError(EvaluationError):
    code = "evaluation.leak_test_not_found"
    status = 404
    next_step = "Load the page again. The run may belong to another kind of test."


class ExceptionNotValidError(EvaluationError):
    code = "evaluation.leak_exception_not_valid"
    status = 422


@dataclass(frozen=True, slots=True, kw_only=True)
class LeakException:
    """A text that a model may repeat, such as a law or a standard sentence."""

    id: str
    line_id: str
    text: str
    reason: str
    created_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkedDataset:
    """A dataset version of the line, and how many marker rows it has."""

    version: DatasetVersion
    markers: int


class LeakTests:
    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        test_sets: TestSets,
        answers: Answers,
        registry: Registry,
        datasets: Datasets,
        audit: Audit,
        runs: Runs,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._test_sets = test_sets
        self._answers = answers
        self._registry = registry
        self._datasets = datasets
        self._audit = audit
        self._runs = runs
        self._clock = clock

    # --- A test ---

    def start(self, version_id: str, *, texts: int, words: int) -> EvaluationRun:
        """Make the questions from the training data of a version, and ask them.

        A test of this version that has not ended yet is the one.
        """
        for run_id in self.of_version(version_id)[:1]:
            if (known := self._runs.get(run_id)).state in UNFINISHED:
                return known
        version = self._registry.get(version_id)
        try:
            made = questions.make(
                self._training_rows(version), texts=texts, words=words, seed=version.id
            )
        except DatasetsError as problem:
            raise LeakTestNotPossibleError(
                f"The training data of {version.name} cannot be read. {problem.detail}",
                next_step=problem.next_step,
            ) from None
        if not made.cases:
            raise LeakTestNotPossibleError(
                f"The training data of {version.name} gives no question for this test. Its "
                "answers are too short, and it has no marker rows.",
                next_step="Add marker rows to the next draft of the training data.",
            )
        test_set = self._test_sets.create(
            line_id=version.line_id,
            name=f"Leak test of {version.name}",
            cases=made.cases,
            graders=(),
            system_prompt=made.system_prompt,
            reason="Made from the training data",
            kind=TestSetKind.LEAKS,
        )
        return self._runs.start(
            test_set.id,
            Subject.version(
                version.id, settings=AnswerSettings(max_output_tokens=ANSWER_TOKENS, seed=0)
            ),
            beside=lambda run_id: LeakTestRow(
                run_id=run_id,
                line_id=version.line_id,
                version_id=version.id,
                tried=_TRIED.dump_python(made.tried, mode="json"),
                found=None,
            ),
        )

    def _training_rows(self, version: Version) -> Iterator[tuple[str, DatasetRow]]:
        """Every row with an ID that says which dataset version it is in."""
        for used in version.datasets:
            for row in self._datasets.iter_rows(used.dataset_version_id, split=Split.TRAIN):
                yield f"{used.dataset_version_id}/{row.row_id}", row

    def measure(self, run_id: str) -> None:
        """Read the answers of a run whose questions are all asked.

        Raises LeakTestNotPossibleError when the training data is gone.
        """
        with self._read() as db:
            row = db.get_one(LeakTestRow, run_id)
            run = db.get_one(RunRow, run_id)
        cases = list(
            self._test_sets.cases_for_run(run.test_set_id, run.test_set_version, include_blind=True)
        )
        after = self._answers_of(run_id, SideName.SUBJECT)
        before = self._answers_of(run_id, SideName.BASE)
        try:
            found = findings.find(
                _TRIED.validate_python(row.tried),
                cases,
                after,
                before or None,
                self._training_rows(self._registry.get(row.version_id)),
            )
        except DatasetsError as problem:
            raise LeakTestNotPossibleError(
                f"The training data cannot be read. {problem.detail}", next_step=problem.next_step
            ) from None
        with self._session() as db:
            db.execute(
                update(LeakTestRow)
                .where(LeakTestRow.run_id == run_id)
                .values(found=_FOUND.dump_python(found, mode="json"))
            )

    def _answers_of(self, run_id: str, side: SideName) -> dict[str, str]:
        """By case. A question without an answer is not in it."""
        with self._read() as db:
            rows = db.scalars(
                select(RunCaseRow).where(RunCaseRow.run_id == run_id, RunCaseRow.side == side.value)
            ).all()
        found: dict[str, str] = {}
        for batch in batches([answer for row in rows for answer in row.answers]):
            for answer in self._answers.by_id(batch).values():
                if answer.status is not AnswerStatus.ERROR:
                    found[answer.case_id] = answer.text
        return found

    def of_version(self, version_id: str) -> list[str]:
        """The runs of all its leak tests, the newest first."""
        with self._read() as db:
            return list(
                db.scalars(
                    select(LeakTestRow.run_id)
                    .where(LeakTestRow.version_id == version_id)
                    .order_by(LeakTestRow.run_id.desc())
                )
            )

    def report(self, run_id: str) -> LeakReport | None:
        """None for another kind of run, and while this one is not finished."""
        read = self._load(run_id)
        if read is None:
            return None
        line_id, tried, found = read
        return findings.report(tried, found, [one.text for one in self.exceptions(line_id)])

    def texts(self, run_id: str) -> LeakTexts:
        read = self._load(run_id)
        if read is None:
            raise LeakTestNotFoundError("This run is no finished leak test.")
        return findings.texts(read[1], read[2])

    def _load(self, run_id: str) -> tuple[str, Tried, Found] | None:
        with self._read() as db:
            row = db.get(LeakTestRow, run_id)
        if row is None or row.found is None:
            return None
        return (
            row.line_id,
            _TRIED.validate_python(row.tried),
            _FOUND.validate_python(row.found),
        )

    def lines_of(self, version_ids: Collection[str]) -> list[str]:
        """The model lines of these versions, as far as they have a leak test."""
        with self._read() as db:
            found = {
                line_id
                for some in batches(sorted(set(version_ids)))
                for line_id in db.scalars(
                    select(LeakTestRow.line_id).where(LeakTestRow.version_id.in_(some))
                )
            }
        return sorted(found)

    def forget(self, version_ids: Collection[str], *, reason: str) -> int:
        """Delete everything that the tests of these versions hold from the training data, and
        return how many tests that were. The numbers of their reports stay."""
        reason = need_reason(reason, "The deletion of the texts of a leak test")
        count = 0
        with self._session() as db:
            rows = [
                row
                for some in batches(sorted(set(version_ids)))
                for row in db.execute(
                    select(LeakTestRow, RunRow.test_set_id)
                    .join(RunRow, RunRow.id == LeakTestRow.run_id)
                    .where(LeakTestRow.version_id.in_(some))
                    .order_by(LeakTestRow.run_id)
                )
            ]
            for test, test_set_id in rows:
                mine = (CaseRow.test_set_id == test_set_id, kept())
                case_ids = db.scalars(select(CaseRow.id).where(*mine)).all()
                if not case_ids:
                    continue
                refuse_while_at_work(db, test_set_id)
                answers = erase(db, test_set_id, case_ids)
                tried, found = findings.without_texts(
                    _TRIED.validate_python(test.tried),
                    None if test.found is None else _FOUND.validate_python(test.found),
                    db.scalars(
                        select(LeakExceptionRow.text).where(
                            LeakExceptionRow.line_id == test.line_id
                        )
                    ).all(),
                )
                test.tried = _TRIED.dump_python(tried, mode="json")
                test.found = None if found is None else _FOUND.dump_python(found, mode="json")
                self._record(
                    "leak_texts_deleted",
                    test.line_id,
                    {
                        "run_id": test.run_id,
                        "version_id": test.version_id,
                        "deleted": len(case_ids),
                        "answers": answers,
                        "reason": one_line(reason),
                    },
                    db,
                )
                count += 1
        return count

    # --- Exceptions ---

    def exceptions(self, line_id: str) -> list[LeakException]:
        with self._read() as db:
            rows = db.scalars(
                select(LeakExceptionRow)
                .where(LeakExceptionRow.line_id == line_id)
                .order_by(LeakExceptionRow.id.desc())
            ).all()
        return [_exception(row) for row in rows]

    def add_exception(self, line_id: str, text: str, reason: str) -> LeakException:
        text = text.strip()
        reason = need_reason(reason, "An exception")
        if not text or len(text) > LONGEST_EXCEPTION:
            raise ExceptionNotValidError(
                f"An exception needs a text of up to {LONGEST_EXCEPTION:,} characters.",
                next_step="Enter the words that the model may repeat.",
            )
        row = LeakExceptionRow(
            id=new_id(), line_id=line_id, text=text, reason=reason, created_at=self._clock()
        )
        with self._session() as db:
            db.add(row)
            self._record("leak_exception_added", line_id, {"reason": one_line(reason)}, db)
            return _exception(row)

    def remove_exception(self, exception_id: str) -> None:
        with self._session() as db:
            row = db.get(LeakExceptionRow, exception_id)
            if row is None:
                return
            line_id, reason = row.line_id, row.reason
            db.execute(delete(LeakExceptionRow).where(LeakExceptionRow.id == exception_id))
            self._record("leak_exception_removed", line_id, {"reason": one_line(reason)}, db)

    # --- Marker rows ---

    def marked_datasets(self, line_id: str) -> list[MarkedDataset]:
        """The dataset versions of a line that can get marker rows, or have some."""
        found = []
        for version in self._datasets.list_versions(line_id=line_id):
            count = version.rows_by_category.get(markers.CATEGORY, 0)
            if count or version.state is VersionState.DRAFT:
                found.append(MarkedDataset(version=version, markers=count))
        return found

    def plant(self, line_id: str, dataset_version_id: str, count: int) -> int:
        """Add marker rows to a draft. They are trained like every other row."""
        try:
            version = self._datasets.get_version(dataset_version_id)
            if version.line_id != line_id:
                raise MarkersNotPlantedError(
                    f"“{version.dataset_name}” belongs to another model line.",
                    next_step="Choose a draft of this model line.",
                )
            if version.rows_by_category.get(markers.CATEGORY):
                raise MarkersNotPlantedError(
                    f"“{version.dataset_name}”, version {version.number}, has marker rows already.",
                    next_step="Leave them out on the page of the dataset first, if you want others.",
                )
            planted = self._datasets.add_rows(dataset_version_id, markers.make(count))
        except DatasetsError as problem:
            raise MarkersNotPlantedError(problem.detail, next_step=problem.next_step) from None
        with self._session() as db:
            self._record(
                "marker_rows_planted",
                line_id,
                {"dataset_version_id": dataset_version_id, "rows": planted},
                db,
            )
        return planted

    def _record(
        self, verb: str, line_id: str, details: dict[str, str | int | bool | None], db: object
    ) -> None:
        self._audit.record(
            f"evaluation.{verb}",
            "model_line",
            line_id,
            details,
            category=AuditCategory.TEST,
            session=db,
        )


def _exception(row: LeakExceptionRow) -> LeakException:
    return LeakException(
        id=row.id,
        line_id=row.line_id,
        text=row.text,
        reason=row.reason,
        created_at=row.created_at,
    )
